"""PySide6 / PyQt6 desktop pet overlay backend (X11, XWayland, and cross-platform)."""

from __future__ import annotations

import math
import signal
import sys
import time
from typing import Dict, Optional, Sequence, Tuple

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    QT_BINDING = "PySide6"
    _qt_signal = QtCore.Signal
    _qt_slot = QtCore.Slot
except ImportError:
    from PyQt6 import QtCore, QtGui, QtWidgets
    QT_BINDING = "PyQt6"
    _qt_signal = QtCore.pyqtSignal
    _qt_slot = QtCore.pyqtSlot

from . import __version__
from .brain import (
    ActiveWindowInfo,
    CatBrain,
    CatState,
    MonitorRect,
    RenderSnapshot,
    ScreenBounds,
)
from .config import POMODORO_INTERVALS, PetConfig, save_config
from .platform_linux import (
    ActiveWindowProbe,
    IpcServer,
    MprisMusicProbe,
    WindowRect,
    X11OverlayHelper,
    build_virtual_screen_bounds,
    check_latest_release_async,
    detect_linux_session,
    is_autostart_enabled,
    set_autostart,
)
from .sound import SoundEngine
from .sprites import SpriteFrameMeta, SpriteLibrary

Qt = QtCore.Qt

_POMODORO_LABELS: Dict[int, str] = {
    0: "Off",
    25: "25 min",
    45: "45 min",
}
_VOLUME_PRESETS: Tuple[Tuple[str, float], ...] = (
    ("Quiet 20%", 0.20),
    ("Soft 35%", 0.35),
    ("Medium 60%", 0.60),
)


def _rect_list_for_widget(
    meta: SpriteFrameMeta,
    draw_x: int,
    draw_y: int,
    draw_w: int,
    draw_h: int,
    facing_right: bool,
    win_w: int,
    win_h: int,
) -> list[tuple[int, int, int, int]]:
    sx = draw_w / max(1, meta.width)
    sy = draw_h / max(1, meta.height)
    out: list[tuple[int, int, int, int]] = []
    for rx, ry, rw, rh in meta.get_input_rects(facing_right):
        wx = max(0, int(math.floor(draw_x + rx * sx)))
        wy = max(0, int(math.floor(draw_y + ry * sy)))
        wx2 = min(win_w, int(math.ceil(draw_x + (rx + rw) * sx)))
        wy2 = min(win_h, int(math.ceil(draw_y + (ry + rh) * sy)))
        if wx2 > wx and wy2 > wy:
            out.append((wx, wy, wx2 - wx, wy2 - wy))
    return out


def _render_signature(snap: RenderSnapshot, debug_hud: bool = False) -> Tuple[object, ...]:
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
        snap.state_name if debug_hud else "",
    )


def _clear_menu(menu: QtWidgets.QMenu) -> None:
    """Detach and schedule deletion for submenus before clearing actions (zero-leak)."""
    for act in list(menu.actions()):
        sub = act.menu()
        if sub is not None:
            menu.removeAction(act)
            sub.deleteLater()
    menu.clear()


