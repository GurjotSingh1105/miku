"""PySide6 / PyQt6 desktop pet overlay backend (X11, XWayland, and cross-platform)."""

from __future__ import annotations

import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Dict, Optional, Sequence, Tuple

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
    InstallInfo,
    IpcServer,
    MprisMusicProbe,
    ReleaseUpdateInfo,
    WindowRect,
    X11GlobalHotkey,
    X11OverlayHelper,
    apply_update_and_prepare_relaunch,
    assert_windows_topmost,
    build_virtual_screen_bounds,
    clean_relaunch_env,
    cleanup_user_data,
    create_windows_hotkey,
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

if TYPE_CHECKING:
    from .ui_settings_qt import MikuSettingsDialog as _MikuSettingsDialogType

# Lazy-imported on first Settings open unless patched by tests.
MikuSettingsDialog: object = None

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
_HIDDEN_IDLE_TICK_MS = 220
_DAILY_UPDATE_INTERVAL_SEC = 86400.0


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
        snap.portal_active,
        snap.portal_frame if snap.portal_active else -1,
        int(round(snap.portal_x)) if snap.portal_active else 0,
        int(round(snap.portal_y)) if snap.portal_active else 0,
        round(snap.portal_scale, 3) if snap.portal_active else 0.0,
        round(snap.portal_alpha, 3) if snap.portal_active else 0.0,
        round(snap.cat_alpha, 3),
        snap.is_hidden,
        snap.state_name if debug_hud else "",
    )


def _clear_menu(menu: QtWidgets.QMenu) -> None:
    """Detach and schedule deletion for nested submenus before clearing actions (zero-leak)."""
    for act in list(menu.actions()):
        sub = act.menu()
        if sub is not None:
            _clear_menu(sub)
            menu.removeAction(act)
            sub.deleteLater()
    menu.clear()


class _FloatingPropOverlay(QtWidgets.QWidget):
    """Shared lightweight click-through floating overlay for thrown props (ball / treat)."""

    def __init__(
        self,
        shadow_pixmap: QtGui.QPixmap,
        base_size: Tuple[float, float],
        scale: float = 1.0,
    ) -> None:
        super().__init__(None)
        self._x11 = X11OverlayHelper()
        self._shadow_pm = shadow_pixmap
        self._base_size = base_size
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
        bw0, bh0 = self._base_size
        bw = max(8, int(round(bw0 * scale)))
        bh = max(8, int(round(bh0 * scale)))
        pad = max(10, int(round(12 * scale)))
        w = max(32, bw + pad * 2)
        h = max(34, bh + pad * 2 + max(4, int(round(4 * scale))))
        self.setFixedSize(w, h)

    def set_scale(self, scale: float) -> None:
        """Resize the prop overlay when cat scale changes."""
        if abs(scale - self._scale) < 1e-4:
            return
        self._resize_to_scale(scale)
        self._last_pos = None
        if self.isVisible():
            self.update()

    def sync_position(self, pos: Optional[Tuple[float, float]]) -> None:
        """Move and show the overlay at `pos`, or hide it when inactive."""
        if pos is None or self._cleaned_up:
            if self.isVisible():
                self.hide()
                self._last_pos = None
            return
        cx = self.width() * 0.5
        cy = self.height() * 0.5 - 2.0 * self._scale
        wx = int(round(pos[0] - cx))
        wy = int(round(pos[1] - cy))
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
        elif os.name == "nt":
            assert_windows_topmost(int(self.winId()))

    def _paint_prop(self, painter: QtGui.QPainter, bx: int, by: int, bw: int, bh: int) -> None:
        raise NotImplementedError

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)

        bw0, bh0 = self._base_size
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
        self._paint_prop(painter, bx, by, bw, bh)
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


class YarnBallOverlay(_FloatingPropOverlay):
    """Lightweight child-free click-through floating overlay for the throwable red yarn ball."""

    def __init__(
        self,
        ball_pixmap: Optional[QtGui.QPixmap],
        shadow_pixmap: QtGui.QPixmap,
        ball_base_size: Tuple[float, float],
        scale: float = 1.0,
    ) -> None:
        self._ball_pm = ball_pixmap
        self._ball_base_size = ball_base_size
        super().__init__(shadow_pixmap, ball_base_size, scale=scale)

    def _paint_prop(self, painter: QtGui.QPainter, bx: int, by: int, bw: int, bh: int) -> None:
        if self._ball_pm is not None and not self._ball_pm.isNull():
            painter.drawPixmap(QtCore.QRect(bx, by, bw, bh), self._ball_pm)
        else:
            painter.setBrush(QtGui.QColor(220, 48, 64))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QtCore.QRect(bx, by, bw, bh))


class TreatOverlay(_FloatingPropOverlay):
    """Click-through floating golden fish biscuit treat overlay."""

    def __init__(self, shadow_pixmap: QtGui.QPixmap, scale: float = 1.0) -> None:
        super().__init__(shadow_pixmap, (26.0, 18.0), scale=scale)

    def _paint_prop(self, painter: QtGui.QPainter, bx: int, by: int, bw: int, bh: int) -> None:
        path_cls = getattr(QtGui, "QPainterPath", None)
        if path_cls is not None and hasattr(painter, "drawPath"):
            outline = QtGui.QPen(QtGui.QColor("#5C3518"), max(1.2, 1.4 * self._scale))
            painter.setPen(outline)
            painter.setBrush(QtGui.QColor("#F3A847"))
            fish = path_cls()
            fish.moveTo(bx + bw * 0.08, by + bh * 0.50)
            fish.cubicTo(
                bx + bw * 0.25, by + bh * 0.06,
                bx + bw * 0.65, by + bh * 0.12,
                bx + bw * 0.76, by + bh * 0.44,
            )
            fish.lineTo(bx + bw * 0.96, by + bh * 0.18)
            fish.lineTo(bx + bw * 0.90, by + bh * 0.50)
            fish.lineTo(bx + bw * 0.96, by + bh * 0.82)
            fish.lineTo(bx + bw * 0.76, by + bh * 0.56)
            fish.cubicTo(
                bx + bw * 0.65, by + bh * 0.88,
                bx + bw * 0.25, by + bh * 0.94,
                bx + bw * 0.08, by + bh * 0.50,
            )
            fish.closeSubpath()
            painter.drawPath(fish)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor("#FFE094"))
            painter.drawEllipse(QtCore.QRectF(bx + bw * 0.22, by + bh * 0.24, bw * 0.30, bh * 0.22))
            painter.setBrush(QtGui.QColor("#47260E"))
            eye_r = max(1.5, 1.8 * self._scale)
            painter.drawEllipse(QtCore.QPointF(bx + bw * 0.26, by + bh * 0.44), eye_r, eye_r)
        else:
            painter.setBrush(QtGui.QColor(243, 168, 71))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QtCore.QRect(bx, by, bw, bh))


