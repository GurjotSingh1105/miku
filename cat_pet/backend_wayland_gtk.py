"""Native Wayland desktop pet overlay backend via GTK3 + gtk-layer-shell."""

from __future__ import annotations

import math
import signal
import time
import webbrowser
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell

_APP_INDICATOR_MOD = None
for _ind_ns in ("AyatanaAppIndicator3", "AppIndicator3"):
    try:
        gi.require_version(_ind_ns, "0.1")
        if _ind_ns == "AyatanaAppIndicator3":
            from gi.repository import AyatanaAppIndicator3 as _ind_mod  # type: ignore
        else:
            from gi.repository import AppIndicator3 as _ind_mod  # type: ignore
        _APP_INDICATOR_MOD = _ind_mod
        break
    except Exception:
        continue

from . import __version__
from .brain import ActiveWindowInfo, CatBrain, CatState, MonitorRect, RenderSnapshot, ScreenBounds
from .config import POMODORO_INTERVALS, PetConfig, save_config
from .platform_linux import (
    ActiveWindowProbe,
    IpcServer,
    MprisMusicProbe,
    WaylandCursorProbe,
    build_virtual_screen_bounds,
    check_latest_release_async,
    detect_linux_session,
    is_autostart_enabled,
    set_autostart,
)
from .sound import SoundEngine
from .sprites import SpriteLibrary


def _render_signature(snap: RenderSnapshot, debug_hud: bool = False) -> Tuple[object, ...]:
    particles_sig = tuple(
        (p.kind, int(round(p.x)), int(round(p.y)), int(round(p.alpha * 32)))
        for p in snap.particles
    )
    ball_sig = (
        (int(round(snap.ball_pos[0])), int(round(snap.ball_pos[1])))
        if snap.ball_pos is not None
        else None
    )
    return (
        snap.group,
        snap.frame_index,
        snap.facing_right,
        int(round(snap.anchor_x)),
        int(round(snap.anchor_y)),
        snap.center_anchor,
        round(snap.squash_x, 3),
        round(snap.squash_y, 3),
        round(snap.shadow_scale, 2),
        round(snap.shadow_alpha, 2),
        snap.extra_ball_offset,
        ball_sig,
        snap.speech_text,
        round(snap.speech_alpha, 2),
        particles_sig,
        snap.state_name if debug_hud else "",
    )


def _union_rects(
    a: Optional[Tuple[int, int, int, int]],
    b: Tuple[int, int, int, int],
) -> Tuple[int, int, int, int]:
    if a is None:
        return b
    x0 = min(a[0], b[0])
    y0 = min(a[1], b[1])
    x1 = max(a[0] + a[2], b[0] + b[2])
    y1 = max(a[1] + a[3], b[1] + b[3])
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def _clear_menu(menu: Gtk.Menu) -> None:
    """Remove and destroy all menu items in-place to avoid GTK widget leaks."""
    for child in list(menu.get_children()):
        menu.remove(child)
        child.destroy()


