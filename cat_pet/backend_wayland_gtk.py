"""Native Wayland desktop pet overlay backend via GTK3 + gtk-layer-shell."""

from __future__ import annotations

import math
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from dataclasses import fields
from pathlib import Path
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
    InstallInfo,
    IpcServer,
    MprisMusicProbe,
    ReleaseUpdateInfo,
    WaylandCursorProbe,
    apply_update_and_prepare_relaunch,
    build_virtual_screen_bounds,
    clean_relaunch_env,
    cleanup_user_data,
    detect_install_mode,
    detect_linux_session,
    download_and_verify_update,
    fetch_release_update_info,
    format_cleanup_summary,
    is_autostart_enabled,
    is_gnome_extension_active,
    is_window_fullscreen,
    parse_hotkey_spec,
    refresh_autostart_if_enabled,
    set_autostart,
    setup_wayland_hotkey,
)
from .sound import SoundEngine
from .sprites import SpriteFrameMeta, SpriteLibrary
from .ui_settings_gtk import MikuSettingsWindow


def _render_signature(snap: RenderSnapshot, debug_hud: bool = False) -> Tuple[object, ...]:
    if snap.is_hidden:
        return (True,)
    particles_sig = tuple(
        (p.kind, int(round(p.x)), int(round(p.y)), int(round(p.alpha * 32)))
        for p in snap.particles
    )
    ball_sig = (
        (int(round(snap.ball_pos[0])), int(round(snap.ball_pos[1])))
        if snap.ball_pos is not None
        else None
    )
    treat_sig = (
        (int(round(snap.treat_pos[0])), int(round(snap.treat_pos[1])))
        if snap.treat_pos is not None
        else None
    )
    return (
        False,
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
        round(snap.cat_alpha, 3),
        snap.extra_ball_offset,
        ball_sig,
        treat_sig,
        snap.speech_text,
        round(snap.speech_alpha, 2),
        particles_sig,
        snap.portal_active,
        int(round(snap.portal_x)) if snap.portal_active else 0,
        int(round(snap.portal_y)) if snap.portal_active else 0,
        snap.portal_frame if snap.portal_active else 0,
        round(snap.portal_scale, 3) if snap.portal_active else 0.0,
        round(snap.portal_alpha, 3) if snap.portal_active else 0.0,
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
        self._install_info: InstallInfo = detect_install_mode()

        refresh_autostart_if_enabled(self.library.assets_dir)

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
        self._update_install_pending = False
        self._latest_update_info: Optional[ReleaseUpdateInfo] = None
        self._update_cancel_event: threading.Event = threading.Event()
        self._update_status_text: str = f"Current version: v{__version__}"
        self._update_busy = False
        self._update_progress_pct = -1
        self._auto_check_source_id: Optional[int] = None
        self._tick_source_id: Optional[int] = None
        self._tick_interval_ms: int = 0
        self._gnome_ext_active: Optional[bool] = None
        self._gnome_probe_in_flight = False
        self._hotkey_status: str = (
            f"Wayland mode ({self.session.compositor}): use Setup DE Shortcut or paste the snippet below "
            f"for '{config.hide_hotkey}'."
        )
        self._settings_win: Optional[MikuSettingsWindow] = None
        self._active_menu: Optional[Gtk.Menu] = None
        self._active_dialog: Optional[Gtk.Dialog] = None
        self._indicator: object = None
        self._tray_menu: Optional[Gtk.Menu] = None
        self._has_tray = False
        self._last_tray_sig: Optional[Tuple[object, ...]] = None
        self._last_region_sig: Optional[Tuple[Tuple[int, int, int, int], ...]] = None
        self._last_render_sig: Optional[Tuple[object, ...]] = None
        self._last_dirty_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_portal_rect: Optional[Tuple[int, int, int, int]] = None
        self._idle_tick_toggle = False
        self._cleaned_up = False
        self._config_dirty = False
        self._config_purged = False
        self._autostart_enabled_cached: bool = is_autostart_enabled()

        bounds = self._query_screen_bounds(initial=True)
        self.brain = CatBrain(bounds=bounds, config=config)
        self.brain.set_local_hour()
        self.brain._on_pet_callback = self._mark_config_dirty
        self.brain._on_treat_callback = self._mark_config_dirty

        if initial_commands:
            self._sample_cursor_for_portal(0.033)
            for cmd in initial_commands:
                self._process_ipc_command(cmd, allow_settings_now=False)
        else:
            self.brain.greet_on_launch()

        self._snapshot: RenderSnapshot = self.brain.step(1.0 / max(15, config.fps))
        self._paused = bool(self._snapshot.is_hidden)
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
        self._last_render_sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
        self._schedule_redraw()

        self._set_tick_interval(220 if self._snapshot.is_hidden else self._active_tick_ms())

        if self.session.compositor == "gnome":
            self._start_gnome_extension_probe()

        if (
            self.config.auto_check_updates
            and (time.time() - float(self.config.last_update_check_ts)) >= 86400.0
        ):
            self._auto_check_source_id = GLib.timeout_add(1500, self._trigger_startup_update_check)

    def _get_surface(self, meta: SpriteFrameMeta, facing_right: bool) -> cairo.ImageSurface:
        mirrored = bool(facing_right) and meta.group != "portal"
        key = (meta.group, meta.index, mirrored)
        surf = self._surfaces.get(key)
        if surf is None:
            pb = GdkPixbuf.Pixbuf.new_from_file(str(meta.path))
            if mirrored:
                pb = pb.flip(True)
            surf = Gdk.cairo_surface_create_from_pixbuf(pb, 1, None)
            self._surfaces[key] = surf
        return surf

    def _load_surfaces(self) -> None:
        """Pre-warm startup surfaces; remaining frames decode lazily on demand."""
        if "idle" in self.library.groups:
            self._get_surface(self.library.get("idle", 0), False)
        if "prop_ball" in self.library.groups:
            self._get_surface(self.library.get("prop_ball", 0), False)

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
        if self._settings_win is not None and not self._cleaned_up:
            self._sync_settings_window()

    def _flush_config_if_dirty(self, force: bool = False) -> None:
        if self._config_purged:
            self._config_dirty = False
            return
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
        self._last_portal_rect = None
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

    def _portal_rect_for_snapshot(self, snap: RenderSnapshot) -> Optional[Tuple[int, int, int, int]]:
        if not snap.portal_active or snap.portal_scale <= 0.01 or snap.portal_alpha <= 0.01:
            return None
        if "portal" not in self.library.groups:
            return None
        ox, oy = self._monitor_origin
        mw, mh = self._monitor_size
        p_meta = self.library.get("portal", snap.portal_frame)
        pdx, pdy, pdw, pdh = p_meta.draw_origin(
            anchor_x=snap.portal_x - ox,
            anchor_y=snap.portal_y - oy,
            facing_right=False,
            scale=self.config.scale,
            squash_x=snap.portal_scale,
            squash_y=snap.portal_scale,
            center_anchor=True,
        )
        halo_pad_x = int(math.ceil(max(12.0, pdw * 0.25 + 6.0 * self.config.scale)))
        halo_pad_y = int(math.ceil(max(12.0, pdh * 0.20 + 6.0 * self.config.scale)))
        x0 = max(0, min(max(0, mw - 1), pdx - halo_pad_x))
        y0 = max(0, min(max(0, mh - 1), pdy - halo_pad_y))
        x1 = max(x0 + 1, min(mw, pdx + pdw + halo_pad_x))
        y1 = max(y0 + 1, min(mh, pdy + pdh + halo_pad_y))
        return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))

    def _dirty_rect_for_snapshot(
        self,
        snap: RenderSnapshot,
        portal_rect: Optional[Tuple[int, int, int, int]] = None,
    ) -> Tuple[int, int, int, int]:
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

        if portal_rect is not None:
            px, py, pw, ph = portal_rect
            x0 = min(x0, px)
            y0 = min(y0, py)
            x1 = max(x1, px + pw)
            y1 = max(y1, py + ph)

        if snap.speech_text:
            half_pill = int(math.ceil(len(snap.speech_text) * 6.5 * self.config.scale + 28 * self.config.scale))
            pill_w = half_pill * 2
            max_bx = max(4, mw - pill_w - 4)
            bx0 = max(4, min(max_bx, int(math.floor(ax - half_pill))))
            x0 = min(x0, bx0 - 4)
            x1 = max(x1, bx0 + pill_w + 4)
            y0 = min(y0, max(0, int(math.floor(dy - 36 * self.config.scale))))

        if snap.extra_ball_offset is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            ebx = ax + snap.extra_ball_offset[0]
            eby = ay + snap.extra_ball_offset[1]
            ehw = int(math.ceil(bmeta.logical_width * self.config.scale * 0.5)) + 6
            ehh = int(math.ceil(bmeta.logical_height * self.config.scale * 0.5)) + 6
            x0 = min(x0, int(math.floor(ebx - ehw)))
            y0 = min(y0, int(math.floor(eby - ehh)))
            x1 = max(x1, int(math.ceil(ebx + ehw)))
            y1 = max(y1, int(math.ceil(eby + ehh)))

        for prop_pt in (snap.ball_pos, snap.treat_pos):
            if prop_pt is None:
                continue
            if prop_pt is snap.ball_pos and "prop_ball" in self.library.groups:
                bmeta = self.library.get("prop_ball", 0)
                pw, ph = bmeta.logical_width, bmeta.logical_height
            elif prop_pt is snap.treat_pos:
                pw, ph = 26.0, 18.0
            else:
                continue
            blx = prop_pt[0] - ox
            bly = prop_pt[1] - oy
            bhw = int(math.ceil(pw * self.config.scale * 0.5)) + 8
            bhh = int(math.ceil(ph * self.config.scale * 0.5)) + 10
            x0 = min(x0, int(math.floor(blx - bhw)))
            y0 = min(y0, int(math.floor(bly - bhh)))
            x1 = max(x1, int(math.ceil(blx + bhw)))
            y1 = max(y1, int(math.ceil(bly + bhh)))
            floor_ly = float(self.brain.bounds.taskbar_y_at(prop_pt[0])) - oy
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
        snap = self._snapshot
        if snap.is_hidden:
            damage: Optional[Tuple[int, int, int, int]] = self._last_dirty_rect
            if self._last_portal_rect is not None:
                damage = _union_rects(damage, self._last_portal_rect)
            self._last_dirty_rect = None
            self._last_portal_rect = None
            if damage is not None:
                self.queue_draw_area(*damage)
            else:
                self.queue_draw()
            return

        cur_portal = self._portal_rect_for_snapshot(snap)
        cur = self._dirty_rect_for_snapshot(snap, portal_rect=cur_portal)
        damage = _union_rects(self._last_dirty_rect, cur)
        if self._last_portal_rect is not None:
            damage = _union_rects(damage, self._last_portal_rect)
        self._last_dirty_rect = cur
        self._last_portal_rect = cur_portal
        self.queue_draw_area(*damage)

    def _update_input_mask(self) -> None:
        if self._menu_open:
            return
        snap = self._snapshot
        if snap.is_hidden or snap.cat_alpha <= 0.05:
            if self._last_region_sig != ():
                self._last_region_sig = ()
                self.input_shape_combine_region(cairo.Region())
            return

        ox, oy = self._monitor_origin
        mw, mh = self._monitor_size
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

    def _active_tick_ms(self) -> int:
        return max(16, int(round(1000.0 / max(15, int(self.config.fps)))))

    def _set_tick_interval(self, interval_ms: int) -> None:
        interval_ms = max(16, int(interval_ms))
        if self._cleaned_up:
            return
        if self._tick_source_id is not None and self._tick_interval_ms == interval_ms:
            return
        if self._tick_source_id is not None:
            GLib.source_remove(self._tick_source_id)
            self._tick_source_id = None
        self._tick_interval_ms = interval_ms
        self._tick_source_id = GLib.timeout_add(interval_ms, self._on_tick)

    def _sample_cursor_for_portal(self, dt: float = 0.033) -> None:
        cur = self.cursor_probe.query()
        if cur is not None:
            self.brain.set_cursor_pos(float(cur[0]), float(cur[1]), dt)

    def _process_ipc_command(self, cmd: str, *, allow_settings_now: bool = True) -> None:
        action = str(cmd or "").strip().lower()
        if not action:
            return
        if action == "settings":
            if allow_settings_now:
                self._open_settings()
            else:
                GLib.idle_add(self._open_settings_idle)
            return
        if action in ("toggle_hide", "toggle", "hide_toggle", "show"):
            self._sample_cursor_for_portal(0.033)
        self.brain.handle_ipc_command(action)

    def _on_tick(self) -> bool:
        if self._cleaned_up:
            self._tick_source_id = None
            return False

        my_source_id = self._tick_source_id
        now = time.monotonic()
        dt = now - self._last_tick
        self._last_tick = now

        was_hidden = self.brain.is_hidden

        if now - self._last_bounds_check > 1.5:
            self._last_bounds_check = now
            self.brain.update_bounds(self._query_screen_bounds())

        if now - self._last_hour_check >= 60.0:
            self._last_hour_check = now
            self.brain.set_local_hour()

        self._flush_config_if_dirty(force=False)

        if self.ipc_server.available:
            for cmd in self.ipc_server.poll_commands():
                self._process_ipc_command(cmd, allow_settings_now=True)

        need_win_probe = bool(self.config.perch_on_windows or self.config.auto_hide_fullscreen)
        win = self.active_window_probe.query() if need_win_probe else None
        if self.config.perch_on_windows and not self.brain.is_hidden:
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

        if self.config.auto_hide_fullscreen:
            fs_active = is_window_fullscreen(win, self.brain.bounds)
            if not fs_active and self.brain.is_hidden and self.brain.hidden_by_fullscreen:
                self._sample_cursor_for_portal(0.033)
            self.brain.set_fullscreen_active(fs_active)
        else:
            if self.brain.hidden_by_fullscreen:
                self._sample_cursor_for_portal(0.033)
                self.brain.start_portal_show(target_cursor=False)
            else:
                self.brain.set_fullscreen_active(False)

        if was_hidden and not self.brain.is_hidden:
            self._paused = False
            self._idle_tick_toggle = False
            self._set_tick_interval(self._active_tick_ms())

        if not self.brain.is_hidden:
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

        now_hidden = self._snapshot.is_hidden
        self._paused = now_hidden

        if now_hidden and not was_hidden:
            self._set_tick_interval(220)
            self._update_input_mask()
            self._last_render_sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
            self._schedule_redraw()
            self._refresh_tray_menu(force=True)
            self._sync_settings_window()
            return (not self._cleaned_up) and (self._tick_source_id == my_source_id)

        if not now_hidden and was_hidden:
            self._set_tick_interval(self._active_tick_ms())
            self._sync_active_monitor(now=now, force=True)
            self._update_input_mask()
            self._last_render_sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
            self._schedule_redraw()
            self._refresh_tray_menu(force=True)
            self._sync_settings_window()
            return (not self._cleaned_up) and (self._tick_source_id == my_source_id)

        if now_hidden:
            if self._tray_menu is not None and (now - self._last_tray_refresh) >= 1.0:
                self._last_tray_refresh = now
                self._refresh_tray_menu(force=False)
            return (not self._cleaned_up) and (self._tick_source_id == my_source_id)

        self._sync_active_monitor(now=now)
        self._update_input_mask()

        if self._tray_menu is not None and (now - self._last_tray_refresh) >= 1.0:
            self._last_tray_refresh = now
            self._refresh_tray_menu(force=False)

        head_track_active = self.config.head_tracking and self.brain.state in (
            CatState.SIT_IDLE,
            CatState.PERCH_WINDOW,
        )
        low_motion = (
            self.brain.state
            in (
                CatState.SLEEP,
                CatState.SIT_IDLE,
                CatState.LIE_RELAXED,
                CatState.BACK_VIEW,
                CatState.PERCH_WINDOW,
            )
            and not head_track_active
            and self._snapshot.speech_text is None
            and not self._snapshot.particles
            and self._snapshot.ball_pos is None
            and self._snapshot.treat_pos is None
            and not self._snapshot.portal_active
        )
        if low_motion:
            self._idle_tick_toggle = not self._idle_tick_toggle
            if self._idle_tick_toggle:
                return (not self._cleaned_up) and (self._tick_source_id == my_source_id)

        sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
        if sig != self._last_render_sig:
            self._last_render_sig = sig
            self._schedule_redraw()
        return (not self._cleaned_up) and (self._tick_source_id == my_source_id)

    def _on_draw(self, _widget: Gtk.Widget, ctx: cairo.Context) -> bool:
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()
        ctx.set_operator(cairo.OPERATOR_OVER)

        snap = self._snapshot
        if snap.is_hidden:
            return False

        ox, oy = self._monitor_origin
        ax = snap.anchor_x - ox
        ay = snap.anchor_y - oy
        meta = self.library.get(snap.group, snap.frame_index)
        surf = self._get_surface(meta, snap.facing_right)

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

        # 1b. Glowing Miku-teal (#39C5BB) portal behind Miku when active
        if (
            snap.portal_active
            and snap.portal_scale > 0.01
            and snap.portal_alpha > 0.01
            and "portal" in self.library.groups
        ):
            plx = snap.portal_x - ox
            ply = snap.portal_y - oy
            p_meta = self.library.get("portal", snap.portal_frame)
            psurf = self._get_surface(p_meta, False)
            pdx, pdy, pdw, pdh = p_meta.draw_origin(
                anchor_x=plx,
                anchor_y=ply,
                facing_right=False,
                scale=self.config.scale,
                squash_x=snap.portal_scale,
                squash_y=snap.portal_scale,
                center_anchor=True,
            )
            pcx = pdx + pdw * 0.5
            pcy = pdy + pdh * 0.5
            pa = max(0.0, min(1.0, snap.portal_alpha))
            halo_rx = max(6.0, pdw * 0.62)
            halo_ry = max(8.0, pdh * 0.58)

            ctx.save()
            ctx.translate(pcx, pcy)
            ctx.scale(halo_rx, halo_ry)
            grad = cairo.RadialGradient(0.0, 0.0, 0.25, 0.0, 0.0, 1.0)
            grad.add_color_stop_rgba(0.0, 0.224, 0.773, 0.733, 0.28 * pa)
            grad.add_color_stop_rgba(0.65, 0.224, 0.773, 0.733, 0.14 * pa)
            grad.add_color_stop_rgba(1.0, 0.224, 0.773, 0.733, 0.0)
            ctx.set_source(grad)
            ctx.new_path()
            ctx.arc(0.0, 0.0, 1.0, 0.0, 2.0 * math.pi)
            ctx.fill()
            ctx.restore()

            ctx.save()
            ctx.new_path()
            ctx.save()
            ctx.translate(pcx, pcy)
            ctx.scale(max(4.0, pdw * 0.48), max(6.0, pdh * 0.47))
            ctx.arc(0.0, 0.0, 1.0, 0.0, 2.0 * math.pi)
            ctx.restore()
            ctx.set_source_rgba(0.224, 0.773, 0.733, 0.44 * pa)
            ctx.set_line_width(max(1.2, 2.2 * self.config.scale * snap.portal_scale))
            ctx.stroke()
            ctx.restore()

            ctx.save()
            ctx.translate(pdx, pdy)
            ctx.scale(pdw / max(1, p_meta.width), pdh / max(1, p_meta.height))
            ctx.set_source_surface(psurf, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_GOOD)
            ctx.paint_with_alpha(pa)
            ctx.restore()

        # 2. Cat sprite
        if snap.cat_alpha > 0.01:
            ctx.save()
            ctx.translate(dx, dy)
            ctx.scale(dw / max(1, meta.width), dh / max(1, meta.height))
            ctx.set_source_surface(surf, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_GOOD)
            ctx.paint_with_alpha(max(0.0, min(1.0, snap.cat_alpha)))
            ctx.restore()

        # 3. Extra red yarn ball prop on play frame 1
        if snap.extra_ball_offset is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            bsurf = self._get_surface(bmeta, False)
            ball_eff = self.config.scale * bmeta.render_scale
            bx = ax + snap.extra_ball_offset[0] - (bmeta.logical_width * self.config.scale) * 0.5
            by = ay + snap.extra_ball_offset[1] - (bmeta.logical_height * self.config.scale) * 0.5
            ctx.save()
            ctx.translate(bx, by)
            ctx.scale(ball_eff, ball_eff)
            ctx.set_source_surface(bsurf, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_GOOD)
            ctx.paint()
            ctx.restore()

        # 4. Interactive thrown red yarn ball + soft shadow
        if snap.ball_pos is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            bsurf = self._get_surface(bmeta, False)
            ball_eff = self.config.scale * bmeta.render_scale
            blx = snap.ball_pos[0] - ox
            bly = snap.ball_pos[1] - oy
            bw = bmeta.logical_width * self.config.scale
            bh = bmeta.logical_height * self.config.scale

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
            ctx.scale(ball_eff, ball_eff)
            ctx.set_source_surface(bsurf, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_GOOD)
            ctx.paint()
            ctx.restore()

        # 4b. Tossed golden fish treat snack + soft shadow
        if snap.treat_pos is not None:
            tlx = snap.treat_pos[0] - ox
            tly = snap.treat_pos[1] - oy
            tw = 26.0 * self.config.scale
            th = 18.0 * self.config.scale
            floor_ly = float(self.brain.bounds.taskbar_y_at(snap.treat_pos[0])) - oy
            dist_above = max(0.0, floor_ly - tly)
            height_ratio = min(1.0, dist_above / max(60.0, 220.0 * self.config.scale))
            t_sh_alpha = max(0.0, 0.28 * (1.0 - height_ratio))
            if t_sh_alpha > 0.02:
                self._paint_shadow(ctx, tlx, floor_ly - 1.0 * self.config.scale, tw * 0.9, max(4.0, 6.0 * self.config.scale), t_sh_alpha)
            ctx.save()
            if hasattr(ctx, "curve_to"):
                bx0, by0 = tlx - tw * 0.5, tly - th * 0.5
                ctx.move_to(bx0 + tw * 0.08, by0 + th * 0.50)
                ctx.curve_to(bx0 + tw * 0.25, by0 + th * 0.06, bx0 + tw * 0.65, by0 + th * 0.12, bx0 + tw * 0.76, by0 + th * 0.44)
                ctx.line_to(bx0 + tw * 0.96, by0 + th * 0.18)
                ctx.line_to(bx0 + tw * 0.90, by0 + th * 0.50)
                ctx.line_to(bx0 + tw * 0.96, by0 + th * 0.82)
                ctx.line_to(bx0 + tw * 0.76, by0 + th * 0.56)
                ctx.curve_to(bx0 + tw * 0.65, by0 + th * 0.88, bx0 + tw * 0.25, by0 + th * 0.94, bx0 + tw * 0.08, by0 + th * 0.50)
                ctx.close_path()
                ctx.set_source_rgba(0.95, 0.66, 0.28, 1.0)
                ctx.fill_preserve()
                ctx.set_source_rgba(0.36, 0.21, 0.09, 1.0)
                ctx.set_line_width(max(1.2, 1.4 * self.config.scale))
                ctx.stroke()
            else:
                ctx.set_source_rgba(0.95, 0.66, 0.28, 1.0)
                ctx.arc(tlx, tly, max(5.0, tw * 0.35), 0.0, 2.0 * math.pi)
                ctx.fill()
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
            max_bx = max(4.0, float(self._monitor_size[0]) - bw - 4.0)
            bx = max(4.0, min(max_bx, ax - bw * 0.5))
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
            if (
                not self._dragging
                and not self.brain.is_hidden
                and self.brain.state not in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT)
            ):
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
            self.brain.is_hidden,
            self.brain.state == CatState.PORTAL_ENTER,
            self.config.roam_mode,
            self.config.cursor_mode,
            round(self.config.scale, 2),
            self.config.fps,
            self.config.perch_on_windows,
            self.config.head_tracking,
            self.config.mpris_reactive,
            self.config.calm_mode,
            self.config.portal_animation,
            self.config.auto_hide_fullscreen,
            self.config.pomodoro_minutes,
            self.config.sound_enabled,
            round(self.config.sound_volume, 2),
            self.config.hide_hotkey,
            self._autostart_enabled_cached,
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

        add_item(menu, "Settings & Preferences...", self._open_settings)
        menu.append(Gtk.SeparatorMenuItem())

        add_item(menu, "Toss Red Yarn Ball 🧶", self.brain.toss_ball)
        add_item(menu, "Toss Fish Treat 🐟", self.brain.toss_treat)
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
        add_check(behavior_menu, "Portal Animations", self.config.portal_animation, self._set_portal_animation)
        add_check(behavior_menu, "Auto-Hide in Fullscreen", self.config.auto_hide_fullscreen, self._set_auto_hide_fullscreen)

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
        add_check(menu, "Launch on Login (Autostart)", self._autostart_enabled_cached, self._set_autostart_enabled)
        add_item(menu, "Check for Updates...", self._check_updates)

        menu.append(Gtk.SeparatorMenuItem())
        is_hidden_now = self.brain.is_hidden or self.brain.state == CatState.PORTAL_ENTER
        if self._has_tray or is_hidden_now:
            add_item(
                menu,
                "Show Miku (Portal)" if is_hidden_now else "Hide in Portal",
                self._toggle_portal_hide,
            )
        add_item(menu, "Quit", self._quit_app)

    def _popup_menu(self, event: Gdk.EventButton) -> None:
        if self._active_menu is not None:
            self._active_menu.destroy()
            self._active_menu = None
        self._autostart_enabled_cached = is_autostart_enabled()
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
    # Settings Window Integration, Hotkey Helpers & Menu Actions
    # ------------------------------------------------------------------

    def _sync_settings_window(self) -> None:
        if self._settings_win is None or self._cleaned_up:
            return
        try:
            self._settings_win.sync_state(
                self.config,
                total_pets=self.config.total_pets,
                autostart_enabled=self._autostart_enabled_cached,
                install_info=self._install_info,
                hotkey_status=self._hotkey_status,
                gnome_ext_active=self._gnome_ext_active,
            )
        except Exception:
            pass

    def _on_settings_destroyed(self, win: Gtk.Widget) -> None:
        if self._settings_win is win:
            self._settings_win = None

    def _open_settings_idle(self) -> bool:
        if not self._cleaned_up:
            self._open_settings()
        return False

    def _open_settings(self) -> None:
        if self._cleaned_up:
            return
        self._autostart_enabled_cached = is_autostart_enabled()
        if self._settings_win is None:
            win = MikuSettingsWindow(
                self.config,
                on_config_changed=self._on_settings_config_changed,
                on_toggle_autostart=self._on_settings_toggle_autostart,
                on_test_sound=self._on_settings_test_sound,
                on_rebind_hotkey=self._on_rebind_hotkey,
                on_setup_wayland_hotkey=self._on_setup_wayland_hotkey,
                on_check_updates=lambda: self._start_update_check(manual=True),
                on_install_update=self._start_install_update,
                on_reset_defaults=self._on_settings_reset_defaults,
                on_cleanup_data=self._on_settings_cleanup_data,
                on_quit_app=self._quit_app,
            )
            win.connect("destroy", self._on_settings_destroyed)
            self._settings_win = win
        self._sync_settings_window()
        self._settings_win.set_update_state(
            status_text=self._update_status_text,
            update_info=self._latest_update_info,
            busy=self._update_busy,
            progress_pct=self._update_progress_pct,
        )
        self._settings_win.show()
        if hasattr(self._settings_win, "present"):
            self._settings_win.present()
        if self.session.compositor == "gnome" and self._gnome_ext_active is None:
            self._start_gnome_extension_probe()

    def _on_settings_config_changed(self, cfg: PetConfig, layout_or_fps_changed: bool) -> None:
        if self._cleaned_up:
            return
        self._config_purged = False
        cfg.clamp()
        if cfg is not self.config:
            for f in fields(PetConfig):
                setattr(self.config, f.name, getattr(cfg, f.name))
        else:
            self.config.clamp()
        self.brain.config = self.config

        self.set_title(f"{self.config.pet_name} — Desktop Cat")
        self.sound_engine.set_enabled(self.config.sound_enabled)
        self.sound_engine.set_volume(self.config.sound_volume)

        if not self.config.perch_on_windows:
            self.brain.set_active_window(None)
        if not self.config.mpris_reactive:
            self.brain.set_music_playing(False, "")
        if not self.config.auto_hide_fullscreen and self.brain.hidden_by_fullscreen:
            was_hidden = self.brain.is_hidden
            self.brain.start_portal_show(target_cursor=False)
            self._paused = bool(self.brain.is_hidden)
            if was_hidden and not self.brain.is_hidden:
                self._idle_tick_toggle = False
                self._set_tick_interval(self._active_tick_ms())

        if layout_or_fps_changed:
            self.brain.update_bounds(self._query_screen_bounds())
            if not self.brain.is_hidden:
                self._set_tick_interval(self._active_tick_ms())
            self._last_render_sig = None
            self._last_region_sig = None
            self._snapshot = self.brain._build_snapshot()
            self._update_input_mask()
            self._schedule_redraw()
        elif self.config.debug_hud or not self.brain.is_hidden:
            self._last_render_sig = None
            self._snapshot = self.brain._build_snapshot()
            self._schedule_redraw()

        save_config(self.config)
        self._config_dirty = False
        self._last_config_flush = time.monotonic()
        self._refresh_tray_menu(force=True)

    def _on_settings_toggle_autostart(self, enabled: bool) -> bool:
        self._config_purged = False
        ok = set_autostart(bool(enabled), assets_dir=self.library.assets_dir)
        self._autostart_enabled_cached = is_autostart_enabled()
        self._refresh_tray_menu(force=True)
        return ok

    def _on_settings_reset_defaults(self) -> Tuple[bool, str]:
        if self._cleaned_up:
            return False, "Window is closing."
        self._config_purged = False
        fresh = PetConfig()
        fresh.clamp()
        self._on_settings_config_changed(fresh, True)
        self._on_rebind_hotkey(fresh.hide_hotkey)
        self.brain.reset_pomodoro()
        if not self.brain.is_hidden:
            self.brain._set_speech("defaults restored~", 1.8)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self._schedule_redraw()
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()
        return True, "Restored all settings & hotkey to factory defaults."

    def _on_settings_cleanup_data(self) -> Tuple[bool, str]:
        self._config_purged = True
        self._config_dirty = False
        report = cleanup_user_data()
        self._autostart_enabled_cached = is_autostart_enabled()
        try:
            self.sound_engine.cleanup()
        except Exception:
            pass
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()
        return report.ok, format_cleanup_summary(report)

    def _on_settings_test_sound(self, event: str) -> None:
        if self._cleaned_up:
            return
        test_vol = self.config.sound_volume if self.config.sound_volume > 0.01 else 0.35
        self.sound_engine.set_enabled(True)
        self.sound_engine.set_volume(test_vol)
        try:
            self.sound_engine.play(event)
        finally:
            self.sound_engine.set_enabled(self.config.sound_enabled)
            self.sound_engine.set_volume(self.config.sound_volume)

    def _on_rebind_hotkey(self, spec: str) -> Tuple[bool, str]:
        try:
            mods, key = parse_hotkey_spec(spec)
        except ValueError as exc:
            msg = f"Invalid hotkey: {exc}"
            self._hotkey_status = msg
            return False, msg

        canonical = "+".join((*mods, key)) if mods else key
        self.config.hide_hotkey = canonical
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        msg = (
            f"Saved '{canonical}'. Wayland apps cannot grab global keys directly — "
            "use Setup DE Shortcut or copy the compositor snippet below."
        )
        self._hotkey_status = msg
        return True, msg

    def _on_setup_wayland_hotkey(self, spec: str) -> Tuple[bool, str]:
        try:
            mods, key = parse_hotkey_spec(spec)
            canonical = "+".join((*mods, key)) if mods else key
            self.config.hide_hotkey = canonical
            save_config(self.config)
            self._refresh_tray_menu(force=True)
        except ValueError:
            canonical = spec
        ok, msg = setup_wayland_hotkey(canonical)
        self._hotkey_status = msg
        return ok, msg

    def _start_gnome_extension_probe(self) -> None:
        if self._cleaned_up or self._gnome_probe_in_flight:
            return
        if self.session.compositor != "gnome":
            self._gnome_ext_active = None
            return
        self._gnome_probe_in_flight = True

        def _worker() -> None:
            active = False
            try:
                active = bool(is_gnome_extension_active(timeout=0.30))
            except Exception:
                active = False
            GLib.idle_add(self._on_gnome_ext_probed, active)

        threading.Thread(target=_worker, name="miku-gnome-ext-probe", daemon=True).start()

    def _on_gnome_ext_probed(self, active: bool) -> bool:
        self._gnome_probe_in_flight = False
        if self._cleaned_up:
            return False
        self._gnome_ext_active = bool(active)
        self._sync_settings_window()
        return False

    def _set_roam(self, mode: str) -> None:
        self.config.roam_mode = mode
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_cursor(self, mode: str) -> None:
        self.config.cursor_mode = mode
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_scale(self, scale: float) -> None:
        self.config.scale = scale
        save_config(self.config)
        self._last_render_sig = None
        self._last_region_sig = None
        self._update_input_mask()
        self._schedule_redraw()
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_perch_on_windows(self, enabled: bool) -> None:
        self.config.perch_on_windows = bool(enabled)
        if not self.config.perch_on_windows:
            self.brain.set_active_window(None)
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_head_tracking(self, enabled: bool) -> None:
        self.config.head_tracking = bool(enabled)
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_mpris_reactive(self, enabled: bool) -> None:
        self.config.mpris_reactive = bool(enabled)
        if not self.config.mpris_reactive:
            self.brain.set_music_playing(False, "")
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_calm_mode(self, enabled: bool) -> None:
        self.config.calm_mode = bool(enabled)
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_portal_animation(self, enabled: bool) -> None:
        self.config.portal_animation = bool(enabled)
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_auto_hide_fullscreen(self, enabled: bool) -> None:
        self.config.auto_hide_fullscreen = bool(enabled)
        if not self.config.auto_hide_fullscreen and self.brain.hidden_by_fullscreen:
            was_hidden = self.brain.is_hidden
            self.brain.start_portal_show(target_cursor=False)
            self._paused = bool(self.brain.is_hidden)
            if was_hidden and not self.brain.is_hidden:
                self._idle_tick_toggle = False
                self._set_tick_interval(self._active_tick_ms())
                self._snapshot = self.brain._build_snapshot(consume_sounds=True)
                self._update_input_mask()
                self._last_render_sig = None
                self._schedule_redraw()
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_pomodoro(self, minutes: int) -> None:
        self.config.pomodoro_minutes = int(minutes)
        save_config(self.config)
        self.brain.reset_pomodoro()
        if not self.brain.is_hidden:
            self.brain._set_speech("pomodoro off" if minutes == 0 else f"pomodoro {minutes}m ♪", 1.8)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self._schedule_redraw()
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_sound_enabled(self, enabled: bool) -> None:
        self.config.sound_enabled = bool(enabled)
        self.sound_engine.set_enabled(self.config.sound_enabled)
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_sound_volume(self, volume: float) -> None:
        self.config.sound_volume = float(volume)
        self.sound_engine.set_volume(self.config.sound_volume)
        save_config(self.config)
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _set_autostart_enabled(self, enabled: bool) -> None:
        if enabled:
            self._config_purged = False
        ok = set_autostart(bool(enabled), assets_dir=self.library.assets_dir)
        self._autostart_enabled_cached = is_autostart_enabled()
        if not self.brain.is_hidden:
            if ok:
                self.brain._set_speech("autostart enabled ♪" if enabled else "autostart disabled", 1.8)
            else:
                self.brain._set_speech("autostart failed", 1.8)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self._schedule_redraw()
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    def _toggle_portal_hide(self) -> None:
        is_hidden_now = self.brain.is_hidden or self.brain.state == CatState.PORTAL_ENTER
        if not self._has_tray and not is_hidden_now:
            return
        was_hidden = self.brain.is_hidden
        if is_hidden_now:
            self._sample_cursor_for_portal(0.033)
            self.brain.start_portal_show(target_cursor=True)
        else:
            self.brain.start_portal_hide(reason="manual")

        self._paused = bool(self.brain.is_hidden)
        self._idle_tick_toggle = False
        if was_hidden and not self.brain.is_hidden:
            self._set_tick_interval(self._active_tick_ms())
        elif self.brain.is_hidden:
            self._set_tick_interval(220)

        self._snapshot = self.brain._build_snapshot(consume_sounds=True)
        self._dispatch_sound_events(self._snapshot)
        if not self._snapshot.is_hidden:
            self._sync_active_monitor(now=time.monotonic(), force=True)
        self._update_input_mask()
        self._last_render_sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
        self._schedule_redraw()
        self._refresh_tray_menu(force=True)
        self._sync_settings_window()

    # ------------------------------------------------------------------
    # Thread-Safe Auto-Updater (strict GLib.idle_add marshaling)
    # ------------------------------------------------------------------

    def _set_update_state(
        self,
        status_text: str,
        update_info: Optional[ReleaseUpdateInfo] = None,
        busy: bool = False,
        progress_pct: int = -1,
        *,
        keep_existing_info: bool = False,
    ) -> None:
        self._update_status_text = status_text
        if not keep_existing_info:
            self._latest_update_info = update_info
        self._update_busy = bool(busy)
        self._update_progress_pct = int(progress_pct)
        if self._settings_win is not None and not self._cleaned_up:
            self._settings_win.set_update_state(
                status_text=self._update_status_text,
                update_info=self._latest_update_info,
                busy=self._update_busy,
                progress_pct=self._update_progress_pct,
            )

    def _trigger_startup_update_check(self) -> bool:
        self._auto_check_source_id = None
        if not self._cleaned_up and self.config.auto_check_updates:
            self._start_update_check(manual=False)
        return False

    def _check_updates(self) -> None:
        self._start_update_check(manual=True)

    def _start_update_check(self, *, manual: bool = False) -> None:
        if self._cleaned_up or self._update_check_pending or self._update_install_pending:
            return
        self._update_check_pending = True
        if manual:
            self._set_update_state(
                "Checking GitHub Releases for updates...",
                busy=True,
                progress_pct=-1,
                keep_existing_info=True,
            )
            if not self.brain.is_hidden:
                self.brain._set_speech("checking updates...", 1.8)
                self._snapshot = self.brain._build_snapshot()
                self._last_render_sig = None
                self._schedule_redraw()

        arch = self._install_info.arch
        mode = self._install_info.mode

        def _worker() -> None:
            info: Optional[ReleaseUpdateInfo] = None
            try:
                info = fetch_release_update_info(
                    __version__,
                    arch=arch,
                    mode=mode,
                    timeout=8.0,
                )
            except Exception:
                info = None
            # Marshal strictly back to the GTK main loop; never touch GTK from worker thread.
            GLib.idle_add(self._on_update_info_fetched, info, manual)

        threading.Thread(target=_worker, name="miku-update-check", daemon=True).start()

    def _on_update_info_fetched(self, info: Optional[ReleaseUpdateInfo], manual: bool) -> bool:
        self._update_check_pending = False
        if self._cleaned_up:
            return False

        if info is None:
            msg = "Update check failed (network or GitHub API unavailable)."
            self._set_update_state(msg, update_info=None, busy=False, progress_pct=-1)
            if manual:
                if not self.brain.is_hidden:
                    self.brain._set_speech("update check failed", 2.2)
                    self._snapshot = self.brain._build_snapshot()
                    self._last_render_sig = None
                    self._schedule_redraw()
                elif self._settings_win is None or not self._settings_win.get_visible():
                    self._show_info_dialog("Miku — Update Check", msg)
            return False

        self.config.last_update_check_ts = time.time()
        save_config(self.config)
        self._config_dirty = False
        self._last_config_flush = time.monotonic()

        if info.has_update:
            can_auto_update = (
                self._install_info.writable
                and self._install_info.mode in ("appimage", "tarball")
                and bool(info.asset_url)
                and bool(info.checksums_url)
            )
            if can_auto_update:
                msg = f"Update {info.tag} available ({info.asset_name}) — ready to install!"
            else:
                reason = self._install_info.reason or "Manual update required for this install."
                msg = f"Update {info.tag} available! {reason}"
            self._set_update_state(msg, update_info=info, busy=False, progress_pct=-1)

            if not self.brain.is_hidden:
                self.brain._spawn_notes(2)
                self.brain._set_speech(f"Update {info.tag} available!", 3.2)
                self._snapshot = self.brain._build_snapshot()
                self._last_render_sig = None
                self._schedule_redraw()

            if self.config.auto_install_updates and can_auto_update:
                self._start_install_update()
            elif manual and (self._settings_win is None or not self._settings_win.get_visible()):
                self._show_update_dialog(info)
        else:
            msg = f"Miku is up to date (v{__version__})!"
            self._set_update_state(msg, update_info=info, busy=False, progress_pct=-1)
            if manual:
                if not self.brain.is_hidden:
                    self.brain._set_speech(f"Up to date (v{__version__}) ♪", 2.2)
                    self._snapshot = self.brain._build_snapshot()
                    self._last_render_sig = None
                    self._schedule_redraw()
                elif self._settings_win is None or not self._settings_win.get_visible():
                    self._show_info_dialog("Miku — Update Check", msg)
        return False

    def _start_install_update(self) -> None:
        if self._cleaned_up or self._update_install_pending:
            return
        info = self._latest_update_info
        if info is None or not info.has_update:
            self._set_update_state(
                "No newer update available to install.",
                update_info=info,
                busy=False,
                progress_pct=-1,
            )
            return
        if not self._install_info.writable or self._install_info.mode in ("source", "readonly"):
            reason = self._install_info.reason or f"Install mode {self._install_info.mode!r} cannot auto-update."
            self._set_update_state(reason, update_info=info, busy=False, progress_pct=-1)
            return

        self._update_install_pending = True
        self._update_cancel_event.clear()
        cancel_ev = self._update_cancel_event
        install_info = self._install_info
        self._set_update_state(
            f"Downloading {info.asset_name}...",
            update_info=info,
            busy=True,
            progress_pct=0,
        )

        def _worker() -> None:
            dl_dir = Path(tempfile.mkdtemp(prefix="miku-update-"))
            last_pct = [-1]
            last_report = [0.0]

            def _on_progress(downloaded: int, total: int) -> None:
                if cancel_ev.is_set():
                    return
                now_m = time.monotonic()
                if total > 0:
                    pct = max(0, min(100, int((downloaded * 100) / total)))
                    if pct == last_pct[0] and (now_m - last_report[0]) < 0.15:
                        return
                    last_pct[0] = pct
                    last_report[0] = now_m
                    status = f"Downloading {info.asset_name} ({pct}%)..."
                else:
                    if (now_m - last_report[0]) < 0.20:
                        return
                    last_report[0] = now_m
                    pct = 0
                    mb = downloaded / (1024.0 * 1024.0)
                    status = f"Downloading {info.asset_name} ({mb:.1f} MB)..."
                GLib.idle_add(self._on_update_download_progress, status, pct)

            ok_apply = False
            relaunch_argv: List[str] = []
            final_msg = "Update failed."
            try:
                ok_dl, dl_path, dl_msg = download_and_verify_update(
                    info,
                    dl_dir,
                    progress_cb=_on_progress,
                    cancel_flag=cancel_ev,
                    timeout=60.0,
                )
                if cancel_ev.is_set():
                    final_msg = "Update download cancelled."
                elif not ok_dl or dl_path is None:
                    final_msg = dl_msg or "Download failed."
                else:
                    GLib.idle_add(
                        self._on_update_download_progress,
                        f"SHA-256 verified! Installing {info.tag}...",
                        100,
                    )
                    ok_apply, relaunch_argv, apply_msg = apply_update_and_prepare_relaunch(
                        dl_path,
                        install_info,
                    )
                    final_msg = apply_msg or ("Update applied." if ok_apply else "Failed to apply update.")
            except Exception as exc:
                ok_apply = False
                relaunch_argv = []
                final_msg = f"Update failed: {exc}"
            finally:
                shutil.rmtree(dl_dir, ignore_errors=True)

            GLib.idle_add(self._on_update_install_finished, ok_apply, relaunch_argv, final_msg)

        threading.Thread(target=_worker, name="miku-update-install", daemon=True).start()

    def _on_update_download_progress(self, status_text: str, progress_pct: int) -> bool:
        if self._cleaned_up or not self._update_install_pending:
            return False
        self._set_update_state(
            status_text,
            busy=True,
            progress_pct=progress_pct,
            keep_existing_info=True,
        )
        return False

    def _on_update_install_finished(
        self,
        ok: bool,
        relaunch_argv: List[str],
        msg: str,
    ) -> bool:
        self._update_install_pending = False
        if self._cleaned_up:
            return False

        if not ok or not relaunch_argv:
            self._set_update_state(
                msg or "Update failed.",
                busy=False,
                progress_pct=-1,
                keep_existing_info=True,
            )
            return False

        self._set_update_state(
            "Update verified & applied! Restarting Miku...",
            busy=True,
            progress_pct=100,
            keep_existing_info=True,
        )
        self._teardown_and_relaunch(relaunch_argv)
        return False

    def _dismiss_active_dialog(self) -> None:
        if self._active_dialog is not None:
            try:
                self._active_dialog.destroy()
            except Exception:
                pass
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

    def _show_update_dialog(self, info: ReleaseUpdateInfo) -> None:
        self._dismiss_active_dialog()
        dlg = Gtk.MessageDialog(
            flags=0,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.NONE,
            text=f"Miku {info.tag} is available!",
        )
        dlg.format_secondary_text(f"Current version: v{__version__}\nRelease page: {info.html_url}")
        can_auto = (
            self._install_info.writable
            and self._install_info.mode in ("appimage", "tarball")
            and bool(info.asset_url)
            and bool(info.checksums_url)
        )
        if can_auto:
            dlg.add_button("Update & Restart", Gtk.ResponseType.YES)
        dlg.add_button("Open Releases", Gtk.ResponseType.ACCEPT)
        dlg.add_button("Close", Gtk.ResponseType.CLOSE)

        def _on_response(dialog: Gtk.Dialog, resp_id: int) -> None:
            if self._active_dialog is dialog:
                self._active_dialog = None
            dialog.destroy()
            if resp_id == Gtk.ResponseType.YES:
                self._open_settings()
                self._start_install_update()
            elif resp_id == Gtk.ResponseType.ACCEPT:
                try:
                    Gtk.show_uri_on_window(None, info.html_url, Gdk.CURRENT_TIME)
                except Exception:
                    try:
                        webbrowser.open(info.html_url)
                    except Exception:
                        pass

        dlg.connect("response", _on_response)
        self._active_dialog = dlg
        dlg.show_all()

    def _cleanup_resources(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._update_cancel_event.set()
        if self._auto_check_source_id is not None:
            try:
                GLib.source_remove(self._auto_check_source_id)
            except Exception:
                pass
            self._auto_check_source_id = None
        if self._tick_source_id is not None:
            try:
                GLib.source_remove(self._tick_source_id)
            except Exception:
                pass
            self._tick_source_id = None
        if self._active_menu is not None:
            try:
                self._active_menu.destroy()
            except Exception:
                pass
            self._active_menu = None
        self._dismiss_active_dialog()
        if self._settings_win is not None:
            sw = self._settings_win
            self._settings_win = None
            try:
                sw.destroy()
            except Exception:
                pass
        if self._indicator is not None and _APP_INDICATOR_MOD is not None:
            try:
                self._indicator.set_status(_APP_INDICATOR_MOD.IndicatorStatus.PASSIVE)
            except Exception:
                pass
            self._indicator = None
        if self._tray_menu is not None:
            try:
                self._tray_menu.destroy()
            except Exception:
                pass
            self._tray_menu = None
        for resource in (self.active_window_probe, self.mpris_probe, self.cursor_probe, self.ipc_server):
            closer = getattr(resource, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
        try:
            self.sound_engine.cleanup()
        except Exception:
            pass
        self._flush_config_if_dirty(force=True)

    def _teardown_and_relaunch(self, relaunch_argv: Sequence[str]) -> None:
        self._cleanup_resources()
        try:
            self.destroy()
        except Exception:
            pass
        try:
            subprocess.Popen(
                list(relaunch_argv),
                start_new_session=True,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=clean_relaunch_env(),
            )
        except Exception as exc:
            print(f"Failed to relaunch Miku: {exc}", file=sys.stderr)
        if Gtk.main_level() > 0:
            Gtk.main_quit()

    def _on_destroy(self, *_args) -> None:
        self._cleanup_resources()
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