class CatOverlayWidget(QtWidgets.QWidget):
    """Frameless, translucent, click-through-outside-cat, always-on-top pet widget."""

    _update_info_signal = _qt_signal(object)
    _update_progress_signal = _qt_signal(int)
    _update_done_signal = _qt_signal(object)
    _gnome_ext_signal = _qt_signal(bool)

    def __init__(
        self,
        library: SpriteLibrary,
        config: PetConfig,
        initial_commands: Sequence[str] = (),
    ) -> None:
        super().__init__(None)
        self.library = library
        self.config = config
        refresh_autostart_if_enabled(self.library.assets_dir)

        self.session = detect_linux_session()
        self._is_x11_session = (
            self.session.os_name == "linux"
            and (
                self.session.session_type == "x11"
                or (not self.session.session_type and bool(os.environ.get("DISPLAY")))
            )
        )
        self._install_info: InstallInfo = detect_install_mode()

        self.x11 = X11OverlayHelper()
        self.active_window_probe = ActiveWindowProbe(self.session, self_win_id=0)
        self.mpris_probe = MprisMusicProbe()
        self.ipc_server = IpcServer()
        self.sound_engine = SoundEngine(enabled=config.sound_enabled, volume=config.sound_volume)

        self._hotkey: Optional[Any] = None
        self._hotkey_status: str = ""
        self._init_global_hotkey()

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
        if self.library.tray_icon_path.exists():
            self.setWindowIcon(QtGui.QIcon(str(self.library.tray_icon_path)))

        # Pre-warm startup pixmaps (remaining frames load lazily), soft shadow pixmap, and reusable fonts
        self._pixmaps: Dict[Tuple[str, int, bool], QtGui.QPixmap] = {}
        self._load_pixmaps()
        self._shadow_pm = self._build_shadow_pixmap()
        self._rebuild_fonts()

        if "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            ball_pm: Optional[QtGui.QPixmap] = self._get_pixmap("prop_ball", bmeta.index, False)
            ball_base_size = (bmeta.logical_width, bmeta.logical_height)
        else:
            ball_pm = None
            ball_base_size = (27.0, 25.0)
        self._ball_overlay = YarnBallOverlay(
            ball_pixmap=ball_pm,
            shadow_pixmap=self._shadow_pm,
            ball_base_size=ball_base_size,
            scale=config.scale,
        )
        self._treat_overlay = TreatOverlay(shadow_pixmap=self._shadow_pm, scale=config.scale)

        bounds = self._query_screen_bounds()
        self.brain = CatBrain(bounds=bounds, config=config)
        self.brain.set_local_hour()
        self._config_dirty = False
        self._config_purged = False
        self.brain._on_pet_callback = self._mark_config_dirty
        self.brain._on_treat_callback = self._mark_config_dirty

        open_settings_on_start = False
        if initial_commands:
            cpos = QtGui.QCursor.pos()
            self.brain.set_cursor_pos(float(cpos.x()), float(cpos.y()), 0.033)
            for cmd in initial_commands:
                action = str(cmd or "").strip().lower()
                if action == "settings":
                    open_settings_on_start = True
                elif action:
                    self.brain.handle_ipc_command(action)
        else:
            self.brain.greet_on_launch()

        self._snapshot: RenderSnapshot = self.brain.step(1.0 / max(15, config.fps))
        self._dispatch_sound_events(self._snapshot.sound_events)

        # Interaction, canvas geometry, portal, and throttling state
        self._pressed_left = False
        self._dragging = False
        self._press_global = QtCore.QPointF()
        self._last_drag_time = time.monotonic()
        self._menu_open = False
        self._paused = bool(self._snapshot.is_hidden)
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
        self._win_origin_x: int = 0
        self._win_origin_y: int = 0
        self._last_render_sig: Optional[Tuple[object, ...]] = None
        self._idle_tick_toggle = False

        # Settings dialog, GNOME companion probe & auto-updater state
        self._settings_dialog: Optional[_MikuSettingsDialogType] = None
        self._gnome_ext_active: Optional[bool] = None
        self._gnome_ext_probed = False
        self._gnome_ext_in_flight = False

        self._latest_update_info: Optional[ReleaseUpdateInfo] = None
        self._update_check_in_flight = False
        self._update_install_in_flight = False
        self._update_cancel_event = threading.Event()
        self._update_status_text = f"Current version: v{__version__}"
        self._update_busy = False
        self._update_progress_pct = -1

        self._update_info_signal.connect(
            self._on_update_info_result,
            Qt.ConnectionType.QueuedConnection,
        )
        self._update_progress_signal.connect(
            self._on_update_download_progress,
            Qt.ConnectionType.QueuedConnection,
        )
        self._update_done_signal.connect(
            self._on_update_download_done,
            Qt.ConnectionType.QueuedConnection,
        )
        self._gnome_ext_signal.connect(
            self._on_gnome_ext_result,
            Qt.ConnectionType.QueuedConnection,
        )

        self._resize_widget_to_scale()
        self._sync_window_position()
        self._sync_ball_overlay()

        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(_HIDDEN_IDLE_TICK_MS if self._snapshot.is_hidden else self._normal_tick_ms())

        self._tray: Optional[QtWidgets.QSystemTrayIcon] = None
        self._tray_menu: Optional[QtWidgets.QMenu] = None
        self._setup_tray()

        QtCore.QTimer.singleShot(400, self._ensure_gnome_ext_probed)
        if self.config.auto_check_updates and (time.time() - self.config.last_update_check_ts >= _DAILY_UPDATE_INTERVAL_SEC):
            QtCore.QTimer.singleShot(2500, lambda: self._start_update_check(silent=True))
        if open_settings_on_start:
            QtCore.QTimer.singleShot(0, self._open_settings_dialog)

    # ------------------------------------------------------------------
    # Global hotkey & Settings helpers
    # ------------------------------------------------------------------

    def _init_global_hotkey(self) -> None:
        if self._is_x11_session:
            self._hotkey = X11GlobalHotkey(self.config.hide_hotkey)
            if self._hotkey.bound:
                self.config.hide_hotkey = self._hotkey.spec
                self._hotkey_status = f"Global hotkey active: {self._hotkey.spec}"
            else:
                self._hotkey_status = self._hotkey.last_error or "Could not bind X11 global hotkey."
        elif self.session.os_name == "windows":
            self._hotkey = create_windows_hotkey(self.config.hide_hotkey)
            if self._hotkey.bound:
                self.config.hide_hotkey = self._hotkey.spec
                self._hotkey_status = f"Global hotkey active: {self._hotkey.spec}"
            else:
                self._hotkey_status = self._hotkey.last_error or "Could not bind Windows global hotkey."
        elif self.session.session_type == "wayland":
            self._hotkey_status = "Wayland session: use Desktop Shortcut Helper or CLI --toggle-hide."
        else:
            self._hotkey_status = "Native global hotkeys are unavailable on this platform."

    def _is_hotkey_bound(self) -> bool:
        return self._hotkey is not None and self._hotkey.bound

    def _ensure_gnome_ext_probed(self) -> None:
        if self._cleaned_up or self._gnome_ext_probed or self._gnome_ext_in_flight:
            return
        if (
            self.session.os_name != "linux"
            or self.session.session_type != "wayland"
            or self.session.compositor not in ("gnome", "unknown")
        ):
            self._gnome_ext_active = False
            self._gnome_ext_probed = True
            return

        self._gnome_ext_in_flight = True

        def _probe_worker() -> None:
            active = False
            try:
                active = bool(is_gnome_extension_active(timeout=0.25))
            except Exception:
                active = False
            if self._cleaned_up:
                return
            try:
                self._gnome_ext_signal.emit(active)
            except RuntimeError:
                pass

        threading.Thread(target=_probe_worker, name="miku-gnome-ext-probe", daemon=True).start()

    @_qt_slot(bool)
    def _on_gnome_ext_result(self, active: bool) -> None:
        self._gnome_ext_in_flight = False
        self._gnome_ext_probed = True
        self._gnome_ext_active = bool(active)
        if not self._cleaned_up:
            self._sync_settings_dialog()

    def _sync_settings_dialog(self) -> None:
        dlg = self._settings_dialog
        if dlg is None:
            return
        try:
            dlg.sync_state(
                self.config,
                total_pets=self.config.total_pets,
                autostart_enabled=is_autostart_enabled(),
                install_info=self._install_info,
                hotkey_status=self._hotkey_status,
                gnome_ext_active=self._gnome_ext_active,
            )
        except RuntimeError:
            self._settings_dialog = None

    def _push_update_state_to_dialog(self) -> None:
        dlg = self._settings_dialog
        if dlg is None:
            return
        try:
            dlg.set_update_state(
                status_text=self._update_status_text,
                update_info=self._latest_update_info,
                busy=self._update_busy,
                progress_pct=self._update_progress_pct,
            )
        except RuntimeError:
            self._settings_dialog = None

    def _on_settings_dialog_destroyed(self, _obj: object = None) -> None:
        self._settings_dialog = None

    def _open_settings_dialog(self, _checked: bool = False) -> None:
        if self._cleaned_up:
            return
        self._ensure_gnome_ext_probed()
        if self._settings_dialog is None:
            dialog_cls = MikuSettingsDialog
            if dialog_cls is None:
                from .ui_settings_qt import MikuSettingsDialog as dialog_cls
            dlg = dialog_cls(  # type: ignore[operator]
                self.config,
                on_config_changed=self._on_settings_config_changed,
                on_toggle_autostart=self._on_settings_toggle_autostart,
                on_test_sound=self._on_settings_test_sound,
                on_rebind_hotkey=self._on_settings_rebind_hotkey,
                on_setup_wayland_hotkey=self._on_settings_setup_wayland_hotkey,
                on_check_updates=self._on_settings_check_updates,
                on_install_update=self._on_settings_install_update,
                on_reset_defaults=self._on_settings_reset_defaults,
                on_cleanup_data=self._on_settings_cleanup_data,
                on_quit_app=self._quit_app,
                parent=None,
            )
            dlg.destroyed.connect(self._on_settings_dialog_destroyed)
            if not self.windowIcon().isNull():
                dlg.setWindowIcon(self.windowIcon())
            self._settings_dialog = dlg
        self._sync_settings_dialog()
        self._push_update_state_to_dialog()
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def _on_settings_config_changed(self, cfg: PetConfig, layout_or_fps_changed: bool) -> None:
        if self._cleaned_up:
            return
        self._config_purged = False
        old_scale = self.config.scale
        old_fps = self.config.fps
        old_pomo = self.config.pomodoro_minutes
        old_name = self.config.pet_name
        old_debug = self.config.debug_hud

        if cfg is not self.config:
            self.config.pet_name = cfg.pet_name
            self.config.scale = cfg.scale
            self.config.fps = cfg.fps
            self.config.roam_mode = cfg.roam_mode
            self.config.cursor_mode = cfg.cursor_mode
            self.config.allow_sleep_on_taskbar = cfg.allow_sleep_on_taskbar
            self.config.calm_mode = cfg.calm_mode
            self.config.taskbar_offset_px = cfg.taskbar_offset_px
            self.config.debug_hud = cfg.debug_hud
            self.config.perch_on_windows = cfg.perch_on_windows
            self.config.mpris_reactive = cfg.mpris_reactive
            self.config.sound_enabled = cfg.sound_enabled
            self.config.sound_volume = cfg.sound_volume
            self.config.pomodoro_minutes = cfg.pomodoro_minutes
            self.config.head_tracking = cfg.head_tracking
            self.config.portal_animation = cfg.portal_animation
            self.config.portal_monitor_hop = cfg.portal_monitor_hop
            self.config.spawn_near_cursor_on_unhide = cfg.spawn_near_cursor_on_unhide
            self.config.auto_hide_fullscreen = cfg.auto_hide_fullscreen
            self.config.auto_check_updates = cfg.auto_check_updates
            self.config.auto_install_updates = cfg.auto_install_updates

        self.config.clamp()
        save_config(self.config)
        self._config_dirty = False

        self.sound_engine.set_enabled(self.config.sound_enabled)
        self.sound_engine.set_volume(self.config.sound_volume)

        if not self.config.perch_on_windows:
            self._last_wrect = None
            self._last_win_info = None
            self.brain.set_active_window(None)
        if not self.config.mpris_reactive:
            self.brain.set_music_playing(False, "")
        if self.config.pomodoro_minutes != old_pomo:
            self.brain.reset_pomodoro()

        if self._tray is not None and self.config.pet_name != old_name:
            self._tray.setToolTip(f"{self.config.pet_name} — Desktop Cat")

        if not self.config.auto_hide_fullscreen and self.brain.hidden_by_fullscreen:
            was_hidden = self.brain.is_hidden
            self.brain.start_portal_show(target_cursor=False)
            if was_hidden and not self.brain.is_hidden:
                self._snapshot = self.brain._build_snapshot(consume_sounds=True)
                self._dispatch_sound_events(self._snapshot.sound_events)
                self._enter_visible_from_hidden()

        if abs(self.config.scale - old_scale) >= 1e-4 or layout_or_fps_changed:
            if abs(self.config.scale - old_scale) >= 1e-4:
                self._resize_widget_to_scale()
                self._ball_overlay.set_scale(self.config.scale)
                self._treat_overlay.set_scale(self.config.scale)
                self._sync_window_position()
                self._sync_ball_overlay()
                self._update_click_mask()
            if (self.config.fps != old_fps or layout_or_fps_changed) and not self.brain.is_hidden:
                self._set_tick_interval(self._normal_tick_ms())

        if self.config.debug_hud != old_debug or layout_or_fps_changed:
            self._last_render_sig = None
            if not self.brain.is_hidden:
                self.update()

    def _on_settings_toggle_autostart(self, enabled: bool) -> bool:
        self._config_purged = False
        ok = set_autostart(bool(enabled), self.library.assets_dir)
        self._refresh_tray_menu()
        return ok

    def _on_settings_test_sound(self, event: str) -> None:
        was_enabled = self.sound_engine.enabled
        prev_vol = self.sound_engine.volume
        try:
            if not was_enabled:
                self.sound_engine.set_enabled(True)
            if prev_vol <= 0.0:
                self.sound_engine.set_volume(0.35)
            self.sound_engine.play(event)
        finally:
            if not was_enabled:
                self.sound_engine.set_enabled(False)
            if prev_vol <= 0.0:
                self.sound_engine.set_volume(prev_vol)

    def _on_settings_rebind_hotkey(self, spec: str) -> Tuple[bool, str]:
        if self._hotkey is not None:
            ok, msg = self._hotkey.rebind(spec)
            if ok:
                self.config.hide_hotkey = self._hotkey.spec
                self.config.clamp()
                save_config(self.config)
            self._hotkey_status = msg
            self._refresh_tray_menu()
            return ok, msg

        try:
            mods, key = parse_hotkey_spec(spec)
        except ValueError as exc:
            self._hotkey_status = str(exc)
            return False, self._hotkey_status

        canonical = "+".join((*mods, key)) if mods else key
        self.config.hide_hotkey = canonical
        self.config.clamp()
        save_config(self.config)
        if self.session.session_type == "wayland":
            self._hotkey_status = (
                f"Saved {canonical}. Use the Wayland shortcut helper below to bind it in your compositor."
            )
        else:
            self._hotkey_status = f"Saved {canonical} (X11 global hotkey unavailable on this platform)."
        return True, self._hotkey_status

    def _on_settings_setup_wayland_hotkey(self, spec: str) -> Tuple[bool, str]:
        ok, msg = setup_wayland_hotkey(spec)
        if ok:
            try:
                mods, key = parse_hotkey_spec(spec)
                self.config.hide_hotkey = "+".join((*mods, key)) if mods else key
                self.config.clamp()
                save_config(self.config)
            except ValueError:
                pass
        self._hotkey_status = msg
        return ok, msg

    def _on_settings_check_updates(self) -> None:
        self._start_update_check(silent=False)

    def _on_settings_install_update(self) -> None:
        self._start_update_install(silent=False)

    def _on_settings_reset_defaults(self) -> Tuple[bool, str]:
        if self._cleaned_up:
            return False, "Window is closing."
        self._config_purged = False
        fresh = PetConfig()
        fresh.clamp()
        self.config.total_pets = fresh.total_pets
        self.config.last_update_check_ts = fresh.last_update_check_ts
        self._on_settings_config_changed(fresh, True)
        ok_hk, _ = self._on_settings_rebind_hotkey(fresh.hide_hotkey)
        if not ok_hk:
            self.config.hide_hotkey = fresh.hide_hotkey
            save_config(self.config)
        self._rebuild_fonts()
        if not self.brain.is_hidden and not self._paused:
            self.brain._set_speech("defaults restored~", 1.8)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self.update()
        self._refresh_tray_menu()
        self._sync_settings_dialog()
        return True, "Restored all settings & hotkey to factory defaults."

    def _on_settings_cleanup_data(self) -> Tuple[bool, str]:
        self._config_purged = True
        self._config_dirty = False
        report = cleanup_user_data()
        try:
            self.sound_engine.cleanup()
        except Exception:
            pass
        self._refresh_tray_menu()
        self._sync_settings_dialog()
        return report.ok, format_cleanup_summary(report)

    # ------------------------------------------------------------------
    # Pixmaps, canvas sizing, portal geometry & window positioning
    # ------------------------------------------------------------------

    def _get_pixmap(self, group_name: str, frame_index: int, facing_right: bool) -> QtGui.QPixmap:
        meta = self.library.get(group_name, frame_index)
        mirrored = bool(facing_right) and group_name != "portal"
        key = (group_name, meta.index, mirrored)
        pm = self._pixmaps.get(key)
        if pm is None:
            img = QtGui.QImage(str(meta.path))
            if mirrored:
                img = img.mirrored(True, False)
            pm = QtGui.QPixmap.fromImage(img)
            self._pixmaps[key] = pm
        return pm

    def _load_pixmaps(self) -> None:
        """Pre-warm startup pixmaps; remaining sprite frames decode lazily on first draw."""
        if "idle" in self.library.groups:
            self._get_pixmap("idle", 0, False)
        if "prop_ball" in self.library.groups:
            self._get_pixmap("prop_ball", 0, False)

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
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            focus_fn = getattr(QtWidgets.QApplication, "focusWidget", None)
            fw = focus_fn() if callable(focus_fn) else None
            if not isinstance(fw, QtWidgets.QLineEdit):
                self._sync_settings_dialog()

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

    def _dispatch_sound_events(self, events: Sequence[str]) -> None:
        for ev in events:
            self.sound_engine.play(ev)

    def _normal_tick_ms(self) -> int:
        return max(16, int(round(1000.0 / max(15, self.config.fps))))

    def _set_tick_interval(self, interval_ms: int) -> None:
        interval_ms = max(16, int(interval_ms))
        if not self._timer.isActive():
            self._timer.start(interval_ms)
        elif self._timer.interval() != interval_ms:
            self._timer.setInterval(interval_ms)

    def _base_canvas_metrics(self) -> Tuple[int, int, int]:
        s = self.config.scale
        w = max(280, int(round(360 * s)))
        h = max(240, int(round(310 * s)))
        bottom_pad = max(44, int(round(56 * s)))
        return w, h, bottom_pad

    def _resize_widget_to_scale(self) -> None:
        w, h, _ = self._base_canvas_metrics()
        self.setFixedSize(w, h)
        self._rebuild_fonts()
        self._last_render_sig = None

    @staticmethod
    def _sprite_rect(
        meta: SpriteFrameMeta,
        anchor_x: float,
        anchor_y: float,
        facing_right: bool,
        scale: float,
        squash_x: float = 1.0,
        squash_y: float = 1.0,
        center_anchor: bool = False,
    ) -> Tuple[int, int, int, int]:
        return meta.draw_origin(
            anchor_x=anchor_x,
            anchor_y=anchor_y,
            facing_right=facing_right,
            scale=scale,
            squash_x=squash_x,
            squash_y=squash_y,
            center_anchor=center_anchor,
        )

    def _anchor_local(self) -> Tuple[float, float]:
        return (
            self._snapshot.anchor_x - self._win_origin_x,
            self._snapshot.anchor_y - self._win_origin_y,
        )

    def _compute_canvas_layout(self, snap: RenderSnapshot) -> Tuple[int, int, int, int]:
        s = self.config.scale
        base_w, base_h, bottom_pad = self._base_canvas_metrics()
        if not snap.portal_active:
            win_x = int(round(snap.anchor_x - base_w * 0.5))
            win_y = int(round(snap.anchor_y - (base_h - bottom_pad)))
            return win_x, win_y, base_w, base_h

        # Compute virtual-desktop bounding box encompassing BOTH Miku and portal + glow halo.
        cat_meta = self.library.get(snap.group, snap.frame_index)
        cx0, cy0, cw, ch = self._sprite_rect(
            cat_meta,
            anchor_x=snap.anchor_x,
            anchor_y=snap.anchor_y,
            facing_right=snap.facing_right,
            scale=s,
            squash_x=snap.squash_x,
            squash_y=snap.squash_y,
            center_anchor=snap.center_anchor,
        )
        pad_x = max(24, int(round(32 * s)))
        pad_top = max(36, int(round(44 * s)))
        pad_bot = max(16, int(round(20 * s)))
        u_left = cx0 - pad_x
        u_right = cx0 + cw + pad_x
        u_top = cy0 - pad_top
        u_bot = max(cy0 + ch + pad_bot, int(math.ceil(snap.anchor_y + 20.0 * s)))

        if "portal" in self.library.groups:
            p_meta = self.library.get("portal", snap.portal_frame)
            pw_base, ph_base = p_meta.logical_width, p_meta.logical_height
        else:
            pw_base, ph_base = 90.0, 140.0
        p_sc = max(0.2, snap.portal_scale)
        halo_hw = int(math.ceil(pw_base * s * p_sc * 0.72)) + 6
        halo_hh = int(math.ceil(ph_base * s * p_sc * 0.64)) + 6
        u_left = min(u_left, int(math.floor(snap.portal_x)) - halo_hw)
        u_right = max(u_right, int(math.ceil(snap.portal_x)) + halo_hw)
        u_top = min(u_top, int(math.floor(snap.portal_y)) - halo_hh)
        u_bot = max(u_bot, int(math.ceil(snap.portal_y)) + halo_hh)

        win_w = max(base_w, u_right - u_left + 16)
        win_h = max(base_h, u_bot - u_top + 16)

        focus_y = max(snap.anchor_y, snap.portal_y + 58.0 * s)
        win_x = int(round(snap.portal_x - win_w * 0.5))
        win_y = int(round(focus_y - (win_h - bottom_pad)))

        if u_left < win_x or u_right > win_x + win_w:
            win_x = int(round((u_left + u_right) * 0.5 - win_w * 0.5))
        if u_top < win_y or u_bot > win_y + win_h:
            win_y = int(round((u_top + u_bot) * 0.5 - win_h * 0.5))
        return win_x, win_y, win_w, win_h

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
        wx, wy, ww, wh = self._compute_canvas_layout(self._snapshot)
        if ww != self.width() or wh != self.height():
            self.setFixedSize(ww, wh)
            self._last_render_sig = None
        self._win_origin_x = wx
        self._win_origin_y = wy
        if self._last_win_xy != (wx, wy):
            self._last_win_xy = (wx, wy)
            self.move(wx, wy)

    def _sync_ball_overlay(self) -> None:
        if self._snapshot.is_hidden or self._paused or self._cleaned_up:
            self._ball_overlay.sync_position(None)
            self._treat_overlay.sync_position(None)
            return
        self._ball_overlay.sync_position(self._snapshot.ball_pos)
        self._treat_overlay.sync_position(self._snapshot.treat_pos)

    def _update_click_mask(self) -> None:
        if self._cleaned_up or not self.x11.available:
            return
        if self._snapshot.is_hidden:
            self.x11.set_input_rects(int(self.winId()), [])
            return
        if self._menu_open:
            return

        snap = self._snapshot
        rects: list[tuple[int, int, int, int]] = []
        win_w, win_h = self.width(), self.height()

        if snap.cat_alpha > 0.05:
            meta = self.library.get(snap.group, snap.frame_index)
            ax_local = snap.anchor_x - self._win_origin_x
            ay_local = snap.anchor_y - self._win_origin_y
            dx, dy, dw, dh = self._sprite_rect(
                meta,
                anchor_x=ax_local,
                anchor_y=ay_local,
                facing_right=snap.facing_right,
                scale=self.config.scale,
                squash_x=snap.squash_x,
                squash_y=snap.squash_y,
                center_anchor=snap.center_anchor,
            )
            rects.extend(
                _rect_list_for_widget(
                    meta, dx, dy, dw, dh,
                    snap.facing_right,
                    win_w, win_h,
                )
            )

        if snap.portal_active and snap.portal_alpha > 0.05 and snap.portal_scale > 0.15:
            if "portal" in self.library.groups:
                p_meta = self.library.get("portal", snap.portal_frame)
                px_local = snap.portal_x - self._win_origin_x
                py_local = snap.portal_y - self._win_origin_y
                pdx, pdy, pdw, pdh = self._sprite_rect(
                    p_meta,
                    anchor_x=px_local,
                    anchor_y=py_local,
                    facing_right=False,
                    scale=self.config.scale * snap.portal_scale,
                    center_anchor=True,
                )
                rects.extend(
                    _rect_list_for_widget(
                        p_meta, pdx, pdy, pdw, pdh,
                        False,
                        win_w, win_h,
                    )
                )

        self.x11.set_input_rects(int(self.winId()), rects)

    def _enter_hidden_state(self) -> None:
        self._paused = True
        if self.x11.available:
            self.x11.set_input_rects(int(self.winId()), [])
        self._ball_overlay.sync_position(None)
        self.hide()
        self._set_tick_interval(_HIDDEN_IDLE_TICK_MS)
        self._last_render_sig = None

    def _enter_visible_from_hidden(self) -> None:
        self._paused = False
        self._set_tick_interval(self._normal_tick_ms())
        self._last_tick = time.monotonic()
        self._last_render_sig = None
        self._sync_window_position()
        self.show()
        if self.x11.available:
            wid = int(self.winId())
            self.x11.apply_overlay_hints(wid)
            self.x11._last_rects_sig = None
        elif self.session.os_name == "windows":
            assert_windows_topmost(int(self.winId()))
        self.raise_()
        self._update_click_mask()
        self._sync_ball_overlay()
        self.update()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        wid = int(self.winId())
        self.active_window_probe.set_self_window_id(wid)
        if self.x11.available:
            self.x11.apply_overlay_hints(wid)
            self.x11._last_rects_sig = None
            self._update_click_mask()
        elif self.session.os_name == "windows":
            assert_windows_topmost(wid)

    def cleanup(self) -> None:
        """Stop timers, cancel downloads, flush config, and release all probes, IPC, hotkeys, audio, and overlays."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._update_cancel_event.set()
        self._timer.stop()
        self._flush_config_if_dirty(force=True)
        if self._settings_dialog is not None:
            dlg = self._settings_dialog
            self._settings_dialog = None
            try:
                dlg.close()
                dlg.deleteLater()
            except RuntimeError:
                pass
        if self._ball_overlay is not None:
            self._ball_overlay.cleanup()
        if self._treat_overlay is not None:
            self._treat_overlay.cleanup()
        if self._tray_menu is not None:
            _clear_menu(self._tray_menu)
            self._tray_menu.deleteLater()
            self._tray_menu = None
        if self._tray is not None:
            self._tray.hide()
            self._tray.deleteLater()
            self._tray = None
        if self._hotkey is not None:
            self._hotkey.close()
            self._hotkey = None
        self.sound_engine.cleanup()
        self.ipc_server.close()
        self.mpris_probe.close()
        self.active_window_probe.close()
        self.x11.close()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.cleanup()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Probes, IPC, Hotkey & Tick
    # ------------------------------------------------------------------

    def _handle_ipc_command(self, cmd: str) -> None:
        action = str(cmd or "").strip().lower()
        if not action:
            return
        if action == "settings":
            self._open_settings_dialog()
            return
        if action in ("show", "toggle_hide", "toggle", "hide_toggle"):
            cpos = QtGui.QCursor.pos()
            self.brain.set_cursor_pos(float(cpos.x()), float(cpos.y()), 0.033)
        self.brain.handle_ipc_command(action)

    def _update_desktop_probes(self, now: float, hidden_mode: bool = False) -> None:
        need_win_probe = self.active_window_probe.available and (
            self.config.auto_hide_fullscreen
            or (not hidden_mode and self.config.perch_on_windows)
        )
        wrect: Optional[WindowRect] = None
        if need_win_probe:
            wrect = self.active_window_probe.query()
            if wrect is not None and wrect.window_id:
                ball_wid = int(self._ball_overlay.winId()) if self._ball_overlay.isVisible() else 0
                treat_wid = int(self._treat_overlay.winId()) if self._treat_overlay.isVisible() else 0
                dlg_wid = (
                    int(self._settings_dialog.winId())
                    if self._settings_dialog is not None and self._settings_dialog.isVisible()
                    else 0
                )
                if wrect.window_id in (ball_wid, treat_wid, dlg_wid):
                    wrect = None

        if self.config.auto_hide_fullscreen and self.active_window_probe.available:
            self.brain.set_fullscreen_active(is_window_fullscreen(wrect, self.brain.bounds))
        else:
            self.brain.set_fullscreen_active(False)

        if not hidden_mode and self.config.perch_on_windows and self.active_window_probe.available:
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

        if not hidden_mode:
            if self.config.mpris_reactive and self.mpris_probe.available:
                playing, track_title = self.mpris_probe.query()
                self.brain.set_music_playing(playing, track_title)
            else:
                self.brain.set_music_playing(False, "")

            if now - self._last_hour_check >= 60.0:
                self._last_hour_check = now
                self.brain.set_local_hour()

        if self._hotkey is not None and self._hotkey.poll_triggered():
            cpos = QtGui.QCursor.pos()
            self.brain.set_cursor_pos(float(cpos.x()), float(cpos.y()), 0.033)
            self.brain.toggle_portal_hide()

        if self.ipc_server.available and (now - self._last_ipc_poll >= 0.08):
            self._last_ipc_poll = now
            for cmd in self.ipc_server.poll_commands():
                self._handle_ipc_command(cmd)

    def _on_tick(self) -> None:
        if self._cleaned_up:
            return
        now = time.monotonic()
        dt = now - self._last_tick
        self._last_tick = now

        if now - self._last_bounds_check > 1.5:
            self._last_bounds_check = now
            self.brain.update_bounds(self._query_screen_bounds())

        self._flush_config_if_dirty(force=False)
        was_hidden = self.brain.is_hidden

        if was_hidden:
            self._update_desktop_probes(now, hidden_mode=True)
            if not self.brain.is_hidden:
                dt_wake = min(dt, self._normal_tick_ms() / 1000.0)
                self._snapshot = self.brain.step(dt_wake)
                self._dispatch_sound_events(self._snapshot.sound_events)
                self._enter_visible_from_hidden()
                return
            self._snapshot = self.brain.step(dt)
            self._dispatch_sound_events(self._snapshot.sound_events)
            return

        if not self._dragging:
            cpos = QtGui.QCursor.pos()
            self.brain.set_cursor_pos(float(cpos.x()), float(cpos.y()), dt)
        self._update_desktop_probes(now, hidden_mode=False)

        if now - self._last_x11_raise > 3.0 and not self._menu_open and not self.brain.is_hidden:
            self._last_x11_raise = now
            if self.x11.available:
                self.x11.apply_overlay_hints(int(self.winId()))
            self.raise_()
            if self._ball_overlay.isVisible():
                self._ball_overlay.raise_()
            if self._treat_overlay.isVisible():
                self._treat_overlay.raise_()

        self._snapshot = self.brain.step(dt)
        self._dispatch_sound_events(self._snapshot.sound_events)
        if self._snapshot.is_hidden:
            self._enter_hidden_state()
            return

        self._sync_window_position()
        self._sync_ball_overlay()
        self._update_click_mask()

        # Adaptive idle/sleep cadence: halve repaint wakeups when gently breathing
        # without throttling responsive cursor head tracking.
        head_track_active = self.config.head_tracking and self.brain.state in (
            CatState.SIT_IDLE,
            CatState.PERCH_WINDOW,
        )
        low_motion = (
            self.brain.state in (
                CatState.SLEEP,
                CatState.SIT_IDLE,
                CatState.LIE_RELAXED,
                CatState.BACK_VIEW,
                CatState.PERCH_WINDOW,
            )
            and not head_track_active
            and self._snapshot.speech_text is None
            and not self._snapshot.particles
            and not self._snapshot.portal_active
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
        if self._cleaned_up or self._snapshot.is_hidden or self._paused:
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)

        snap = self._snapshot
        meta = self.library.get(snap.group, snap.frame_index)
        pm = self._get_pixmap(snap.group, meta.index, snap.facing_right)
        ax_local = snap.anchor_x - self._win_origin_x
        ay_local = snap.anchor_y - self._win_origin_y

        dx, dy, dw, dh = self._sprite_rect(
            meta,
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

        # 2. Glowing Hatsune-Miku cyan portal behind Miku when active
        if snap.portal_active and snap.portal_alpha > 0.01:
            px_local = snap.portal_x - self._win_origin_x
            py_local = snap.portal_y - self._win_origin_y
            p_scale = max(0.05, snap.portal_scale)
            p_alpha = max(0.0, min(1.0, snap.portal_alpha))
            if "portal" in self.library.groups:
                p_meta = self.library.get("portal", snap.portal_frame)
                p_pm = self._get_pixmap("portal", p_meta.index, False)
                pdx, pdy, pdw, pdh = self._sprite_rect(
                    p_meta,
                    anchor_x=px_local,
                    anchor_y=py_local,
                    facing_right=False,
                    scale=self.config.scale * p_scale,
                    center_anchor=True,
                )
            else:
                p_pm = None
                pdw = max(8, int(round(90.0 * self.config.scale * p_scale)))
                pdh = max(8, int(round(140.0 * self.config.scale * p_scale)))
                pdx = int(round(px_local - pdw * 0.5))
                pdy = int(round(py_local - pdh * 0.5))

            painter.save()
            painter.setOpacity(p_alpha)

            # Subtle Miku-teal (#39C5BB) radial halo & outer ring behind portal sprite
            halo_rx = max(6.0, pdw * 0.68)
            halo_ry = max(8.0, pdh * 0.60)
            painter.save()
            painter.translate(px_local, py_local)
            painter.scale(1.0, halo_ry / halo_rx)
            grad = QtGui.QRadialGradient(QtCore.QPointF(0.0, 0.0), halo_rx)
            grad.setColorAt(0.0, QtGui.QColor(150, 245, 238, 125))
            grad.setColorAt(0.55, QtGui.QColor(57, 197, 187, 90))
            grad.setColorAt(0.85, QtGui.QColor(57, 197, 187, 32))
            grad.setColorAt(1.0, QtGui.QColor(57, 197, 187, 0))
            painter.setBrush(QtGui.QBrush(grad))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QtCore.QPointF(0.0, 0.0), halo_rx, halo_rx)
            painter.restore()

            ring_pen = QtGui.QPen(QtGui.QColor(57, 197, 187, 130), max(1.2, 2.0 * self.config.scale))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(ring_pen)
            painter.drawEllipse(
                QtCore.QRectF(
                    px_local - pdw * 0.54,
                    py_local - pdh * 0.52,
                    pdw * 1.08,
                    pdh * 1.04,
                )
            )

            if p_pm is not None and not p_pm.isNull():
                painter.drawPixmap(QtCore.QRect(pdx, pdy, pdw, pdh), p_pm)
            painter.restore()

        # 3. Cat sprite frame (respects snap.cat_alpha during portal transitions)
        if snap.cat_alpha > 0.01:
            painter.save()
            painter.setOpacity(max(0.0, min(1.0, snap.cat_alpha)))
            painter.drawPixmap(QtCore.QRect(dx, dy, dw, dh), pm)
            painter.restore()

        # 4. Continuous red yarn ball prop on play frame 1
        if snap.extra_ball_offset is not None and "prop_ball" in self.library.groups:
            bmeta = self.library.get("prop_ball", 0)
            bpm = self._get_pixmap("prop_ball", bmeta.index, False)
            bw = max(8, int(round(bmeta.logical_width * self.config.scale)))
            bh = max(8, int(round(bmeta.logical_height * self.config.scale)))
            bx = int(round(ax_local + snap.extra_ball_offset[0] - bw * 0.5))
            by = int(round(ay_local + snap.extra_ball_offset[1] - bh * 0.5))
            painter.drawPixmap(QtCore.QRect(bx, by, bw, bh), bpm)

        # 5. Floating particles
        for p in snap.particles:
            px = p.x - self._win_origin_x
            py = p.y - self._win_origin_y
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

        # 6. Fleeting speech whisper pill
        if snap.speech_text and snap.speech_alpha > 0.02:
            sa = int(round(230 * snap.speech_alpha))
            painter.setFont(self._font_speech)
            tw = self._speech_fm.horizontalAdvance(snap.speech_text)
            th = self._speech_fm.height()
            pad_x = max(8, int(round(9 * self.config.scale)))
            pad_y = max(4, int(round(4 * self.config.scale)))
            bw = tw + pad_x * 2
            bh = th + pad_y * 2
            max_bx = max(4, self.width() - bw - 4)
            bx = max(4, min(max_bx, int(round(ax_local - bw * 0.5))))
            by = max(4, int(round(dy - bh - 6 * self.config.scale)))
            painter.setBrush(QtGui.QColor(18, 24, 38, sa))
            painter.setPen(QtGui.QPen(QtGui.QColor(57, 197, 187, sa), 1.3))
            painter.drawRoundedRect(bx, by, bw, bh, bh * 0.48, bh * 0.48)
            painter.setPen(QtGui.QColor(240, 248, 255, int(round(255 * snap.speech_alpha))))
            painter.drawText(QtCore.QRect(bx, by, bw, bh), Qt.AlignmentFlag.AlignCenter, snap.speech_text)

        # 7. Optional debug HUD
        if self.config.debug_hud:
            painter.setFont(self._font_debug)
            painter.setPen(QtGui.QColor(255, 255, 255, 210))
            painter.fillRect(4, 4, 210, 20, QtGui.QColor(15, 20, 32, 165))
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

        act_settings = menu.addAction("Settings & Preferences...")
        act_settings.triggered.connect(self._open_settings_dialog)
        menu.addSeparator()

        is_hidden = self.brain.is_hidden

        act_toss = menu.addAction("Toss Red Yarn Ball 🧶")
        act_toss.setEnabled(not is_hidden)
        act_toss.triggered.connect(lambda _=False: self.brain.toss_ball())

        act_treat = menu.addAction("Toss Fish Treat 🐟")
        act_treat.setEnabled(not is_hidden)
        act_treat.triggered.connect(lambda _=False: self.brain.toss_treat())

        act_call = menu.addAction(f"Call '{self.config.pet_name}!' ♪")
        act_call.setEnabled(not is_hidden)
        act_call.triggered.connect(self.brain.command_call_miku)

        act_jam = menu.addAction(f"Make {self.config.pet_name} Jam (39 ♪)")
        act_jam.setEnabled(not is_hidden)
        act_jam.triggered.connect(self.brain.command_miku_jam)

        act_play = menu.addAction("Play with Red Ball")
        act_play.setEnabled(not is_hidden)
        act_play.triggered.connect(self.brain.command_play)

        act_stretch = menu.addAction("Stretch")
        act_stretch.setEnabled(not is_hidden)
        act_stretch.triggered.connect(self.brain.command_stretch)

        act_sleep = menu.addAction("Sleep on Taskbar")
        act_sleep.setEnabled(not is_hidden)
        act_sleep.triggered.connect(self.brain.command_sleep_on_taskbar)

        act_chase = menu.addAction("Chase Mouse Cursor")
        act_chase.setEnabled(not is_hidden)
        act_chase.triggered.connect(self.brain.command_chase_cursor)

        act_walk = menu.addAction("Walk / Explore")
        act_walk.setEnabled(not is_hidden)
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
            ("Auto-Hide in Fullscreen", self.config.auto_hide_fullscreen, self._toggle_auto_hide_fullscreen),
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

        hidden_or_entering = self.brain.is_hidden or self.brain.state == CatState.PORTAL_ENTER
        if self._tray is not None or self._paused or hidden_or_entering or self._is_hotkey_bound():
            act_portal = menu.addAction("Show Miku (Portal)" if hidden_or_entering else "Hide in Portal")
            act_portal.triggered.connect(self._menu_toggle_portal_hide)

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
            if not self.brain.is_hidden:
                assert_windows_topmost(int(self.winId()))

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
        if reason == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_portal_hide(allow_without_tray=True)
        elif reason == QtWidgets.QSystemTrayIcon.ActivationReason.Context and self._tray_menu is not None:
            if not self._tray_menu.isVisible():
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
        if whisper and not self.brain.is_hidden and not self._paused:
            self.brain._set_speech(whisper, 2.6)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self.update()

    # ------------------------------------------------------------------
    # Quick config actions
    # ------------------------------------------------------------------

    def _set_roam_mode(self, mode: str) -> None:
        self.config.roam_mode = mode
        save_config(self.config)
        self._sync_settings_dialog()

    def _set_cursor_mode(self, mode: str) -> None:
        self.config.cursor_mode = mode
        save_config(self.config)
        self._sync_settings_dialog()

    def _set_scale(self, scale: float) -> None:
        self.config.scale = scale
        save_config(self.config)
        self._resize_widget_to_scale()
        self._ball_overlay.set_scale(scale)
        self._sync_window_position()
        self._sync_ball_overlay()
        self._update_click_mask()
        if not self.brain.is_hidden:
            self.update()
        self._sync_settings_dialog()

    def _toggle_perch_on_windows(self, checked: bool) -> None:
        self.config.perch_on_windows = bool(checked)
        save_config(self.config)
        if not self.config.perch_on_windows:
            self._last_wrect = None
            self._last_win_info = None
            self.brain.set_active_window(None)
        self._sync_settings_dialog()

    def _toggle_head_tracking(self, checked: bool) -> None:
        self.config.head_tracking = bool(checked)
        save_config(self.config)
        self._sync_settings_dialog()

    def _toggle_mpris_reactive(self, checked: bool) -> None:
        self.config.mpris_reactive = bool(checked)
        save_config(self.config)
        if not self.config.mpris_reactive:
            self.brain.set_music_playing(False, "")
        self._sync_settings_dialog()

    def _toggle_calm_mode(self, checked: bool) -> None:
        self.config.calm_mode = bool(checked)
        save_config(self.config)
        self._sync_settings_dialog()

    def _toggle_auto_hide_fullscreen(self, checked: bool) -> None:
        self.config.auto_hide_fullscreen = bool(checked)
        save_config(self.config)
        if not self.config.auto_hide_fullscreen and self.brain.hidden_by_fullscreen:
            was_hidden = self.brain.is_hidden
            self.brain.start_portal_show(target_cursor=False)
            if was_hidden and not self.brain.is_hidden:
                self._snapshot = self.brain._build_snapshot(consume_sounds=True)
                self._dispatch_sound_events(self._snapshot.sound_events)
                self._enter_visible_from_hidden()
        self._sync_settings_dialog()

    def _set_pomodoro_minutes(self, minutes: int) -> None:
        self.config.pomodoro_minutes = int(minutes)
        save_config(self.config)
        self.brain.reset_pomodoro()
        self._sync_settings_dialog()

    def _toggle_sound_enabled(self, checked: bool) -> None:
        self.config.sound_enabled = bool(checked)
        save_config(self.config)
        self.sound_engine.set_enabled(self.config.sound_enabled)
        self._sync_settings_dialog()

    def _set_sound_volume(self, volume: float) -> None:
        self.config.sound_volume = float(volume)
        save_config(self.config)
        self.sound_engine.set_volume(self.config.sound_volume)
        self._sync_settings_dialog()

    def _toggle_autostart(self, checked: bool) -> None:
        if checked:
            self._config_purged = False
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
        self._sync_settings_dialog()

    # ------------------------------------------------------------------
    # Auto-updater (daily check, SHA-256 download, apply & relaunch)
    # ------------------------------------------------------------------

    def _check_for_updates(self, _checked: bool = False) -> None:
        self._start_update_check(silent=False)

    def _start_update_check(self, silent: bool = False) -> None:
        if self._cleaned_up or self._update_check_in_flight or self._update_install_in_flight:
            return
        self._update_check_in_flight = True
        self._update_busy = True
        self._update_progress_pct = -1
        self._update_status_text = "Checking GitHub Releases for updates..."
        self._push_update_state_to_dialog()

        if not silent and not self.brain.is_hidden and not self._paused:
            self.brain._set_speech("checking updates...", 1.5)
            self._snapshot = self.brain._build_snapshot()
            self._last_render_sig = None
            self.update()

        arch = self._install_info.arch
        mode = self._install_info.mode

        def _worker() -> None:
            info = fetch_release_update_info(__version__, arch=arch, mode=mode, timeout=8.0)
            if self._cleaned_up:
                return
            try:
                self._update_info_signal.emit((info, bool(silent)))
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name="miku-update-info", daemon=True).start()

    @_qt_slot(object)
    def _on_update_info_result(self, payload: object) -> None:
        self._update_check_in_flight = False
        self._update_busy = False
        self._update_progress_pct = -1
        if self._cleaned_up:
            return

        info, silent = payload  # type: ignore[misc]
        title = f"{self.config.pet_name} — Updates"
        if info is None:
            self._update_status_text = "Could not check for updates right now (offline or rate-limited)."
            self._push_update_state_to_dialog()
            if not silent:
                self._show_notification(title, self._update_status_text, whisper="offline~?")
            return

        self.config.last_update_check_ts = time.time()
        save_config(self.config)
        self._latest_update_info = info

        if info.has_update:
            can_auto_apply = (
                self._install_info.writable
                and self._install_info.mode in ("appimage", "tarball", "winzip")
                and bool(info.asset_url)
                and bool(info.checksums_url)
            )
            if can_auto_apply:
                self._update_status_text = f"Update {info.tag} available ({info.asset_name}). Ready to install!"
            else:
                reason = self._install_info.reason or "Manual update required for this install mode."
                self._update_status_text = f"Update {info.tag} available! {reason}"
            self._push_update_state_to_dialog()

            if silent and self.config.auto_install_updates and can_auto_apply:
                self._start_update_install(silent=True)
                return

            if not silent or not self.config.auto_install_updates:
                self._show_notification(
                    title,
                    f"New version {info.tag} is available!\n{info.html_url}",
                    whisper=f"update {info.tag} ♪",
                )
        else:
            self._update_status_text = f"You are already on the latest version (v{__version__})."
            self._push_update_state_to_dialog()
            if not silent:
                self._show_notification(
                    title,
                    self._update_status_text,
                    whisper=f"up to date v{__version__}",
                )

    def _start_update_install(self, silent: bool = False) -> None:
        if self._cleaned_up or self._update_install_in_flight:
            return
        info = self._latest_update_info
        if info is None or not info.has_update:
            self._update_status_text = "No newer update available to install."
            self._push_update_state_to_dialog()
            return
        if not self._install_info.writable or self._install_info.mode not in ("appimage", "tarball", "winzip"):
            self._update_status_text = (
                self._install_info.reason or f"Auto-update is unavailable in {self._install_info.mode!r} mode."
            )
            self._push_update_state_to_dialog()
            return

        self._update_install_in_flight = True
        self._update_cancel_event.clear()
        self._update_busy = True
        self._update_progress_pct = 0
        self._update_status_text = f"Downloading {info.asset_name} & verifying SHA-256..."
        self._push_update_state_to_dialog()

        cancel_ev = self._update_cancel_event
        last_emit = {"pct": -1, "ts": 0.0}

        def _progress_cb(downloaded: int, total: int) -> None:
            if self._cleaned_up or cancel_ev.is_set():
                return
            now = time.monotonic()
            pct = int(min(100, (downloaded * 100) // total)) if total > 0 else -1
            if pct == last_emit["pct"] and (now - last_emit["ts"]) < 0.15:
                return
            if (now - last_emit["ts"]) < 0.06 and pct not in (0, 100):
                return
            last_emit["pct"] = pct
            last_emit["ts"] = now
            try:
                self._update_progress_signal.emit(pct)
            except RuntimeError:
                pass

        install_info = self._install_info

        def _worker() -> None:
            dl_dir = Path(tempfile.mkdtemp(prefix="miku-upd-"))
            applied = False
            relaunch_argv: list[str] = []
            msg = "Update failed."
            try:
                ok, dl_path, dl_msg = download_and_verify_update(
                    info,
                    dl_dir,
                    progress_cb=_progress_cb,
                    cancel_flag=cancel_ev,
                    timeout=60.0,
                )
                if self._cleaned_up or cancel_ev.is_set():
                    return
                if not ok or dl_path is None:
                    msg = dl_msg or "Download failed."
                else:
                    try:
                        self._update_progress_signal.emit(100)
                    except RuntimeError:
                        pass
                    applied, relaunch_argv, msg = apply_update_and_prepare_relaunch(dl_path, install_info)
            except Exception as exc:
                applied = False
                relaunch_argv = []
                msg = f"Update failed: {exc}"
            finally:
                shutil.rmtree(dl_dir, ignore_errors=True)

            if self._cleaned_up or cancel_ev.is_set():
                return
            try:
                self._update_done_signal.emit((applied, relaunch_argv, msg, bool(silent)))
            except RuntimeError:
                pass

        threading.Thread(target=_worker, name="miku-update-dl", daemon=True).start()

    @_qt_slot(int)
    def _on_update_download_progress(self, pct: int) -> None:
        if self._cleaned_up or not self._update_install_in_flight:
            return
        self._update_progress_pct = pct
        self._push_update_state_to_dialog()

    @_qt_slot(object)
    def _on_update_download_done(self, payload: object) -> None:
        applied, relaunch_argv, apply_msg, silent = payload  # type: ignore[misc]
        title = f"{self.config.pet_name} — Updates"

        if self._cleaned_up or self._update_cancel_event.is_set():
            self._update_install_in_flight = False
            self._update_busy = False
            self._update_progress_pct = -1
            return

        if not applied or not relaunch_argv:
            self._update_install_in_flight = False
            self._update_busy = False
            self._update_progress_pct = -1
            self._update_status_text = str(apply_msg)
            self._push_update_state_to_dialog()
            if not silent:
                self._show_notification(title, self._update_status_text, whisper="update failed")
            return

        self._update_progress_pct = 100
        self._update_status_text = "Applying verified update & restarting Miku..."
        self._push_update_state_to_dialog()

        # Full clean teardown of IPC socket, native grabs/displays, probes, and sound before spawning replacement
        self.cleanup()
        try:
            popen_kw: Dict[str, object] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "start_new_session": True,
                "env": clean_relaunch_env(),
            }
            if os.name == "nt":
                win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if win_flags:
                    popen_kw["creationflags"] = win_flags
                popen_kw["cwd"] = os.environ.get("TEMP") or os.environ.get("TMP") or str(Path.home())
            else:
                popen_kw["close_fds"] = True
            subprocess.Popen(list(relaunch_argv), **popen_kw)  # type: ignore[call-overload]
        except Exception as exc:
            print(f"Failed to relaunch Miku: {exc}", file=sys.stderr)
        QtWidgets.QApplication.quit()

    # ------------------------------------------------------------------
    # Portal hide / show & quit
    # ------------------------------------------------------------------

    def _menu_toggle_portal_hide(self, _checked: bool = False) -> None:
        self._toggle_portal_hide(allow_without_tray=False)

    def _toggle_portal_hide(self, allow_without_tray: bool = False) -> None:
        hidden_or_entering = self.brain.is_hidden or self.brain.state == CatState.PORTAL_ENTER
        if not allow_without_tray and not hidden_or_entering:
            if self._tray is None and not self._is_hotkey_bound():
                return

        was_hidden = self.brain.is_hidden
        if was_hidden or self.brain.state != CatState.PORTAL_ENTER:
            cpos = QtGui.QCursor.pos()
            self.brain.set_cursor_pos(float(cpos.x()), float(cpos.y()), 0.033)
        self.brain.toggle_portal_hide()

        if was_hidden and not self.brain.is_hidden:
            self._snapshot = self.brain._build_snapshot(consume_sounds=True)
            self._dispatch_sound_events(self._snapshot.sound_events)
            self._enter_visible_from_hidden()
        elif not was_hidden and self.brain.is_hidden:
            self._snapshot = self.brain._build_snapshot(consume_sounds=True)
            self._dispatch_sound_events(self._snapshot.sound_events)
            self._enter_hidden_state()

    def _toggle_pause(self, _checked: bool = False) -> None:
        """Compatibility alias toggling portal hide/show."""
        self._toggle_portal_hide(allow_without_tray=False)

    def _quit_app(self, _checked: bool = False) -> None:
        self.cleanup()
        QtWidgets.QApplication.quit()


def run_qt_app(
    library: SpriteLibrary,
    config: PetConfig,
    initial_commands: Sequence[str] = (),
) -> int:
    app = QtWidgets.QApplication(sys.argv)
    if os.name == "nt" and hasattr(app, "setStyle"):
        app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(f"{config.pet_name} — Desktop Cat")

    pet = CatOverlayWidget(library, config, initial_commands=initial_commands)
    app.aboutToQuit.connect(pet.cleanup)

    signal.signal(signal.SIGINT, lambda *_: app.quit())
    sig_timer = QtCore.QTimer(pet)
    sig_timer.start(250)
    sig_timer.timeout.connect(lambda: None)

    if not pet._snapshot.is_hidden:
        pet.show()
    return app.exec()