class WaylandCatOverlay(Gtk.Window):
    """
    Full-monitor transparent OVERLAY layer surface with partial damage & input region.

    `wlr-layer-shell` binds each layer surface to one monitor (`wl_output`) at a time,
    while `CatBrain` operates in virtual multi-monitor coordinates via
    `build_virtual_screen_bounds`. This overlay anchors to the monitor currently
    containing Miku, translates global coordinates by `_monitor_origin`, and
    switches `GtkLayerShell.set_monitor` cleanly whenever Miku crosses displays.
    """

    def __init__(
        self,
        library: SpriteLibrary,
        config: PetConfig,
        initial_commands: Sequence[str] = (),
    ) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.library = library
        self.config = config
        self.session = detect_linux_session()
        self.cursor_probe = WaylandCursorProbe(self.session.compositor)
        self.active_window_probe = ActiveWindowProbe(self.session, self_win_id=0)
        self.mpris_probe = MprisMusicProbe()
        self.sound_engine = SoundEngine(enabled=config.sound_enabled, volume=config.sound_volume)
        self.ipc_server = IpcServer()

        self.set_title(f"{config.pet_name} — Desktop Cat")
        self.set_decorated(False)
        self.set_app_paintable(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "linux-cat-pet")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        GtkLayerShell.set_exclusive_zone(self, -1)
        for edge in (
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
        ):
            GtkLayerShell.set_anchor(self, edge, True)
            GtkLayerShell.set_margin(self, edge, 0)

        self._surfaces: Dict[Tuple[str, int, bool], cairo.ImageSurface] = {}
        self._load_surfaces()
        self._shadow_surface = self._build_shadow_surface()

        self._monitors: List[Tuple[object, Tuple[int, int, int, int]]] = []
        self._active_monitor: object = None
        self._monitor_origin: Tuple[int, int] = (0, 0)
        self._monitor_size: Tuple[int, int] = (1920, 1080)
        self._last_monitor_switch: float = 0.0
        self._paused = False
        self._pressed_left = False
        self._dragging = False
        self._press_pos = (0.0, 0.0)
        self._last_click_time = 0.0
        self._last_drag_time = time.monotonic()
        self._last_tick = time.monotonic()
        self._last_bounds_check = 0.0
        self._last_hour_check = time.monotonic()
        self._last_config_flush = time.monotonic()
        self._last_tray_refresh = time.monotonic()
        self._menu_open = False
        self._rebuilding_tray_menu = False
        self._update_check_pending = False
        self._active_menu: Optional[Gtk.Menu] = None
        self._active_dialog: Optional[Gtk.Dialog] = None
        self._indicator: object = None
        self._tray_menu: Optional[Gtk.Menu] = None
        self._has_tray = False
        self._last_tray_sig: Optional[Tuple[object, ...]] = None
        self._last_region_sig: Optional[Tuple[Tuple[int, int, int, int], ...]] = None
        self._last_render_sig: Optional[Tuple[object, ...]] = None
        self._last_dirty_rect: Optional[Tuple[int, int, int, int]] = None
        self._idle_tick_toggle = False
        self._cleaned_up = False
        self._config_dirty = False

        bounds = self._query_screen_bounds(initial=True)
        self.brain = CatBrain(bounds=bounds, config=config)
        self.brain.set_local_hour()
        self.brain._on_pet_callback = self._mark_config_dirty

        if initial_commands:
            init_cur = self.cursor_probe.query()
            if init_cur is not None:
                self.brain.set_cursor_pos(float(init_cur[0]), float(init_cur[1]), 0.033)
            for cmd in initial_commands:
                self.brain.handle_ipc_command(cmd)

        self._snapshot: RenderSnapshot = self.brain.step(1.0 / max(15, config.fps))
        self._dispatch_sound_events(self._snapshot)
        self._sync_active_monitor(force=True)

        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
        )
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_button_press)
        self.connect("button-release-event", self._on_button_release)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("realize", self._on_realize)
        self.connect("destroy", self._on_destroy)

        self._setup_tray()

        self.show_all()
        self._update_input_mask()
        self._schedule_redraw()

        interval_ms = max(16, int(round(1000.0 / config.fps)))
        self._tick_source_id: Optional[int] = GLib.timeout_add(interval_ms, self._on_tick)

    def _load_surfaces(self) -> None:
        for group_name, frames in self.library.groups.items():
            for meta in frames:
                pb = GdkPixbuf.Pixbuf.new_from_file(str(meta.path))
                pb_flip = pb.flip(True)
                self._surfaces[(group_name, meta.index, False)] = Gdk.cairo_surface_create_from_pixbuf(pb, 1, None)
                self._surfaces[(group_name, meta.index, True)] = Gdk.cairo_surface_create_from_pixbuf(pb_flip, 1, None)

    @staticmethod
    def _build_shadow_surface() -> cairo.ImageSurface:
        w, h = 128, 32
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        c = cairo.Context(surf)
        c.translate(w * 0.5, h * 0.5)
        c.scale(w * 0.5, h * 0.5)
        pat = cairo.RadialGradient(0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        pat.add_color_stop_rgba(0.0, 0.03, 0.04, 0.07, 1.0)
        pat.add_color_stop_rgba(0.65, 0.03, 0.04, 0.07, 0.45)
        pat.add_color_stop_rgba(1.0, 0.03, 0.04, 0.07, 0.0)
        c.set_source(pat)
        c.arc(0.0, 0.0, 1.0, 0.0, 2.0 * math.pi)
        c.fill()
        return surf

    def _paint_shadow(
        self,
        ctx: cairo.Context,
        cx: float,
        cy: float,
        sh_w: float,
        sh_h: float,
        alpha: float,
    ) -> None:
        if alpha <= 0.01:
            return
        ctx.save()
        ctx.translate(cx - sh_w * 0.5, cy - sh_h * 0.5)
        ctx.scale(sh_w / 128.0, sh_h / 32.0)
        ctx.set_source_surface(self._shadow_surface, 0, 0)
        ctx.get_source().set_filter(cairo.FILTER_GOOD)
        ctx.paint_with_alpha(alpha)
        ctx.restore()

    def _on_realize(self, *_args) -> None:
        try:
            gdk_win = self.get_window()
            if gdk_win is not None and hasattr(gdk_win, "get_xid"):
                xid = int(gdk_win.get_xid())
                if xid:
                    self.active_window_probe.set_self_window_id(xid)
        except Exception:
            pass

    def _mark_config_dirty(self) -> None:
        self._config_dirty = True

    def _flush_config_if_dirty(self, force: bool = False) -> None:
        if not self._config_dirty:
            return
        now = time.monotonic()
        if force or (now - self._last_config_flush >= 3.0):
            save_config(self.config)
            self._config_dirty = False
            self._last_config_flush = now

    def _dispatch_sound_events(self, snap: RenderSnapshot) -> None:
        for ev in snap.sound_events:
            self.sound_engine.play(ev)

    def _query_screen_bounds(self, initial: bool = False) -> ScreenBounds:
        display = Gdk.Display.get_default()
        if display is None:
            return ScreenBounds()
        n_mon = display.get_n_monitors()
        if n_mon <= 0:
            return ScreenBounds()

        primary_mon = display.get_primary_monitor()
        mon_entries: List[Tuple[object, Tuple[int, int, int, int]]] = []
        mon_inputs: List[Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]] = []
        primary_idx = 0

        for idx in range(n_mon):
            mon = display.get_monitor(idx)
            if mon is None:
                continue
            g = mon.get_geometry()
            a = mon.get_workarea()
            geom = (int(g.x), int(g.y), max(320, int(g.width)), max(240, int(g.height)))
            avail = (int(a.x), int(a.y), max(1, int(a.width)), max(1, int(a.height)))
            if mon is primary_mon:
                primary_idx = len(mon_entries)
            mon_entries.append((mon, geom))
            mon_inputs.append((geom, avail))

        if not mon_entries:
            return ScreenBounds()

        self._monitors = mon_entries
        (v_left, v_top, v_right, v_bottom), primary_taskbar_y, per_mon = build_virtual_screen_bounds(
            mon_inputs,
            taskbar_offset_px=self.config.taskbar_offset_px,
            primary_index=primary_idx,
        )
        mon_rects = tuple(
            MonitorRect(
                left=m[0],
                top=m[1],
                right=m[2],
                bottom=m[3],
                taskbar_y=m[4],
                top_panel_y=m[5],
            )
            for m in per_mon
        )

        # Keep active layer-shell monitor synced to its current geometry (or pick primary if gone).
        active_entry = None
        if not initial and self._active_monitor is not None:
            active_entry = next((e for e in mon_entries if e[0] is self._active_monitor), None)
        if active_entry is None:
            active_entry = mon_entries[primary_idx]
            self._apply_layer_monitor(active_entry[0], active_entry[1])
        else:
            _, geom = active_entry
            self._monitor_origin = (geom[0], geom[1])
            self._monitor_size = (geom[2], geom[3])

        top_panel_y = mon_rects[primary_idx].top_panel_y if mon_rects else None
        return ScreenBounds(
            left=v_left,
            top=v_top,
            right=v_right,
            bottom=v_bottom,
            taskbar_y=primary_taskbar_y,
            top_panel_y=top_panel_y,
            monitors=mon_rects,
        )

    def _apply_layer_monitor(self, mon: object, geom: Tuple[int, int, int, int]) -> None:
        self._active_monitor = mon
        self._monitor_origin = (geom[0], geom[1])
        self._monitor_size = (geom[2], geom[3])
        if mon is not None and hasattr(GtkLayerShell, "set_monitor"):
            if self.get_mapped() and not self._paused:
                self.hide()
                GtkLayerShell.set_monitor(self, mon)
                self.show_all()
            else:
                GtkLayerShell.set_monitor(self, mon)
        self._last_region_sig = None
        self._last_dirty_rect = None
        self._last_render_sig = None

    def _sync_active_monitor(self, now: Optional[float] = None, force: bool = False) -> None:
        if len(self._monitors) <= 1 or self._cleaned_up:
            return
        if not force and (self._dragging or self._menu_open or self._paused):
            return

        ax = self._snapshot.anchor_x
        ay = self._snapshot.anchor_y
        ox, oy = self._monitor_origin
        ow, oh = self._monitor_size
        if not force and (ox <= ax < ox + ow) and (oy <= ay < oy + oh):
            return

        target: Optional[Tuple[object, Tuple[int, int, int, int]]] = None
        for mon, geom in self._monitors:
            gx, gy, gw, gh = geom
            if gx <= ax < gx + gw and gy <= ay < gy + gh:
                target = (mon, geom)
                break
        if target is None:
            for mon, geom in self._monitors:
                gx, _gy, gw, _gh = geom
                if gx <= ax < gx + gw:
                    target = (mon, geom)
                    break
        if target is None or target[0] is self._active_monitor:
            return

        cur_ts = time.monotonic() if now is None else now
        if not force and (cur_ts - self._last_monitor_switch) < 0.35:
            return
        self._last_monitor_switch = cur_ts
        self._apply_layer_monitor(target[0], target[1])
        if self.get_mapped() and not self._paused:
            self._update_input_mask()
            self._schedule_redraw()

    def _dirty_rect_for_snapshot(self, snap: RenderSnapshot) -> Tuple[int, int, int, int]:
        ox, oy = self._monitor_origin
        mw, mh = self._monitor_size
        ax = snap.anchor_x - ox
        ay = snap.anchor_y - oy
        meta = self.library.get(snap.group, snap.frame_index)
        dx, dy, dw, dh = meta.draw_origin(
            anchor_x=ax,
            anchor_y=ay,
            facing_right=snap.facing_right,
            scale=self.config.scale,
            squash_x=snap.squash_x,
            squash_y=snap.squash_y,
            center_anchor=snap.center_anchor,
        )
        pad = int(math.ceil(48 * self.config.scale))
        x0 = dx - pad
        y0 = dy - int(math.ceil(52 * self.config.scale))
        x1 = dx + dw + pad
        y1 = max(dy + dh + 20, int(math.ceil(ay + 20 * self.config.scale)))

        if snap.speech_text:
            half_pill = int(math.ceil(len(snap.speech_text) * 5.5 * self.config.scale + 28 * self.config.scale))
            x0 = min(x0, int(math.floor(ax - half_pill)))
            x1 = max(x1, int(math.ceil(ax + half_pill)))
            y0 = min(y0, max(0, int(math.floor(dy - 36 * self.config.scale))))

        if snap.extra_ball_offset is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            ebx = ax + snap.extra_ball_offset[0]
            eby = ay + snap.extra_ball_offset[1]
            ehw = int(math.ceil(bmeta.width * self.config.scale * 0.5)) + 6
            ehh = int(math.ceil(bmeta.height * self.config.scale * 0.5)) + 6
            x0 = min(x0, int(math.floor(ebx - ehw)))
            y0 = min(y0, int(math.floor(eby - ehh)))
            x1 = max(x1, int(math.ceil(ebx + ehw)))
            y1 = max(y1, int(math.ceil(eby + ehh)))

        if snap.ball_pos is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            blx = snap.ball_pos[0] - ox
            bly = snap.ball_pos[1] - oy
            bhw = int(math.ceil(bmeta.width * self.config.scale * 0.5)) + 8
            bhh = int(math.ceil(bmeta.height * self.config.scale * 0.5)) + 10
            x0 = min(x0, int(math.floor(blx - bhw)))
            y0 = min(y0, int(math.floor(bly - bhh)))
            x1 = max(x1, int(math.ceil(blx + bhw)))
            y1 = max(y1, int(math.ceil(bly + bhh)))
            floor_ly = float(self.brain.bounds.taskbar_y_at(snap.ball_pos[0])) - oy
            if floor_ly - bly <= max(60.0, 220.0 * self.config.scale):
                y0 = min(y0, int(math.floor(floor_ly - 10)))
                y1 = max(y1, int(math.ceil(floor_ly + 10)))

        for p in snap.particles:
            px = int(round(p.x - ox))
            py = int(round(p.y - oy))
            x0 = min(x0, px - 24)
            y0 = min(y0, py - 24)
            x1 = max(x1, px + 24)
            y1 = max(y1, py + 24)

        if self.config.debug_hud:
            x0 = min(x0, 4)
            y0 = min(y0, 4)
            x1 = max(x1, 240)
            y1 = max(y1, 32)

        x0 = max(0, min(max(0, mw - 1), x0))
        y0 = max(0, min(max(0, mh - 1), y0))
        x1 = max(x0 + 1, min(mw, x1))
        y1 = max(y0 + 1, min(mh, y1))
        return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))

    def _schedule_redraw(self) -> None:
        if self._paused:
            return
        cur = self._dirty_rect_for_snapshot(self._snapshot)
        damage = _union_rects(self._last_dirty_rect, cur)
        self._last_dirty_rect = cur
        self.queue_draw_area(*damage)

    def _update_input_mask(self) -> None:
        if self._menu_open or self._paused:
            return
        ox, oy = self._monitor_origin
        mw, mh = self._monitor_size
        snap = self._snapshot
        meta = self.library.get(snap.group, snap.frame_index)
        dx, dy, dw, dh = meta.draw_origin(
            anchor_x=snap.anchor_x - ox,
            anchor_y=snap.anchor_y - oy,
            facing_right=snap.facing_right,
            scale=self.config.scale,
            squash_x=snap.squash_x,
            squash_y=snap.squash_y,
            center_anchor=snap.center_anchor,
        )
        sx = dw / max(1, meta.width)
        sy = dh / max(1, meta.height)

        sig_list: List[Tuple[int, int, int, int]] = []
        for rx, ry, rw, rh in meta.get_input_rects(snap.facing_right):
            x = max(0, int(math.floor(dx + rx * sx)))
            y = max(0, int(math.floor(dy + ry * sy)))
            x2 = min(mw, int(math.ceil(dx + (rx + rw) * sx)))
            y2 = min(mh, int(math.ceil(dy + (ry + rh) * sy)))
            if x2 > x and y2 > y:
                sig_list.append((x, y, x2 - x, y2 - y))

        sig = tuple(sig_list)
        if sig == self._last_region_sig:
            return
        self._last_region_sig = sig

        region = cairo.Region()
        for x, y, w, h in sig_list:
            region.union(cairo.RectangleInt(x, y, w, h))
        self.input_shape_combine_region(region)

    def _on_tick(self) -> bool:
        if self._cleaned_up or self._paused:
            self._tick_source_id = None
            return False

        now = time.monotonic()
        dt = now - self._last_tick
        self._last_tick = now

        if now - self._last_bounds_check > 1.5:
            self._last_bounds_check = now
            self.brain.update_bounds(self._query_screen_bounds())

        if now - self._last_hour_check >= 60.0:
            self._last_hour_check = now
            self.brain.set_local_hour()

        self._flush_config_if_dirty(force=False)

        if self.ipc_server.available:
            for cmd in self.ipc_server.poll_commands():
                self.brain.handle_ipc_command(cmd)

        if self.config.perch_on_windows:
            win = self.active_window_probe.query()
            if win is not None:
                self.brain.set_active_window(
                    ActiveWindowInfo(
                        x=win.x,
                        y=win.y,
                        width=win.width,
                        height=win.height,
                        window_id=win.window_id,
                        title=win.title,
                    )
                )
            else:
                self.brain.set_active_window(None)
        else:
            self.brain.set_active_window(None)

        if self.config.mpris_reactive:
            playing, track = self.mpris_probe.query()
            self.brain.set_music_playing(playing, track)
        else:
            self.brain.set_music_playing(False, "")

        if not self._dragging:
            cur = self.cursor_probe.query()
            if cur is not None:
                self.brain.set_cursor_pos(float(cur[0]), float(cur[1]), dt)

        self._snapshot = self.brain.step(dt)
        self._dispatch_sound_events(self._snapshot)
        self._sync_active_monitor(now=now)
        self._update_input_mask()

        if self._tray_menu is not None and (now - self._last_tray_refresh) >= 1.0:
            self._last_tray_refresh = now
            self._refresh_tray_menu(force=False)

        low_motion = (
            self.brain.state
            in (
                CatState.SLEEP,
                CatState.SIT_IDLE,
                CatState.LIE_RELAXED,
                CatState.BACK_VIEW,
                CatState.PERCH_WINDOW,
            )
            and self._snapshot.speech_text is None
            and not self._snapshot.particles
            and self._snapshot.ball_pos is None
        )
        if low_motion:
            self._idle_tick_toggle = not self._idle_tick_toggle
            if self._idle_tick_toggle:
                return True

        sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
        if sig != self._last_render_sig:
            self._last_render_sig = sig
            self._schedule_redraw()
        return True

    def _on_draw(self, _widget: Gtk.Widget, ctx: cairo.Context) -> bool:
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()
        ctx.set_operator(cairo.OPERATOR_OVER)

        if self._paused:
            return False

        ox, oy = self._monitor_origin
        snap = self._snapshot
        ax = snap.anchor_x - ox
        ay = snap.anchor_y - oy
        meta = self.library.get(snap.group, snap.frame_index)
        surf = self._surfaces[(snap.group, snap.frame_index, snap.facing_right)]

        dx, dy, dw, dh = meta.draw_origin(
            anchor_x=ax,
            anchor_y=ay,
            facing_right=snap.facing_right,
            scale=self.config.scale,
            squash_x=snap.squash_x,
            squash_y=snap.squash_y,
            center_anchor=snap.center_anchor,
        )

        # 1. Soft translucent ellipse floor shadow
        if snap.shadow_alpha > 0.01:
            sh_w = max(24.0, 74.0 * self.config.scale * snap.shadow_scale)
            sh_h = max(8.0, 14.0 * self.config.scale * snap.shadow_scale)
            self._paint_shadow(ctx, ax, ay - 1.0 * self.config.scale, sh_w, sh_h, snap.shadow_alpha)

        # 2. Cat sprite
        ctx.save()
        ctx.translate(dx, dy)
        ctx.scale(dw / max(1, meta.width), dh / max(1, meta.height))
        ctx.set_source_surface(surf, 0, 0)
        ctx.get_source().set_filter(cairo.FILTER_GOOD)
        ctx.paint()
        ctx.restore()

        # 3. Extra red yarn ball prop on play frame 1
        if snap.extra_ball_offset is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            bsurf = self._surfaces[("prop_ball", 0, False)]
            bx = ax + snap.extra_ball_offset[0] - (bmeta.width * self.config.scale) * 0.5
            by = ay + snap.extra_ball_offset[1] - (bmeta.height * self.config.scale) * 0.5
            ctx.save()
            ctx.translate(bx, by)
            ctx.scale(self.config.scale, self.config.scale)
            ctx.set_source_surface(bsurf, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_GOOD)
            ctx.paint()
            ctx.restore()

        # 4. Interactive thrown red yarn ball + soft shadow
        if snap.ball_pos is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            bsurf = self._surfaces[("prop_ball", 0, False)]
            blx = snap.ball_pos[0] - ox
            bly = snap.ball_pos[1] - oy
            bw = bmeta.width * self.config.scale
            bh = bmeta.height * self.config.scale

            floor_ly = float(self.brain.bounds.taskbar_y_at(snap.ball_pos[0])) - oy
            dist_above = max(0.0, floor_ly - bly)
            height_ratio = min(1.0, dist_above / max(60.0, 220.0 * self.config.scale))
            b_sh_alpha = max(0.0, 0.30 * (1.0 - height_ratio))
            if b_sh_alpha > 0.02:
                b_sh_w = max(12.0, bw * 0.85 * (1.0 - 0.35 * height_ratio))
                b_sh_h = max(4.0, 7.0 * self.config.scale)
                self._paint_shadow(ctx, blx, floor_ly - 1.0 * self.config.scale, b_sh_w, b_sh_h, b_sh_alpha)

            ctx.save()
            ctx.translate(blx - bw * 0.5, bly - bh * 0.5)
            ctx.scale(self.config.scale, self.config.scale)
            ctx.set_source_surface(bsurf, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_GOOD)
            ctx.paint()
            ctx.restore()

        # 5. Floating particles
        if snap.particles:
            ctx.save()
            ctx.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            for p in snap.particles:
                a = p.alpha
                if a <= 0.01:
                    continue
                px = p.x - ox
                py = p.y - oy
                if p.kind == "heart":
                    ctx.set_font_size(14.0 * p.size)
                    ctx.set_source_rgba(1.0, 0.43, 0.57, a)
                    ctx.move_to(px, py)
                    ctx.show_text("♥")
                elif p.kind == "note":
                    ctx.set_font_size(14.0 * p.size)
                    ctx.set_source_rgba(0.06, 0.11, 0.14, a)
                    ctx.move_to(px + 1.0, py + 1.0)
                    ctx.show_text("♪")
                    ctx.set_source_rgba(0.22, 0.77, 0.73, a)
                    ctx.move_to(px, py)
                    ctx.show_text("♪")
                elif p.kind in ("z", "Z"):
                    ctx.set_font_size((15.0 if p.kind == "Z" else 11.0) * p.size)
                    ctx.set_source_rgba(0.2, 0.25, 0.4, a)
                    ctx.move_to(px + 1.0, py + 1.0)
                    ctx.show_text(p.kind)
                    ctx.set_source_rgba(0.88, 0.93, 1.0, a)
                    ctx.move_to(px, py)
                    ctx.show_text(p.kind)
                else:
                    ctx.set_font_size(13.0 * p.size)
                    ctx.set_source_rgba(1.0, 0.88, 0.43, a)
                    ctx.move_to(px, py)
                    ctx.show_text("✦")
            ctx.restore()

        # 6. Fleeting speech whisper pill
        if snap.speech_text and snap.speech_alpha > 0.02:
            sa = snap.speech_alpha
            ctx.save()
            ctx.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            ctx.set_font_size(11.0 * self.config.scale)
            ext = ctx.text_extents(snap.speech_text)
            pad_x = 9.0 * self.config.scale
            pad_y = 5.0 * self.config.scale
            bw = ext.width + pad_x * 2
            bh = ext.height + pad_y * 2
            bx = ax - bw * 0.5
            by = max(4.0, dy - bh - 6.0 * self.config.scale)
            r = bh * 0.45
            ctx.new_sub_path()
            ctx.arc(bx + bw - r, by + r, r, -math.pi * 0.5, 0.0)
            ctx.arc(bx + bw - r, by + bh - r, r, 0.0, math.pi * 0.5)
            ctx.arc(bx + r, by + bh - r, r, math.pi * 0.5, math.pi)
            ctx.arc(bx + r, by + r, r, math.pi, math.pi * 1.5)
            ctx.close_path()
            ctx.set_source_rgba(0.07, 0.09, 0.15, 0.90 * sa)
            ctx.fill_preserve()
            ctx.set_source_rgba(0.22, 0.77, 0.73, 0.92 * sa)
            ctx.set_line_width(1.3)
            ctx.stroke()
            ctx.set_source_rgba(0.94, 0.97, 1.0, sa)
            ctx.move_to(bx + pad_x - ext.x_bearing, by + pad_y - ext.y_bearing)
            ctx.show_text(snap.speech_text)
            ctx.restore()

        # 7. Optional debug HUD
        if self.config.debug_hud:
            ctx.save()
            ctx.set_source_rgba(0.06, 0.08, 0.13, 0.65)
            ctx.rectangle(4.0, 4.0, 232.0, 22.0)
            ctx.fill()
            ctx.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            ctx.set_font_size(11.0)
            ctx.set_source_rgba(1.0, 1.0, 1.0, 0.88)
            ctx.move_to(10.0, 19.0)
            ctx.show_text(f"{snap.state_name} ({int(snap.anchor_x)},{int(snap.anchor_y)})")
            ctx.restore()

        return False

    def _on_button_press(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 1:
            self._pressed_left = True
            self._dragging = False
            self._press_pos = (event.x, event.y)
            self._last_drag_time = time.monotonic()
            return True
        if event.button == 3:
            self._popup_menu(event)
            return True
        return False

    def _on_motion(self, _widget: Gtk.Widget, event: Gdk.EventMotion) -> bool:
        now = time.monotonic()
        ox, oy = self._monitor_origin
        gx = event.x + ox
        gy = event.y + oy
        if self._pressed_left:
            if not self._dragging:
                if math.hypot(event.x - self._press_pos[0], event.y - self._press_pos[1]) >= 6.0:
                    self._dragging = True
                    self.brain.start_drag(gx, gy)
            if self._dragging:
                dt = max(0.001, now - self._last_drag_time)
                self._last_drag_time = now
                self.brain.move_drag(gx, gy, dt)
                self._snapshot = self.brain._build_snapshot()
                self._update_input_mask()
                self._last_render_sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
                self._schedule_redraw()
                return True
        self.brain.set_cursor_pos(gx, gy, 1.0 / max(15, self.config.fps))
        return False

    def _on_button_release(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 1 and self._pressed_left:
            self._pressed_left = False
            if self._dragging:
                self._dragging = False
                self.brain.end_drag()
            else:
                now = time.monotonic()
                if now - self._last_click_time < 0.35:
                    self._last_click_time = 0.0
                    self.brain.on_double_click()
                else:
                    self._last_click_time = now
                    self.brain.on_click()
            return True
        return False

    # ------------------------------------------------------------------
    # System Tray (AyatanaAppIndicator3 / AppIndicator3) & Live Menus
    # ------------------------------------------------------------------

    def _tray_signature(self) -> Tuple[object, ...]:
        return (
            self.config.pet_name,
            self.brain.mood_label,
            self.config.total_pets,
            self._paused,
            self.config.roam_mode,
            self.config.cursor_mode,
            round(self.config.scale, 2),
            self.config.perch_on_windows,
            self.config.head_tracking,
            self.config.mpris_reactive,
            self.config.calm_mode,
            self.config.pomodoro_minutes,
            self.config.sound_enabled,
            round(self.config.sound_volume, 2),
            is_autostart_enabled(),
        )

    def _setup_tray(self) -> None:
        if _APP_INDICATOR_MOD is None:
            return
        try:
            icon_path = self.library.tray_icon_path
            has_icon = icon_path.exists()
            initial_icon = icon_path.stem if has_icon else "face-smile"
            ind = _APP_INDICATOR_MOD.Indicator.new(
                "linux-cat-pet",
                initial_icon,
                _APP_INDICATOR_MOD.IndicatorCategory.APPLICATION_STATUS,
            )
            if has_icon:
                if hasattr(ind, "set_icon_theme_path"):
                    ind.set_icon_theme_path(str(icon_path.parent))
                    if hasattr(ind, "set_icon_full"):
                        ind.set_icon_full(icon_path.stem, f"{self.config.pet_name} — Desktop Cat")
                elif hasattr(ind, "set_icon_full"):
                    ind.set_icon_full(str(icon_path), f"{self.config.pet_name} — Desktop Cat")
            ind.set_status(_APP_INDICATOR_MOD.IndicatorStatus.ACTIVE)

            tray_menu = Gtk.Menu()
            self._indicator = ind
            self._tray_menu = tray_menu
            self._has_tray = True
            self._refresh_tray_menu(force=True)
            ind.set_menu(tray_menu)
        except Exception:
            self._indicator = None
            if self._tray_menu is not None:
                self._tray_menu.destroy()
                self._tray_menu = None
            self._has_tray = False

    def _refresh_tray_menu(self, force: bool = False) -> None:
        if self._tray_menu is None or self._cleaned_up:
            return
        sig = self._tray_signature()
        if not force and sig == self._last_tray_sig:
            return
        self._last_tray_sig = sig
        self._rebuilding_tray_menu = True
        try:
            _clear_menu(self._tray_menu)
            self._populate_menu(self._tray_menu)
            self._tray_menu.show_all()
        finally:
            self._rebuilding_tray_menu = False

    def _populate_menu(self, menu: Gtk.Menu) -> None:
        def add_item(target: Gtk.Menu, label: str, cb: Callable[[], None]) -> Gtk.MenuItem:
            it = Gtk.MenuItem(label=label)
            it.connect("activate", lambda *_: cb())
            target.append(it)
            return it

        def add_check(target: Gtk.Menu, label: str, checked: bool, cb: Callable[[bool], None]) -> Gtk.CheckMenuItem:
            it = Gtk.CheckMenuItem(label=label)
            it.set_active(bool(checked))

            def _on_toggled(widget: Gtk.CheckMenuItem) -> None:
                if not self._rebuilding_tray_menu:
                    cb(bool(widget.get_active()))

            it.connect("toggled", _on_toggled)
            target.append(it)
            return it

        def add_radio_choice(
            target: Gtk.Menu,
            label: str,
            selected: bool,
            cb: Callable[[], None],
        ) -> Gtk.CheckMenuItem:
            it = Gtk.CheckMenuItem(label=label)
            it.set_draw_as_radio(True)
            it.set_active(bool(selected))

            def _on_activate(_widget: Gtk.CheckMenuItem) -> None:
                if not self._rebuilding_tray_menu:
                    cb()

            it.connect("activate", _on_activate)
            target.append(it)
            return it

        def add_submenu(title: str) -> Gtk.Menu:
            parent = Gtk.MenuItem(label=title)
            sub = Gtk.Menu()
            parent.set_submenu(sub)
            menu.append(parent)
            return sub

        status_item = Gtk.MenuItem(
            label=f"🐾 {self.config.pet_name} — {self.brain.mood_label} (Pets: {self.config.total_pets})"
        )
        status_item.set_sensitive(False)
        menu.append(status_item)
        menu.append(Gtk.SeparatorMenuItem())

        add_item(menu, "Toss Red Yarn Ball 🧶", self.brain.toss_ball)
        add_item(menu, f"Call '{self.config.pet_name}!' ♪", self.brain.command_call_miku)
        add_item(menu, f"{self.config.pet_name} 39 ♪ Mode", self.brain.command_miku_jam)
        add_item(menu, "Play with Red Ball", self.brain.command_play)
        add_item(menu, "Stretch", self.brain.command_stretch)
        add_item(menu, "Sleep on Taskbar", self.brain.command_sleep_on_taskbar)
        add_item(menu, "Chase Mouse Cursor", self.brain.command_chase_cursor)
        add_item(menu, "Walk / Explore", self.brain.command_wake_and_walk)
        menu.append(Gtk.SeparatorMenuItem())

        roam_menu = add_submenu("Roam Area")
        for label, key in [("Full Screen + Taskbar", "fullscreen"), ("Taskbar Only", "taskbar")]:
            add_radio_choice(roam_menu, label, self.config.roam_mode == key, lambda k=key: self._set_roam(k))

        cursor_menu = add_submenu("Mouse Cursor Behavior")
        for label, key in [
            ("Playful (Smart Offset)", "playful"),
            ("Always Chase", "chase"),
            ("Ignore Cursor", "ignore"),
        ]:
            add_radio_choice(cursor_menu, label, self.config.cursor_mode == key, lambda k=key: self._set_cursor(k))

        scale_menu = add_submenu("Cat Size")
        for label, val in [
            ("Small (0.75x)", 0.75),
            ("Normal (1.0x)", 1.0),
            ("Large (1.3x)", 1.3),
            ("Chonky (1.6x)", 1.6),
        ]:
            add_radio_choice(
                scale_menu,
                label,
                abs(self.config.scale - val) < 0.05,
                lambda v=val: self._set_scale(v),
            )

        behavior_menu = add_submenu("Behavior")
        add_check(behavior_menu, "Perch on Windows", self.config.perch_on_windows, self._set_perch_on_windows)
        add_check(behavior_menu, "Head Tracks Cursor", self.config.head_tracking, self._set_head_tracking)
        add_check(behavior_menu, "Music Reactive (MPRIS ♪)", self.config.mpris_reactive, self._set_mpris_reactive)
        add_check(behavior_menu, "Calm Mode (More Naps)", self.config.calm_mode, self._set_calm_mode)

        pomo_menu = add_submenu("Pomodoro Stretch")
        for mins in POMODORO_INTERVALS:
            label = "Off" if mins == 0 else f"{mins} min"
            add_radio_choice(pomo_menu, label, self.config.pomodoro_minutes == mins, lambda m=mins: self._set_pomodoro(m))

        sound_menu = add_submenu("Sound Effects")
        add_check(sound_menu, "Enable Soft Cat Sounds", self.config.sound_enabled, self._set_sound_enabled)
        sound_menu.append(Gtk.SeparatorMenuItem())
        for label, vol in [("Volume: Quiet (20%)", 0.20), ("Volume: Soft (35%)", 0.35), ("Volume: Medium (60%)", 0.60)]:
            add_radio_choice(
                sound_menu,
                label,
                abs(self.config.sound_volume - vol) < 0.05,
                lambda v=vol: self._set_sound_volume(v),
            )

        menu.append(Gtk.SeparatorMenuItem())
        add_check(menu, "Launch on Login (Autostart)", is_autostart_enabled(), self._set_autostart_enabled)
        add_item(menu, "Check for Updates...", self._check_updates)

        menu.append(Gtk.SeparatorMenuItem())
        if self._has_tray:
            add_item(menu, "Resume Cat" if self._paused else "Pause / Hide Cat", self._toggle_pause)
        add_item(menu, "Quit", self._quit_app)

    def _popup_menu(self, event: Gdk.EventButton) -> None:
        if self._active_menu is not None:
            self._active_menu.destroy()
            self._active_menu = None
        self._menu_open = True
        menu = Gtk.Menu()
        self._active_menu = menu
        self._populate_menu(menu)
        menu.connect("deactivate", self._on_menu_closed)
        menu.show_all()
        menu.popup_at_pointer(event)

    def _on_menu_closed(self, menu: Gtk.Menu) -> None:
        self._menu_open = False
        GLib.idle_add(self._destroy_menu, menu)
        self._update_input_mask()

    def _destroy_menu(self, menu: Gtk.Menu) -> bool:
        if self._active_menu is menu:
            self._active_menu = None
        menu.destroy()
        return False

    # ------------------------------------------------------------------
    # Menu Settings, Autostart, Pause, and Thread-Safe Update Checker
    # ------------------------------------------------------------------

    def _set_roam(self, mode: str) -> None:
        self.config.roam_mode = mode
        save_config(self.config)
        self._refresh_tray_menu(force=True)

    def _set_cursor(self, mode: str) -> None:
        self.config.cursor_mode = mode
        save_config(self.config)
        self._refresh_tray_menu(force=True)

    def _set_scale(self, scale: float) -> None:
        self.config.scale = scale
        save_config(self.config)
        self._last_render_sig = None
        self._update_input_mask()
        self._schedule_redraw()
        self._refresh_tray_menu(force=True)

    def _set_perch_on_windows(self, enabled: bool) -> None:
        self.config.perch_on_windows = bool(enabled)
        if not self.config.perch_on_windows:
            self.brain.set_active_window(None)
        save_config(self.config)
        self._refresh_tray_menu(force=True)

    def _set_head_tracking(self, enabled: bool) -> None:
        self.config.head_tracking = bool(enabled)
        save_config(self.config)
        self._refresh_tray_menu(force=True)

    def _set_mpris_reactive(self, enabled: bool) -> None:
        self.config.mpris_reactive = bool(enabled)
        if not self.config.mpris_reactive:
            self.brain.set_music_playing(False, "")
        save_config(self.config)
        self._refresh_tray_menu(force=True)

    def _set_calm_mode(self, enabled: bool) -> None:
        self.config.calm_mode = bool(enabled)
        save_config(self.config)
        self._refresh_tray_menu(force=True)

    def _set_pomodoro(self, minutes: int) -> None:
        self.config.pomodoro_minutes = int(minutes)
        save_config(self.config)
        self.brain.reset_pomodoro()
        self.brain._set_speech("pomodoro off" if minutes == 0 else f"pomodoro {minutes}m ♪", 1.8)
        self._snapshot = self.brain._build_snapshot()
        self._last_render_sig = None
        self._schedule_redraw()
        self._refresh_tray_menu(force=True)

    def _set_sound_enabled(self, enabled: bool) -> None:
        self.config.sound_enabled = bool(enabled)
        self.sound_engine.set_enabled(self.config.sound_enabled)
        save_config(self.config)
        self._refresh_tray_menu(force=True)

    def _set_sound_volume(self, volume: float) -> None:
        self.config.sound_volume = float(volume)
        self.sound_engine.set_volume(self.config.sound_volume)
        save_config(self.config)
        self._refresh_tray_menu(force=True)

    def _set_autostart_enabled(self, enabled: bool) -> None:
        ok = set_autostart(bool(enabled), assets_dir=self.library.assets_dir)
        if ok:
            self.brain._set_speech("autostart enabled ♪" if enabled else "autostart disabled", 1.8)
        else:
            self.brain._set_speech("autostart failed", 1.8)
        self._snapshot = self.brain._build_snapshot()
        self._last_render_sig = None
        self._schedule_redraw()
        self._refresh_tray_menu(force=True)

    def _toggle_pause(self) -> None:
        if not self._has_tray and not self._paused:
            return
        self._paused = not self._paused
        if self._paused:
            if self._tick_source_id is not None:
                GLib.source_remove(self._tick_source_id)
                self._tick_source_id = None
            self.hide()
        else:
            self._last_tick = time.monotonic()
            self._last_render_sig = None
            self._last_dirty_rect = None
            self._last_region_sig = None
            self.show_all()
            self._update_input_mask()
            self._schedule_redraw()
            if self._tick_source_id is None and not self._cleaned_up:
                interval_ms = max(16, int(round(1000.0 / self.config.fps)))
                self._tick_source_id = GLib.timeout_add(interval_ms, self._on_tick)
        self._refresh_tray_menu(force=True)

    def _check_updates(self) -> None:
        if self._update_check_pending:
            return
        self._update_check_pending = True
        self.brain._set_speech("checking updates...", 1.8)
        self._snapshot = self.brain._build_snapshot()
        self._last_render_sig = None
        self._schedule_redraw()

        def _on_bg_result(res: Optional[Tuple[str, str]]) -> None:
            # Marshal strictly back to the GTK main loop; never touch GTK from worker thread.
            GLib.idle_add(self._handle_update_result, res)

        check_latest_release_async(__version__, _on_bg_result)

    def _handle_update_result(self, res: Optional[Tuple[str, str]]) -> bool:
        self._update_check_pending = False
        if self._cleaned_up:
            return False

        if res is None:
            msg = "Could not check updates (network unavailable)."
            self.brain._set_speech("update check failed", 2.2)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self._schedule_redraw()
            if self._paused:
                self._show_info_dialog("Miku — Update Check", msg)
            return False

        tag, url = res
        if url:
            self.brain._spawn_notes(2)
            self.brain._set_speech(f"Update {tag} available!", 3.2)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self._schedule_redraw()
            self._show_update_dialog(tag, url)
        else:
            self.brain._set_speech(f"Up to date (v{__version__}) ♪", 2.2)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self._schedule_redraw()
            if self._paused:
                self._show_info_dialog("Miku — Update Check", f"Miku is up to date (v{__version__})!")
        return False

    def _dismiss_active_dialog(self) -> None:
        if self._active_dialog is not None:
            self._active_dialog.destroy()
            self._active_dialog = None

    def _show_info_dialog(self, title: str, message: str) -> None:
        self._dismiss_active_dialog()
        dlg = Gtk.MessageDialog(
            flags=0,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.CLOSE,
            text=title,
        )
        dlg.format_secondary_text(message)
        dlg.connect("response", self._on_info_dialog_response)
        self._active_dialog = dlg
        dlg.show_all()

    def _on_info_dialog_response(self, dlg: Gtk.Dialog, _response_id: int) -> None:
        if self._active_dialog is dlg:
            self._active_dialog = None
        dlg.destroy()

    def _show_update_dialog(self, tag: str, url: str) -> None:
        self._dismiss_active_dialog()
        dlg = Gtk.MessageDialog(
            flags=0,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.NONE,
            text=f"Miku {tag} is available!",
        )
        dlg.format_secondary_text(f"Current version: v{__version__}\nRelease page: {url}")
        dlg.add_button("Open Releases", Gtk.ResponseType.ACCEPT)
        dlg.add_button("Close", Gtk.ResponseType.CLOSE)

        def _on_response(dialog: Gtk.Dialog, resp_id: int) -> None:
            if resp_id == Gtk.ResponseType.ACCEPT:
                try:
                    Gtk.show_uri_on_window(None, url, Gdk.CURRENT_TIME)
                except Exception:
                    try:
                        webbrowser.open(url)
                    except Exception:
                        pass
            if self._active_dialog is dialog:
                self._active_dialog = None
            dialog.destroy()

        dlg.connect("response", _on_response)
        self._active_dialog = dlg
        dlg.show_all()

    def _on_destroy(self, *_args) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._tick_source_id is not None:
            GLib.source_remove(self._tick_source_id)
            self._tick_source_id = None
        if self._active_menu is not None:
            self._active_menu.destroy()
            self._active_menu = None
        self._dismiss_active_dialog()
        if self._indicator is not None and _APP_INDICATOR_MOD is not None:
            try:
                self._indicator.set_status(_APP_INDICATOR_MOD.IndicatorStatus.PASSIVE)
            except Exception:
                pass
            self._indicator = None
        if self._tray_menu is not None:
            self._tray_menu.destroy()
            self._tray_menu = None
        self.active_window_probe.close()
        self.mpris_probe.close()
        self.ipc_server.close()
        self.sound_engine.cleanup()
        self._flush_config_if_dirty(force=True)
        if Gtk.main_level() > 0:
            Gtk.main_quit()

    def _quit_app(self) -> None:
        self._flush_config_if_dirty(force=True)
        self.destroy()


def run_wayland_app(
    library: SpriteLibrary,
    config: PetConfig,
    initial_commands: Sequence[str] = (),
) -> int:
    win = WaylandCatOverlay(library, config, initial_commands=initial_commands)
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win._quit_app))
    try:
        Gtk.main()
    finally:
        win._on_destroy()
    return 0
