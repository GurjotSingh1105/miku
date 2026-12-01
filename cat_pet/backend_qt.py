"""PySide6 / PyQt6 desktop pet overlay backend (X11, XWayland, and cross-platform)."""

from __future__ import annotations

import math
import signal
import sys
import time
from typing import Dict, Optional, Tuple

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    QT_BINDING = "PySide6"
except ImportError:
    from PyQt6 import QtCore, QtGui, QtWidgets
    QT_BINDING = "PyQt6"

from .brain import CatBrain, CatState, RenderSnapshot, ScreenBounds
from .config import PetConfig, save_config
from .platform_linux import X11OverlayHelper, compute_screen_bounds, detect_linux_session
from .sprites import SpriteFrameMeta, SpriteLibrary

Qt = QtCore.Qt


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


class CatOverlayWidget(QtWidgets.QWidget):
    """Frameless, translucent, click-through-outside-cat, always-on-top pet widget."""

    def __init__(self, library: SpriteLibrary, config: PetConfig) -> None:
        super().__init__(None)
        self.library = library
        self.config = config
        self.session = detect_linux_session()
        self.x11 = X11OverlayHelper()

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

        # Pre-cache sprite pixmaps, soft shadow pixmap, and reusable fonts/pens
        self._pixmaps: Dict[Tuple[str, int, bool], QtGui.QPixmap] = {}
        self._load_pixmaps()
        self._shadow_pm = self._build_shadow_pixmap()
        self._rebuild_fonts()

        bounds = self._query_screen_bounds()
        self.brain = CatBrain(bounds=bounds, config=config)
        self._config_dirty = False
        self.brain._on_pet_callback = self._mark_config_dirty
        self._snapshot: RenderSnapshot = self.brain.step(1.0 / max(15, config.fps))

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
        self._win_pos = QtCore.QPoint(0, 0)
        self._last_render_sig: Optional[Tuple[object, ...]] = None
        self._idle_tick_toggle = False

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
        screen = None
        if app is not None:
            cursor_pt = QtGui.QCursor.pos()
            screen = app.screenAt(cursor_pt) or app.primaryScreen()
        if screen is None:
            return ScreenBounds()
        g = screen.geometry()
        a = screen.availableGeometry()
        return compute_screen_bounds(
            (g.x(), g.y(), g.width(), g.height()),
            (a.x(), a.y(), a.width(), a.height()),
            taskbar_offset_px=self.config.taskbar_offset_px,
        )

    def _sync_window_position(self) -> None:
        ax_local, ay_local = self._anchor_local()
        wx = int(round(self._snapshot.anchor_x - ax_local))
        wy = int(round(self._snapshot.anchor_y - ay_local))
        if wx != self._win_pos.x() or wy != self._win_pos.y():
            self._win_pos = QtCore.QPoint(wx, wy)
            self.move(self._win_pos)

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
        if self.x11.available:
            self.x11.apply_overlay_hints(int(self.winId()))
            self._update_click_mask()

    def cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._timer.stop()
        self._flush_config_if_dirty(force=True)
        if self._tray is not None:
            self._tray.hide()
        self.x11.close()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.cleanup()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Tick & Painting
    # ------------------------------------------------------------------

    def _on_tick(self) -> None:
        if self._paused:
            return
        now = time.monotonic()
        dt = now - self._last_tick
        self._last_tick = now

        if now - self._last_bounds_check > 1.5:
            self._last_bounds_check = now
            self.brain.update_bounds(self._query_screen_bounds())

        self._flush_config_if_dirty(force=False)

        if now - self._last_x11_raise > 3.0 and not self._menu_open:
            self._last_x11_raise = now
            if self.x11.available:
                self.x11.apply_overlay_hints(int(self.winId()))
            self.raise_()

        if not self._dragging:
            cpos = QtGui.QCursor.pos()
            self.brain.set_cursor_pos(float(cpos.x()), float(cpos.y()), dt)

        self._snapshot = self.brain.step(dt)
        self._sync_window_position()
        self._update_click_mask()

        # Adaptive idle/sleep cadence: halve repaint wakeups when gently breathing
        low_motion = (
            self.brain.state in (CatState.SLEEP, CatState.SIT_IDLE, CatState.LIE_RELAXED, CatState.BACK_VIEW)
            and self._snapshot.speech_text is None
            and not self._snapshot.particles
        )
        if low_motion:
            self._idle_tick_toggle = not self._idle_tick_toggle
            if self._idle_tick_toggle:
                return

        sig = _render_signature(self._snapshot)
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
                self._last_render_sig = _render_signature(self._snapshot)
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
        menu.clear()

        status_act = menu.addAction(f"🐾 {self.config.pet_name} — {self.brain.mood_label} (Pets: {self.config.total_pets})")
        status_act.setEnabled(False)
        menu.addSeparator()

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
        for label, val in [("Small (0.75x)", 0.75), ("Normal (1.0x)", 1.0), ("Large (1.3x)", 1.3), ("Chonky (1.6x)", 1.6)]:
            a = scale_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(abs(self.config.scale - val) < 0.05)
            a.triggered.connect(lambda _=False, v=val: self._set_scale(v))

        act_calm = menu.addAction("Calm Mode (More Naps)")
        act_calm.setCheckable(True)
        act_calm.setChecked(self.config.calm_mode)
        act_calm.triggered.connect(self._toggle_calm_mode)

        menu.addSeparator()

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
            menu.deleteLater()
            self._menu_open = False
            self._update_click_mask()

    def _setup_tray(self) -> None:
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon_path = self.library.tray_icon_path
        icon = QtGui.QIcon(str(icon_path)) if icon_path.exists() else QtGui.QIcon()
        tray = QtWidgets.QSystemTrayIcon(icon, self)
        tray.setToolTip(f"{self.config.pet_name} — Desktop Cat")
        self._tray_menu = QtWidgets.QMenu(self)
        self._tray_menu.aboutToShow.connect(lambda: self._populate_menu(self._tray_menu))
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
        self._sync_window_position()
        self._update_click_mask()
        self.update()

    def _toggle_calm_mode(self, checked: bool) -> None:
        self.config.calm_mode = bool(checked)
        save_config(self.config)

    def _toggle_pause(self) -> None:
        self._paused = not self._paused
        if self._paused:
            self.hide()
        else:
            self._last_tick = time.monotonic()
            self._last_render_sig = None
            self.show()
            if self.x11.available:
                self.x11.apply_overlay_hints(int(self.winId()))
            self._update_click_mask()
            self.update()

    def _quit_app(self) -> None:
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
