"""Native Wayland desktop pet overlay backend via GTK3 + gtk-layer-shell."""

from __future__ import annotations

import math
import signal
import time
from typing import Dict, Optional, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell

from .brain import CatBrain, CatState, RenderSnapshot, ScreenBounds
from .config import PetConfig, save_config
from .platform_linux import WaylandCursorProbe, compute_screen_bounds, detect_linux_session
from .sprites import SpriteLibrary


def _render_signature(snap: RenderSnapshot) -> Tuple[object, ...]:
    particles_sig = tuple(
        (p.kind, int(round(p.x)), int(round(p.y)), int(round(p.alpha * 32)))
        for p in snap.particles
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
        snap.speech_text,
        round(snap.speech_alpha, 2),
        particles_sig,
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


class WaylandCatOverlay(Gtk.Window):
    """Full-monitor transparent OVERLAY layer surface with partial damage & input region."""

    def __init__(self, library: SpriteLibrary, config: PetConfig) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.library = library
        self.config = config
        self.session = detect_linux_session()
        self.cursor_probe = WaylandCursorProbe(self.session.compositor)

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

        self._monitor_origin = (0, 0)
        self._monitor_size = (1920, 1080)
        bounds = self._query_screen_bounds()
        self.brain = CatBrain(bounds=bounds, config=config)
        self._config_dirty = False
        self.brain._on_pet_callback = self._mark_config_dirty
        self._snapshot: RenderSnapshot = self.brain.step(1.0 / max(15, config.fps))

        self._pressed_left = False
        self._dragging = False
        self._press_pos = (0.0, 0.0)
        self._last_click_time = 0.0
        self._last_drag_time = time.monotonic()
        self._last_tick = time.monotonic()
        self._last_bounds_check = 0.0
        self._last_config_flush = time.monotonic()
        self._menu_open = False
        self._active_menu: Optional[Gtk.Menu] = None
        self._last_region_sig: Optional[Tuple[Tuple[int, int, int, int], ...]] = None
        self._last_render_sig: Optional[Tuple[object, ...]] = None
        self._last_dirty_rect: Optional[Tuple[int, int, int, int]] = None
        self._idle_tick_toggle = False
        self._cleaned_up = False

        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
        )
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_button_press)
        self.connect("button-release-event", self._on_button_release)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("destroy", self._on_destroy)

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

    def _query_screen_bounds(self) -> ScreenBounds:
        display = Gdk.Display.get_default()
        mon = display.get_primary_monitor() if display else None
        if mon is None and display and display.get_n_monitors() > 0:
            mon = display.get_monitor(0)
        if mon is None:
            return ScreenBounds()
        g = mon.get_geometry()
        a = mon.get_workarea()
        self._monitor_origin = (g.x, g.y)
        self._monitor_size = (g.width, g.height)
        return compute_screen_bounds(
            (0, 0, g.width, g.height),
            (a.x - g.x, a.y - g.y, a.width, a.height),
            taskbar_offset_px=self.config.taskbar_offset_px,
        )

    def _dirty_rect_for_snapshot(self, snap: RenderSnapshot) -> Tuple[int, int, int, int]:
        meta = self.library.get(snap.group, snap.frame_index)
        dx, dy, dw, dh = meta.draw_origin(
            anchor_x=snap.anchor_x,
            anchor_y=snap.anchor_y,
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
        y1 = max(dy + dh + 20, int(math.ceil(snap.anchor_y + 20 * self.config.scale)))
        for p in snap.particles:
            px = int(round(p.x))
            py = int(round(p.y))
            x0 = min(x0, px - 24)
            y0 = min(y0, py - 24)
            x1 = max(x1, px + 24)
            y1 = max(y1, py + 24)
        mw, mh = self._monitor_size
        x0 = max(0, x0)
        y0 = max(0, y0)
        x1 = min(mw, x1)
        y1 = min(mh, y1)
        return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))

    def _schedule_redraw(self) -> None:
        cur = self._dirty_rect_for_snapshot(self._snapshot)
        damage = _union_rects(self._last_dirty_rect, cur)
        self._last_dirty_rect = cur
        self.queue_draw_area(*damage)

    def _update_input_mask(self) -> None:
        if self._menu_open:
            return
        snap = self._snapshot
        meta = self.library.get(snap.group, snap.frame_index)
        dx, dy, dw, dh = meta.draw_origin(
            anchor_x=snap.anchor_x,
            anchor_y=snap.anchor_y,
            facing_right=snap.facing_right,
            scale=self.config.scale,
            squash_x=snap.squash_x,
            squash_y=snap.squash_y,
            center_anchor=snap.center_anchor,
        )
        sx = dw / max(1, meta.width)
        sy = dh / max(1, meta.height)

        sig_list = []
        for rx, ry, rw, rh in meta.get_input_rects(snap.facing_right):
            x = int(math.floor(dx + rx * sx))
            y = int(math.floor(dy + ry * sy))
            w = max(1, int(math.ceil(rw * sx)))
            h = max(1, int(math.ceil(rh * sy)))
            sig_list.append((x, y, w, h))

        sig = tuple(sig_list)
        if sig == self._last_region_sig:
            return
        self._last_region_sig = sig

        region = cairo.Region()
        for x, y, w, h in sig_list:
            region.union(cairo.RectangleInt(x, y, w, h))
        self.input_shape_combine_region(region)

    def _on_tick(self) -> bool:
        if self._cleaned_up:
            return False
        now = time.monotonic()
        dt = now - self._last_tick
        self._last_tick = now

        if now - self._last_bounds_check > 1.5:
            self._last_bounds_check = now
            self.brain.update_bounds(self._query_screen_bounds())

        self._flush_config_if_dirty(force=False)

        if not self._dragging:
            cur = self.cursor_probe.query()
            if cur is not None:
                ox, oy = self._monitor_origin
                self.brain.set_cursor_pos(float(cur[0] - ox), float(cur[1] - oy), dt)

        self._snapshot = self.brain.step(dt)
        self._update_input_mask()

        low_motion = (
            self.brain.state in (CatState.SLEEP, CatState.SIT_IDLE, CatState.LIE_RELAXED, CatState.BACK_VIEW)
            and self._snapshot.speech_text is None
            and not self._snapshot.particles
        )
        if low_motion:
            self._idle_tick_toggle = not self._idle_tick_toggle
            if self._idle_tick_toggle:
                return True

        sig = _render_signature(self._snapshot)
        if sig != self._last_render_sig:
            self._last_render_sig = sig
            self._schedule_redraw()
        return True

    def _on_draw(self, _widget: Gtk.Widget, ctx: cairo.Context) -> bool:
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()
        ctx.set_operator(cairo.OPERATOR_OVER)

        snap = self._snapshot
        meta = self.library.get(snap.group, snap.frame_index)
        surf = self._surfaces[(snap.group, snap.frame_index, snap.facing_right)]

        dx, dy, dw, dh = meta.draw_origin(
            anchor_x=snap.anchor_x,
            anchor_y=snap.anchor_y,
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
            ctx.save()
            ctx.translate(snap.anchor_x, snap.anchor_y - 1.0 * self.config.scale)
            ctx.scale(sh_w * 0.5, sh_h * 0.5)
            pat = cairo.RadialGradient(0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
            pat.add_color_stop_rgba(0.0, 0.03, 0.04, 0.07, snap.shadow_alpha)
            pat.add_color_stop_rgba(0.65, 0.03, 0.04, 0.07, snap.shadow_alpha * 0.45)
            pat.add_color_stop_rgba(1.0, 0.03, 0.04, 0.07, 0.0)
            ctx.set_source(pat)
            ctx.arc(0.0, 0.0, 1.0, 0.0, 2.0 * math.pi)
            ctx.fill()
            ctx.restore()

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
            bx = snap.anchor_x + snap.extra_ball_offset[0] - (bmeta.width * self.config.scale) * 0.5
            by = snap.anchor_y + snap.extra_ball_offset[1] - (bmeta.height * self.config.scale) * 0.5
            ctx.save()
            ctx.translate(bx, by)
            ctx.scale(self.config.scale, self.config.scale)
            ctx.set_source_surface(bsurf, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_GOOD)
            ctx.paint()
            ctx.restore()

        # 4. Floating particles
        if snap.particles:
            ctx.save()
            ctx.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            for p in snap.particles:
                a = p.alpha
                if a <= 0.01:
                    continue
                if p.kind == "heart":
                    ctx.set_font_size(14.0 * p.size)
                    ctx.set_source_rgba(1.0, 0.43, 0.57, a)
                    ctx.move_to(p.x, p.y)
                    ctx.show_text("♥")
                elif p.kind == "note":
                    ctx.set_font_size(14.0 * p.size)
                    ctx.set_source_rgba(0.06, 0.11, 0.14, a)
                    ctx.move_to(p.x + 1.0, p.y + 1.0)
                    ctx.show_text("♪")
                    ctx.set_source_rgba(0.22, 0.77, 0.73, a)
                    ctx.move_to(p.x, p.y)
                    ctx.show_text("♪")
                elif p.kind in ("z", "Z"):
                    ctx.set_font_size((15.0 if p.kind == "Z" else 11.0) * p.size)
                    ctx.set_source_rgba(0.2, 0.25, 0.4, a)
                    ctx.move_to(p.x + 1.0, p.y + 1.0)
                    ctx.show_text(p.kind)
                    ctx.set_source_rgba(0.88, 0.93, 1.0, a)
                    ctx.move_to(p.x, p.y)
                    ctx.show_text(p.kind)
                else:
                    ctx.set_font_size(13.0 * p.size)
                    ctx.set_source_rgba(1.0, 0.88, 0.43, a)
                    ctx.move_to(p.x, p.y)
                    ctx.show_text("✦")
            ctx.restore()

        # 5. Fleeting speech whisper pill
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
            bx = snap.anchor_x - bw * 0.5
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
        if self._pressed_left:
            if not self._dragging:
                if math.hypot(event.x - self._press_pos[0], event.y - self._press_pos[1]) >= 6.0:
                    self._dragging = True
                    self.brain.start_drag(event.x, event.y)
            if self._dragging:
                dt = max(0.001, now - self._last_drag_time)
                self._last_drag_time = now
                self.brain.move_drag(event.x, event.y, dt)
                self._snapshot = self.brain._build_snapshot()
                self._update_input_mask()
                self._last_render_sig = _render_signature(self._snapshot)
                self._schedule_redraw()
                return True
        self.brain.set_cursor_pos(event.x, event.y, 1.0 / max(15, self.config.fps))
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

    def _popup_menu(self, event: Gdk.EventButton) -> None:
        if self._active_menu is not None:
            self._active_menu.destroy()
            self._active_menu = None
        self._menu_open = True
        menu = Gtk.Menu()
        self._active_menu = menu

        def add_item(label: str, cb) -> None:
            it = Gtk.MenuItem(label=label)
            it.connect("activate", lambda *_: cb())
            menu.append(it)

        status_item = Gtk.MenuItem(
            label=f"🐾 {self.config.pet_name} — {self.brain.mood_label} (Pets: {self.config.total_pets})"
        )
        status_item.set_sensitive(False)
        menu.append(status_item)
        menu.append(Gtk.SeparatorMenuItem())

        add_item(f"Call '{self.config.pet_name}!' ♪", self.brain.command_call_miku)
        add_item(f"{self.config.pet_name} 39 ♪ Mode", self.brain.command_miku_jam)
        add_item("Play with Red Ball", self.brain.command_play)
        add_item("Stretch", self.brain.command_stretch)
        add_item("Sleep on Taskbar", self.brain.command_sleep_on_taskbar)
        add_item("Chase Mouse Cursor", self.brain.command_chase_cursor)
        add_item("Walk / Explore", self.brain.command_wake_and_walk)
        menu.append(Gtk.SeparatorMenuItem())

        for label, key in [("Roam: Full Screen + Taskbar", "fullscreen"), ("Roam: Taskbar Only", "taskbar")]:
            mark = "● " if self.config.roam_mode == key else "   "
            add_item(f"{mark}{label}", lambda k=key: self._set_roam(k))

        menu.append(Gtk.SeparatorMenuItem())
        for label, key in [
            ("Cursor: Playful (Smart Offset)", "playful"),
            ("Cursor: Always Chase", "chase"),
            ("Cursor: Ignore", "ignore"),
        ]:
            mark = "● " if self.config.cursor_mode == key else "   "
            add_item(f"{mark}{label}", lambda k=key: self._set_cursor(k))

        menu.append(Gtk.SeparatorMenuItem())
        for label, val in [("Size: 0.75x", 0.75), ("Size: 1.0x", 1.0), ("Size: 1.3x", 1.3), ("Size: 1.6x", 1.6)]:
            mark = "● " if abs(self.config.scale - val) < 0.05 else "   "
            add_item(f"{mark}{label}", lambda v=val: self._set_scale(v))

        calm_mark = "☑ " if self.config.calm_mode else "☐ "
        add_item(f"{calm_mark}Calm Mode (More Naps)", self._toggle_calm)

        menu.append(Gtk.SeparatorMenuItem())
        add_item("Quit", self._quit_app)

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

    def _set_roam(self, mode: str) -> None:
        self.config.roam_mode = mode
        save_config(self.config)

    def _set_cursor(self, mode: str) -> None:
        self.config.cursor_mode = mode
        save_config(self.config)

    def _set_scale(self, scale: float) -> None:
        self.config.scale = scale
        save_config(self.config)
        self._last_render_sig = None
        self._update_input_mask()
        self._schedule_redraw()

    def _toggle_calm(self) -> None:
        self.config.calm_mode = not self.config.calm_mode
        save_config(self.config)

    def _on_destroy(self, *_args) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._tick_source_id is not None:
            GLib.source_remove(self._tick_source_id)
            self._tick_source_id = None
        self._flush_config_if_dirty(force=True)
        Gtk.main_quit()

    def _quit_app(self) -> None:
        self._flush_config_if_dirty(force=True)
        self.destroy()


def run_wayland_app(library: SpriteLibrary, config: PetConfig) -> int:
    signal.signal(signal.SIGINT, lambda *_: Gtk.main_quit())
    _win = WaylandCatOverlay(library, config)
    Gtk.main()
    return 0