class YarnBallOverlay(QtWidgets.QWidget):
    """Lightweight child-free click-through floating overlay for the throwable red yarn ball."""

    def __init__(
        self,
        ball_pixmap: Optional[QtGui.QPixmap],
        shadow_pixmap: QtGui.QPixmap,
        ball_base_size: Tuple[int, int],
        scale: float = 1.0,
    ) -> None:
        super().__init__(None)
        self._x11 = X11OverlayHelper()
        self._ball_pm = ball_pixmap
        self._shadow_pm = shadow_pixmap
        self._ball_base_size = ball_base_size
        self._scale = scale
        self._last_pos: Optional[Tuple[int, int]] = None
        self._cleaned_up = False

        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        transparent_flag = getattr(Qt.WindowType, "WindowTransparentForInput", None)
        if transparent_flag is not None:
            flags |= transparent_flag
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._resize_to_scale(scale)

    def _resize_to_scale(self, scale: float) -> None:
        self._scale = scale
        bw0, bh0 = self._ball_base_size
        bw = max(8, int(round(bw0 * scale)))
        bh = max(8, int(round(bh0 * scale)))
        pad = max(10, int(round(12 * scale)))
        w = max(32, bw + pad * 2)
        h = max(34, bh + pad * 2 + max(4, int(round(4 * scale))))
        self.setFixedSize(w, h)

    def set_scale(self, scale: float) -> None:
        """Resize the yarn ball overlay when cat scale changes."""
        if abs(scale - self._scale) < 1e-4:
            return
        self._resize_to_scale(scale)
        self._last_pos = None
        if self.isVisible():
            self.update()

    def sync_position(self, ball_pos: Optional[Tuple[float, float]]) -> None:
        """Move and show the overlay at `ball_pos`, or hide it when inactive."""
        if ball_pos is None or self._cleaned_up:
            if self.isVisible():
                self.hide()
                self._last_pos = None
            return
        cx = self.width() * 0.5
        cy = self.height() * 0.5 - 2.0 * self._scale
        wx = int(round(ball_pos[0] - cx))
        wy = int(round(ball_pos[1] - cy))
        if self._last_pos != (wx, wy):
            self._last_pos = (wx, wy)
            self.move(wx, wy)
        if not self.isVisible():
            self.show()
            self.update()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if self._x11.available:
            wid = int(self.winId())
            self._x11.apply_overlay_hints(wid)
            self._x11._last_rects_sig = None
            self._x11.set_input_rects(wid, [])

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)

        bw0, bh0 = self._ball_base_size
        bw = max(8, int(round(bw0 * self._scale)))
        bh = max(8, int(round(bh0 * self._scale)))
        cx = self.width() * 0.5
        cy = self.height() * 0.5 - 2.0 * self._scale

        sh_w = max(12, int(round(bw * 0.92)))
        sh_h = max(5, int(round(6.0 * self._scale)))
        sh_x = int(round(cx - sh_w * 0.5))
        sh_y = int(round(cy + bh * 0.5 - sh_h * 0.45))
        painter.save()
        painter.setOpacity(0.24)
        painter.drawPixmap(QtCore.QRect(sh_x, sh_y, sh_w, sh_h), self._shadow_pm)
        painter.restore()

        bx = int(round(cx - bw * 0.5))
        by = int(round(cy - bh * 0.5))
        if self._ball_pm is not None and not self._ball_pm.isNull():
            painter.drawPixmap(QtCore.QRect(bx, by, bw, bh), self._ball_pm)
        else:
            painter.setBrush(QtGui.QColor(220, 48, 64))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QtCore.QRect(bx, by, bw, bh))
        painter.end()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._x11.close()
        super().closeEvent(event)

    def cleanup(self) -> None:
        """Hide, close X11 handle, and schedule widget deletion."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self.hide()
        self._x11.close()
        self.close()
        self.deleteLater()


class CatOverlayWidget(QtWidgets.QWidget):
    """Frameless, translucent, click-through-outside-cat, always-on-top pet widget."""

    _update_result_signal = _qt_signal(object)

    def __init__(self, library: SpriteLibrary, config: PetConfig) -> None:
        super().__init__(None)
        self.library = library
        self.config = config
        self.session = detect_linux_session()
        self.x11 = X11OverlayHelper()
        self.active_window_probe = ActiveWindowProbe(self.session, self_win_id=0)
        self.mpris_probe = MprisMusicProbe()
        self.ipc_server = IpcServer()
        self.sound_engine = SoundEngine(enabled=config.sound_enabled, volume=config.sound_volume)

        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)

        # Pre-cache sprite pixmaps, soft shadow pixmap, and reusable fonts
        self._pixmaps: Dict[Tuple[str, int, bool], QtGui.QPixmap] = {}
        self._load_pixmaps()
        self._shadow_pm = self._build_shadow_pixmap()
        self._rebuild_fonts()

        ball_pm = self._pixmaps.get(("prop_ball", 0, False))
        if "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            ball_base_size = (bmeta.width, bmeta.height)
        else:
            ball_base_size = (27, 25)
        self._ball_overlay = YarnBallOverlay(
            ball_pixmap=ball_pm,
            shadow_pixmap=self._shadow_pm,
            ball_base_size=ball_base_size,
            scale=config.scale,
        )

        bounds = self._query_screen_bounds()
        self.brain = CatBrain(bounds=bounds, config=config)
        self._config_dirty = False
        self.brain._on_pet_callback = self._mark_config_dirty
        self._snapshot: RenderSnapshot = self.brain.step(1.0 / max(15, config.fps))
        self._dispatch_sound_events(self._snapshot.sound_events)

        # Interaction & throttling state
        self._pressed_left = False
        self._dragging = False
        self._press_global = QtCore.QPointF()
        self._last_drag_time = time.monotonic()
        self._menu_open = False
        self._paused = False
        self._cleaned_up = False
        self._last_tick = time.monotonic()
        self._last_bounds_check = 0.0
        self._last_x11_raise = 0.0
        self._last_config_flush = time.monotonic()
        self._last_hour_check = time.monotonic()
        self._last_ipc_poll = 0.0
        self._last_wrect: Optional[WindowRect] = None
        self._last_win_info: Optional[ActiveWindowInfo] = None
        self._last_win_xy: Optional[Tuple[int, int]] = None
        self._last_render_sig: Optional[Tuple[object, ...]] = None
        self._idle_tick_toggle = False
        self._update_check_in_flight = False

        self._update_result_signal.connect(
            self._on_update_check_result,
            Qt.ConnectionType.QueuedConnection,
        )

        self._resize_widget_to_scale()
        self._sync_window_position()

        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(max(16, int(round(1000.0 / config.fps))))

        self._tray: Optional[QtWidgets.QSystemTrayIcon] = None
        self._tray_menu: Optional[QtWidgets.QMenu] = None
        self._setup_tray()

    def _load_pixmaps(self) -> None:
        for group_name, frames in self.library.groups.items():
            for meta in frames:
                img = QtGui.QImage(str(meta.path))
                self._pixmaps[(group_name, meta.index, False)] = QtGui.QPixmap.fromImage(img)
                self._pixmaps[(group_name, meta.index, True)] = QtGui.QPixmap.fromImage(img.mirrored(True, False))

    @staticmethod
    def _build_shadow_pixmap() -> QtGui.QPixmap:
        w, h = 128, 32
        img = QtGui.QImage(w, h, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(img)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        grad = QtGui.QRadialGradient(QtCore.QPointF(w * 0.5, h * 0.5), w * 0.5)
        grad.setColorAt(0.0, QtGui.QColor(8, 10, 18, 255))
        grad.setColorAt(0.65, QtGui.QColor(8, 10, 18, 115))
        grad.setColorAt(1.0, QtGui.QColor(8, 10, 18, 0))
        p.translate(w * 0.5, h * 0.5)
        p.scale(1.0, h / w)
        p.setBrush(QtGui.QBrush(grad))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QtCore.QPointF(0.0, 0.0), w * 0.5, w * 0.5)
        p.end()
        return QtGui.QPixmap.fromImage(img)

    def _rebuild_fonts(self) -> None:
        s = self.config.scale
        self._font_particle = QtGui.QFont("Sans Serif", max(8, int(round(13 * s))))
        self._font_particle.setBold(True)
        self._font_z_sm = QtGui.QFont("Sans Serif", max(7, int(round(10 * s))))
        self._font_z_sm.setBold(True)
        self._font_z_lg = QtGui.QFont("Sans Serif", max(8, int(round(14 * s))))
        self._font_z_lg.setBold(True)
        self._font_speech = QtGui.QFont("Sans Serif", max(8, int(round(9.5 * s))))
        self._font_speech.setBold(True)
        self._speech_fm = QtGui.QFontMetrics(self._font_speech)
        self._font_debug = QtGui.QFont("Monospace", 9)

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

    def _dispatch_sound_events(self, events: Sequence[str]) -> None:
        for ev in events:
            self.sound_engine.play(ev)

    def _resize_widget_to_scale(self) -> None:
        s = self.config.scale
        w = max(240, int(round(320 * s)))
        h = max(200, int(round(260 * s)))
        self.setFixedSize(w, h)
        self._rebuild_fonts()
        self._last_render_sig = None

    def _anchor_local(self) -> Tuple[int, int]:
        return self.width() // 2, self.height() - max(28, int(round(38 * self.config.scale)))

    def _query_screen_bounds(self) -> ScreenBounds:
        app = QtWidgets.QApplication.instance()
        if app is None:
            return ScreenBounds()

        screens = app.screens()
        primary = app.primaryScreen()
        if not screens:
            if primary is None:
                return ScreenBounds()
            screens = [primary]

        primary_index = 0
        monitors_input: list[Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]] = []
        for scr in screens:
            g = scr.geometry()
            a = scr.availableGeometry()
            if g.width() <= 0 or g.height() <= 0:
                continue
            if primary is not None and scr == primary:
                primary_index = len(monitors_input)
            monitors_input.append((
                (g.x(), g.y(), g.width(), g.height()),
                (a.x(), a.y(), a.width(), a.height()),
            ))

        if not monitors_input:
            return ScreenBounds()

        (v_left, v_top, v_right, v_bottom), primary_taskbar_y, per_mon = build_virtual_screen_bounds(
            monitors_input,
            taskbar_offset_px=self.config.taskbar_offset_px,
            primary_index=primary_index,
        )
        monitor_rects = tuple(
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
        top_panel_y = (
            monitor_rects[primary_index].top_panel_y
            if 0 <= primary_index < len(monitor_rects)
            else None
        )
        return ScreenBounds(
            left=v_left,
            top=v_top,
            right=v_right,
            bottom=v_bottom,
            taskbar_y=primary_taskbar_y,
            top_panel_y=top_panel_y,
            monitors=monitor_rects,
        )

    def _sync_window_position(self) -> None:
        ax_local, ay_local = self._anchor_local()
        wx = int(round(self._snapshot.anchor_x - ax_local))
        wy = int(round(self._snapshot.anchor_y - ay_local))
        if self._last_win_xy != (wx, wy):
            self._last_win_xy = (wx, wy)
            self.move(wx, wy)

    def _sync_ball_overlay(self) -> None:
        if self._paused or self._cleaned_up:
            self._ball_overlay.sync_position(None)
            return
        self._ball_overlay.sync_position(self._snapshot.ball_pos)

    def _update_click_mask(self) -> None:
        if not self.x11.available or self._menu_open:
            return
        meta = self.library.get(self._snapshot.group, self._snapshot.frame_index)
        ax_local, ay_local = self._anchor_local()
        dx, dy, dw, dh = meta.draw_origin(
            anchor_x=ax_local,
            anchor_y=ay_local,
            facing_right=self._snapshot.facing_right,
            scale=self.config.scale,
            squash_x=self._snapshot.squash_x,
            squash_y=self._snapshot.squash_y,
            center_anchor=self._snapshot.center_anchor,
        )
        rects = _rect_list_for_widget(
            meta, dx, dy, dw, dh,
            self._snapshot.facing_right,
            self.width(), self.height(),
        )
        self.x11.set_input_rects(int(self.winId()), rects)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        wid = int(self.winId())
        self.active_window_probe.set_self_window_id(wid)
        if self.x11.available:
            self.x11.apply_overlay_hints(wid)
            self._update_click_mask()

    def cleanup(self) -> None:
        """Stop timers, flush config, and release all probes, IPC, audio, and overlays."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._timer.stop()
        self._flush_config_if_dirty(force=True)
        if self._ball_overlay is not None:
            self._ball_overlay.cleanup()
        if self._tray is not None:
            self._tray.hide()
        self.sound_engine.cleanup()
        self.ipc_server.close()
        self.mpris_probe.close()
        self.active_window_probe.close()
        self.x11.close()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.cleanup()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Tick & Painting
    # ------------------------------------------------------------------

    def _update_desktop_probes(self, now: float) -> None:
        if self.config.perch_on_windows and self.active_window_probe.available:
            wrect = self.active_window_probe.query()
            if wrect is not None and wrect.window_id:
                ball_wid = int(self._ball_overlay.winId()) if self._ball_overlay.isVisible() else 0
                if wrect.window_id == ball_wid:
                    wrect = None
            if wrect is None:
                self._last_wrect = None
                self._last_win_info = None
            elif wrect != self._last_wrect:
                self._last_wrect = wrect
                self._last_win_info = ActiveWindowInfo(
                    x=wrect.x,
                    y=wrect.y,
                    width=wrect.width,
                    height=wrect.height,
                    window_id=wrect.window_id,
                    title=wrect.title,
                )
            self.brain.set_active_window(self._last_win_info)
        else:
            self._last_wrect = None
            self._last_win_info = None
            self.brain.set_active_window(None)

        if self.config.mpris_reactive and self.mpris_probe.available:
            playing, track_title = self.mpris_probe.query()
            self.brain.set_music_playing(playing, track_title)
        else:
            self.brain.set_music_playing(False, "")

        if now - self._last_hour_check >= 60.0:
            self._last_hour_check = now
            self.brain.set_local_hour()

        if self.ipc_server.available and (now - self._last_ipc_poll >= 0.08):
            self._last_ipc_poll = now
            for cmd in self.ipc_server.poll_commands():
                self.brain.handle_ipc_command(cmd)

    def _on_tick(self) -> None:
        if self._paused or self._cleaned_up:
            return
        now = time.monotonic()
        dt = now - self._last_tick
        self._last_tick = now

        if now - self._last_bounds_check > 1.5:
            self._last_bounds_check = now
            self.brain.update_bounds(self._query_screen_bounds())

        self._flush_config_if_dirty(force=False)
        if not self._dragging:
            cpos = QtGui.QCursor.pos()
            self.brain.set_cursor_pos(float(cpos.x()), float(cpos.y()), dt)
        self._update_desktop_probes(now)

        if now - self._last_x11_raise > 3.0 and not self._menu_open:
            self._last_x11_raise = now
            if self.x11.available:
                self.x11.apply_overlay_hints(int(self.winId()))
            self.raise_()
            if self._ball_overlay.isVisible():
                self._ball_overlay.raise_()

        self._snapshot = self.brain.step(dt)
        self._dispatch_sound_events(self._snapshot.sound_events)
        self._sync_window_position()
        self._sync_ball_overlay()
        self._update_click_mask()

        # Adaptive idle/sleep cadence: halve repaint wakeups when gently breathing
        low_motion = (
            self.brain.state in (
                CatState.SLEEP,
                CatState.SIT_IDLE,
                CatState.LIE_RELAXED,
                CatState.BACK_VIEW,
                CatState.PERCH_WINDOW,
            )
            and self._snapshot.speech_text is None
            and not self._snapshot.particles
        )
        if low_motion:
            self._idle_tick_toggle = not self._idle_tick_toggle
            if self._idle_tick_toggle:
                return

        sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
        if sig != self._last_render_sig:
            self._last_render_sig = sig
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        if self._paused:
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)

        snap = self._snapshot
        meta = self.library.get(snap.group, snap.frame_index)
        pm = self._pixmaps[(snap.group, snap.frame_index, snap.facing_right)]
        ax_local, ay_local = self._anchor_local()

        dx, dy, dw, dh = meta.draw_origin(
            anchor_x=ax_local,
            anchor_y=ay_local,
            facing_right=snap.facing_right,
            scale=self.config.scale,
            squash_x=snap.squash_x,
            squash_y=snap.squash_y,
            center_anchor=snap.center_anchor,
        )

        # 1. Pre-cached soft translucent floor shadow
        if snap.shadow_alpha > 0.01:
            sh_w = max(24, int(round(74.0 * self.config.scale * snap.shadow_scale)))
            sh_h = max(8, int(round(14.0 * self.config.scale * snap.shadow_scale)))
            sh_x = int(round(ax_local - sh_w * 0.5))
            sh_y = int(round(ay_local - sh_h * 0.5 - 1.0 * self.config.scale))
            painter.save()
            painter.setOpacity(snap.shadow_alpha)
            painter.drawPixmap(QtCore.QRect(sh_x, sh_y, sh_w, sh_h), self._shadow_pm)
            painter.restore()

        # 2. Cat sprite frame
        painter.drawPixmap(QtCore.QRect(dx, dy, dw, dh), pm)

        # 3. Continuous red yarn ball prop on play frame 1
        if snap.extra_ball_offset is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            bpm = self._pixmaps[("prop_ball", 0, False)]
            bx = int(round(ax_local + snap.extra_ball_offset[0] - (bmeta.width * self.config.scale) * 0.5))
            by = int(round(ay_local + snap.extra_ball_offset[1] - (bmeta.height * self.config.scale) * 0.5))
            bw = max(8, int(round(bmeta.width * self.config.scale)))
            bh = max(8, int(round(bmeta.height * self.config.scale)))
            painter.drawPixmap(QtCore.QRect(bx, by, bw, bh), bpm)

        # 4. Floating particles
        for p in snap.particles:
            px = ax_local + (p.x - snap.anchor_x)
            py = ay_local + (p.y - snap.anchor_y)
            a = int(round(255 * p.alpha))
            if a <= 2:
                continue
            if p.kind == "heart":
                painter.setFont(self._font_particle)
                painter.setPen(QtGui.QColor(255, 110, 145, a))
                painter.drawText(QtCore.QPointF(px, py), "♥")
            elif p.kind == "note":
                painter.setFont(self._font_particle)
                painter.setPen(QtGui.QColor(16, 28, 36, a))
                painter.drawText(QtCore.QPointF(px + 1, py + 1), "♪")
                painter.setPen(QtGui.QColor(57, 197, 187, a))
                painter.drawText(QtCore.QPointF(px, py), "♪")
            elif p.kind in ("z", "Z"):
                painter.setFont(self._font_z_lg if p.kind == "Z" else self._font_z_sm)
                painter.setPen(QtGui.QColor(225, 236, 255, a))
                painter.drawText(QtCore.QPointF(px + 1, py + 1), p.kind)
                painter.setPen(QtGui.QColor(50, 65, 100, a))
                painter.drawText(QtCore.QPointF(px, py), p.kind)
            else:
                painter.setFont(self._font_particle)
                painter.setPen(QtGui.QColor(255, 225, 110, a))
                painter.drawText(QtCore.QPointF(px, py), "✦")

        # 5. Fleeting speech whisper pill
        if snap.speech_text and snap.speech_alpha > 0.02:
            sa = int(round(230 * snap.speech_alpha))
            painter.setFont(self._font_speech)
            tw = self._speech_fm.horizontalAdvance(snap.speech_text)
            th = self._speech_fm.height()
            pad_x = max(8, int(round(9 * self.config.scale)))
            pad_y = max(4, int(round(4 * self.config.scale)))
            bw = tw + pad_x * 2
            bh = th + pad_y * 2
            bx = int(round(ax_local - bw * 0.5))
            by = max(4, int(round(dy - bh - 6 * self.config.scale)))
            painter.setBrush(QtGui.QColor(18, 24, 38, sa))
            painter.setPen(QtGui.QPen(QtGui.QColor(57, 197, 187, sa), 1.3))
            painter.drawRoundedRect(bx, by, bw, bh, bh * 0.48, bh * 0.48)
            painter.setPen(QtGui.QColor(240, 248, 255, int(round(255 * snap.speech_alpha))))
            painter.drawText(QtCore.QRect(bx, by, bw, bh), Qt.AlignmentFlag.AlignCenter, snap.speech_text)

        # 6. Optional debug HUD
        if self.config.debug_hud:
            painter.setFont(self._font_debug)
            painter.setPen(QtGui.QColor(255, 255, 255, 210))
            painter.fillRect(4, 4, 175, 20, QtGui.QColor(15, 20, 32, 165))
            painter.drawText(10, 18, f"{snap.state_name} ({int(snap.anchor_x)},{int(snap.anchor_y)})")

        painter.end()

    # ------------------------------------------------------------------
    # Mouse interaction
    # ------------------------------------------------------------------

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed_left = True
            self._dragging = False
            self._press_global = event.globalPosition()
            self._last_drag_time = time.monotonic()
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._pressed_left:
            gpos = event.globalPosition()
            if not self._dragging:
                if math.hypot(gpos.x() - self._press_global.x(), gpos.y() - self._press_global.y()) >= 6.0:
                    self._dragging = True
                    self.brain.start_drag(gpos.x(), gpos.y())
            if self._dragging:
                now = time.monotonic()
                dt = max(0.001, now - self._last_drag_time)
                self._last_drag_time = now
                self.brain.move_drag(gpos.x(), gpos.y(), dt)
                self._snapshot = self.brain._build_snapshot()
                self._sync_window_position()
                self._update_click_mask()
                self._last_render_sig = _render_signature(self._snapshot, debug_hud=self.config.debug_hud)
                self.update()
            event.accept()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._pressed_left:
            self._pressed_left = False
            if self._dragging:
                self._dragging = False
                self.brain.end_drag()
            else:
                self.brain.on_click()
            event.accept()

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed_left = False
            self._dragging = False
            self.brain.on_double_click()
            event.accept()

    # ------------------------------------------------------------------
    # Tray icon & reusable zero-leak Context menu
    # ------------------------------------------------------------------

    def _populate_menu(self, menu: QtWidgets.QMenu) -> None:
        _clear_menu(menu)

        status_act = menu.addAction(
            f"🐾 {self.config.pet_name} — {self.brain.mood_label} (Pets: {self.config.total_pets})"
        )
        status_act.setEnabled(False)
        menu.addSeparator()

        act_toss = menu.addAction("Toss Red Yarn Ball 🧶")
        act_toss.triggered.connect(lambda _=False: self.brain.toss_ball())

        act_call = menu.addAction(f"Call '{self.config.pet_name}!' ♪")
        act_call.triggered.connect(self.brain.command_call_miku)

        act_jam = menu.addAction(f"{self.config.pet_name} 39 ♪ Mode")
        act_jam.triggered.connect(self.brain.command_miku_jam)

        act_play = menu.addAction("Play with Red Ball")
        act_play.triggered.connect(self.brain.command_play)

        act_stretch = menu.addAction("Stretch")
        act_stretch.triggered.connect(self.brain.command_stretch)

        act_sleep = menu.addAction("Sleep on Taskbar")
        act_sleep.triggered.connect(self.brain.command_sleep_on_taskbar)

        act_chase = menu.addAction("Chase Mouse Cursor")
        act_chase.triggered.connect(self.brain.command_chase_cursor)

        act_walk = menu.addAction("Walk / Explore")
        act_walk.triggered.connect(self.brain.command_wake_and_walk)

        menu.addSeparator()

        roam_menu = menu.addMenu("Roam Area")
        for label, key in [("Full Screen + Taskbar", "fullscreen"), ("Taskbar Only", "taskbar")]:
            a = roam_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self.config.roam_mode == key)
            a.triggered.connect(lambda _=False, k=key: self._set_roam_mode(k))

        cursor_menu = menu.addMenu("Mouse Cursor Behavior")
        for label, key in [
            ("Playful (Smart Offset)", "playful"),
            ("Always Chase", "chase"),
            ("Ignore Cursor", "ignore"),
        ]:
            a = cursor_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self.config.cursor_mode == key)
            a.triggered.connect(lambda _=False, k=key: self._set_cursor_mode(k))

        scale_menu = menu.addMenu("Cat Size")
        for label, val in [
            ("Small (0.75x)", 0.75),
            ("Normal (1.0x)", 1.0),
            ("Large (1.3x)", 1.3),
            ("Chonky (1.6x)", 1.6),
        ]:
            a = scale_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(abs(self.config.scale - val) < 0.05)
            a.triggered.connect(lambda _=False, v=val: self._set_scale(v))

        behavior_menu = menu.addMenu("Behavior")
        for label, checked, slot in [
            ("Perch on Windows", self.config.perch_on_windows, self._toggle_perch_on_windows),
            ("Head Tracks Cursor", self.config.head_tracking, self._toggle_head_tracking),
            ("Music Reactive (MPRIS ♪)", self.config.mpris_reactive, self._toggle_mpris_reactive),
            ("Calm Mode (More Naps)", self.config.calm_mode, self._toggle_calm_mode),
        ]:
            a = behavior_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(bool(checked))
            a.triggered.connect(slot)

        pomo_menu = menu.addMenu("Pomodoro Stretch")
        for mins in POMODORO_INTERVALS:
            label = _POMODORO_LABELS.get(mins, f"{mins} min")
            a = pomo_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self.config.pomodoro_minutes == mins)
            a.triggered.connect(lambda _=False, m=mins: self._set_pomodoro_minutes(m))

        sound_menu = menu.addMenu("Sound Effects")
        act_sound = sound_menu.addAction("Enable Soft Cat Sounds")
        act_sound.setCheckable(True)
        act_sound.setChecked(self.config.sound_enabled)
        act_sound.triggered.connect(self._toggle_sound_enabled)

        sound_menu.addSeparator()
        vol_menu = sound_menu.addMenu("Volume")
        for label, vol in _VOLUME_PRESETS:
            a = vol_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(abs(self.config.sound_volume - vol) < 0.05)
            a.triggered.connect(lambda _=False, v=vol: self._set_sound_volume(v))

        menu.addSeparator()

        act_autostart = menu.addAction("Launch on Login (Autostart)")
        act_autostart.setCheckable(True)
        act_autostart.setChecked(is_autostart_enabled())
        act_autostart.triggered.connect(self._toggle_autostart)

        act_updates = menu.addAction("Check for Updates...")
        act_updates.triggered.connect(self._check_for_updates)

        menu.addSeparator()

        if self._tray is not None or self._paused:
            act_pause = menu.addAction("Resume Cat" if self._paused else "Pause / Hide Cat")
            act_pause.triggered.connect(self._toggle_pause)

        act_quit = menu.addAction("Quit")
        act_quit.triggered.connect(self._quit_app)

    def _show_context_menu(self, global_pt: QtCore.QPoint) -> None:
        self._menu_open = True
        menu = QtWidgets.QMenu(self)
        self._populate_menu(menu)
        try:
            menu.exec(global_pt)
        finally:
            _clear_menu(menu)
            menu.deleteLater()
            self._menu_open = False
            self._update_click_mask()

    def _refresh_tray_menu(self) -> None:
        if self._tray_menu is not None:
            self._populate_menu(self._tray_menu)

    def _setup_tray(self) -> None:
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon_path = self.library.tray_icon_path
        icon = QtGui.QIcon(str(icon_path)) if icon_path.exists() else QtGui.QIcon()
        tray = QtWidgets.QSystemTrayIcon(icon, self)
        tray.setToolTip(f"{self.config.pet_name} — Desktop Cat")
        self._tray_menu = QtWidgets.QMenu(self)
        self._tray_menu.aboutToShow.connect(self._refresh_tray_menu)
        self._populate_menu(self._tray_menu)
        tray.setContextMenu(self._tray_menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray = tray

    def _on_tray_activated(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QtWidgets.QSystemTrayIcon.ActivationReason.Trigger,
            QtWidgets.QSystemTrayIcon.ActivationReason.Context,
        ) and self._tray_menu is not None:
            self._populate_menu(self._tray_menu)
            self._tray_menu.exec(QtGui.QCursor.pos())

    def _show_notification(self, title: str, message: str, whisper: Optional[str] = None) -> None:
        if self._tray is not None and self._tray.isVisible():
            self._tray.showMessage(
                title,
                message,
                QtWidgets.QSystemTrayIcon.MessageIcon.Information,
                5000,
            )
        if whisper and not self._paused:
            self.brain._set_speech(whisper, 2.6)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self.update()

    def _set_roam_mode(self, mode: str) -> None:
        self.config.roam_mode = mode
        save_config(self.config)

    def _set_cursor_mode(self, mode: str) -> None:
        self.config.cursor_mode = mode
        save_config(self.config)

    def _set_scale(self, scale: float) -> None:
        self.config.scale = scale
        save_config(self.config)
        self._resize_widget_to_scale()
        self._ball_overlay.set_scale(scale)
        self._sync_window_position()
        self._sync_ball_overlay()
        self._update_click_mask()
        self.update()

    def _toggle_perch_on_windows(self, checked: bool) -> None:
        self.config.perch_on_windows = bool(checked)
        save_config(self.config)
        if not self.config.perch_on_windows:
            self._last_wrect = None
            self._last_win_info = None
            self.brain.set_active_window(None)

    def _toggle_head_tracking(self, checked: bool) -> None:
        self.config.head_tracking = bool(checked)
        save_config(self.config)

    def _toggle_mpris_reactive(self, checked: bool) -> None:
        self.config.mpris_reactive = bool(checked)
        save_config(self.config)
        if not self.config.mpris_reactive:
            self.brain.set_music_playing(False, "")

    def _toggle_calm_mode(self, checked: bool) -> None:
        self.config.calm_mode = bool(checked)
        save_config(self.config)

    def _set_pomodoro_minutes(self, minutes: int) -> None:
        self.config.pomodoro_minutes = int(minutes)
        save_config(self.config)
        self.brain.reset_pomodoro()

    def _toggle_sound_enabled(self, checked: bool) -> None:
        self.config.sound_enabled = bool(checked)
        save_config(self.config)
        self.sound_engine.set_enabled(self.config.sound_enabled)

    def _set_sound_volume(self, volume: float) -> None:
        self.config.sound_volume = float(volume)
        save_config(self.config)
        self.sound_engine.set_volume(self.config.sound_volume)

    def _toggle_autostart(self, checked: bool) -> None:
        ok = set_autostart(bool(checked), self.library.assets_dir)
        title = f"{self.config.pet_name} — Autostart"
        if not ok:
            self._show_notification(
                title,
                "Could not update autostart desktop entry.",
                whisper="autostart error",
            )
            return
        if checked:
            self._show_notification(
                title,
                "Launch on Login enabled — Miku will return automatically after reboot.",
                whisper="autostart on~",
            )
        else:
            self._show_notification(
                title,
                "Launch on Login disabled.",
                whisper="autostart off",
            )

    def _check_for_updates(self, _checked: bool = False) -> None:
        if self._update_check_in_flight:
            return
        self._update_check_in_flight = True
        if not self._paused:
            self.brain._set_speech("checking updates...", 1.5)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self.update()

        def _on_bg_result(res: Optional[Tuple[str, str]]) -> None:
            if self._cleaned_up:
                return
            try:
                self._update_result_signal.emit(res)
            except RuntimeError:
                pass

        check_latest_release_async(__version__, _on_bg_result)

    @_qt_slot(object)
    def _on_update_check_result(self, result: object) -> None:
        self._update_check_in_flight = False
        if self._cleaned_up:
            return
        title = f"{self.config.pet_name} — Updates"
        if result is None:
            self._show_notification(
                title,
                "Could not check for updates right now (offline or rate-limited).",
                whisper="offline~?",
            )
            return
        tag, url = result  # type: ignore[misc]
        if url:
            self._show_notification(
                title,
                f"New version {tag} is available!\n{url}",
                whisper=f"update {tag} ♪",
            )
        else:
            self._show_notification(
                title,
                f"You are already on the latest version (v{__version__}).",
                whisper=f"up to date v{__version__}",
            )

    def _toggle_pause(self, _checked: bool = False) -> None:
        if self._tray is None and not self._paused:
            return
        self._paused = not self._paused
        if self._paused:
            self.hide()
            self._ball_overlay.sync_position(None)
        else:
            self._last_tick = time.monotonic()
            self._last_render_sig = None
            self.show()
            if self.x11.available:
                self.x11.apply_overlay_hints(int(self.winId()))
            self._update_click_mask()
            self._sync_ball_overlay()
            self.update()

    def _quit_app(self, _checked: bool = False) -> None:
        self.cleanup()
        QtWidgets.QApplication.quit()


def run_qt_app(library: SpriteLibrary, config: PetConfig) -> int:
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(f"{config.pet_name} — Linux Desktop Cat")

    pet = CatOverlayWidget(library, config)
    app.aboutToQuit.connect(pet.cleanup)

    signal.signal(signal.SIGINT, lambda *_: app.quit())
    sig_timer = QtCore.QTimer(pet)
    sig_timer.start(250)
    sig_timer.timeout.connect(lambda: None)

    pet.show()
    return app.exec()
