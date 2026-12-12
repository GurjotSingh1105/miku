"""PySide6 / PyQt6 sidebar-navigated Settings & Preferences dialog for Miku Desktop Pet."""

from __future__ import annotations

import copy
from dataclasses import is_dataclass, replace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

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
from .config import POMODORO_INTERVALS, PetConfig, save_config
from .platform_linux import (
    InstallInfo,
    ReleaseUpdateInfo,
    cleanup_user_data,
    detect_install_mode,
    detect_linux_session,
    find_tray_icon_path,
    format_cleanup_summary,
    get_hotkey_setup_info,
    set_autostart,
)

Qt = QtCore.Qt

__all__ = ["MikuSettingsDialog", "QT_BINDING"]

_POMODORO_LABELS: Dict[int, str] = {
    0: "Off",
    25: "25 min",
    45: "45 min",
}

_REAL_QT = (
    isinstance(getattr(QtWidgets, "QCheckBox", None), type)
    and str(getattr(getattr(QtWidgets, "QCheckBox", None), "__module__", "")).startswith(
        ("PySide6", "PyQt6")
    )
)

_DIALOG_STYLESHEET_TEMPLATE = """
#MikuSettingsDialog {
    background-color: #12151E;
    color: #EDF1F7;
    font-size: 13px;
}
#SidebarNav {
    background-color: #0C0F16;
    border-right: 1px solid #1E2433;
}
#HeaderAvatar {
    background-color: #151A25;
    border: 1px solid #2A3346;
    border-radius: 12px;
}
#MikuHeaderTitle {
    color: #F6F8FC;
    font-size: 15px;
    font-weight: 700;
}
#MikuHeaderSub {
    color: #8490A6;
    font-size: 11px;
}
#VersionBadge {
    background-color: #12292B;
    color: #4CE0D5;
    border: 1px solid #255D5B;
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
}
#TelemetryPill {
    background-color: #141923;
    color: #9CA7BC;
    border: 1px solid #22293B;
    border-radius: 8px;
    padding: 5px 8px;
    font-size: 11px;
    font-weight: 600;
}
QPushButton#NavButton {
    background-color: transparent;
    color: #8E98AC;
    border: 1px solid transparent;
    border-left: 3px solid transparent;
    border-radius: 8px;
    padding: 8px 11px;
    font-size: 12.5px;
    font-weight: 600;
    text-align: left;
}
QPushButton#NavButton:hover {
    color: #E7ECF5;
    background-color: rgba(255, 255, 255, 0.045);
}
QPushButton#NavButton:checked {
    background-color: #17202D;
    color: #FFFFFF;
    border: 1px solid #263245;
    border-left: 3px solid #39C5BB;
}
QTabWidget::pane {
    border: none;
    background-color: transparent;
    margin: 0px;
    padding: 0px;
}
QScrollArea, #TabViewport, #TabContent {
    background-color: transparent;
}
QScrollBar:vertical {
    background-color: transparent;
    width: 7px;
    margin: 6px 1px 6px 1px;
}
QScrollBar::handle:vertical {
    background-color: #293142;
    min-height: 28px;
    border-radius: 3px;
}
QScrollBar::handle:vertical:hover {
    background-color: #39C5BB;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    height: 0px;
    background: none;
}
#PageTitle {
    color: #F4F7FC;
    font-size: 17px;
    font-weight: 700;
}
#PageSubtitle {
    color: #7E899F;
    font-size: 12px;
}
#CardFrame {
    background-color: #171B26;
    border: 1px solid #22283A;
    border-radius: 11px;
}
#MilestoneCard {
    background-color: #161C26;
    border: 1px solid #223B3F;
    border-radius: 11px;
}
#DangerCard {
    background-color: #181922;
    border: 1px solid #3A252E;
    border-radius: 11px;
}
#CardDivider {
    background-color: #212737;
    max-height: 1px;
    min-height: 1px;
}
#ConfirmBox {
    background-color: #121720;
    border: 1px solid #2D7E78;
    border-radius: 9px;
}
#ConfirmBoxDanger {
    background-color: #1F151B;
    border: 1px solid #8A4050;
    border-radius: 9px;
}
#SectionTitle {
    color: #B4C0D4;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.4px;
}
#DangerSectionTitle {
    color: #F098AA;
    font-size: 12px;
    font-weight: 700;
}
#FieldLabel {
    color: #E7ECF5;
    font-size: 13px;
    font-weight: 600;
}
#HintLabel {
    color: #8490A5;
    font-size: 11.5px;
}
#ReadoutLabel {
    color: #4AD7CD;
    font-weight: 700;
}
#ReadoutPill {
    background-color: #10141C;
    color: #4FE0D6;
    border: 1px solid #253042;
    border-radius: 7px;
    padding: 3px 9px;
    font-size: 12px;
    font-weight: 700;
}
#KeycapChip {
    background-color: #10141D;
    color: #DDE5F2;
    border: 1px solid #2E374B;
    border-bottom: 2px solid #252C3D;
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}
#KeycapPlus {
    color: #6B758A;
    font-size: 11px;
    font-weight: 700;
}
#TotalPetsValue {
    color: #46D4C9;
    font-size: 15px;
    font-weight: 700;
}
#StatusNeutral {
    color: #8E97A8;
    font-size: 12px;
}
#StatusSuccess {
    color: #4AD7CD;
    font-size: 12px;
    font-weight: 600;
}
#StatusError {
    color: #F48398;
    font-size: 12px;
    font-weight: 600;
}
#BadgeActive {
    background-color: #143636;
    color: #6CE4DB;
    border: 1px solid #2F9B93;
    border-radius: 10px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 700;
}
#BadgeWarn {
    background-color: #342027;
    color: #F59AA9;
    border: 1px solid #7C3D4E;
    border-radius: 10px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 700;
}
#BadgeNeutral {
    background-color: #1C212D;
    color: #9FA8BA;
    border: 1px solid #2E3547;
    border-radius: 10px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 700;
}
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {
    background-color: #10131A;
    color: #EDF1F7;
    border: 1px solid #293040;
    border-radius: 8px;
    padding: 6px 10px;
    selection-background-color: #39C5BB;
    selection-color: #0E1318;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {
    border: 1px solid #39C5BB;
}
QSpinBox#FpsSpin {
    padding: 4px 8px;
    font-weight: 700;
}
QComboBox {
    padding-right: 28px;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border: none;
    border-left: 1px solid #222836;
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
}
{{CHEVRON_CSS}}
QComboBox QAbstractItemView {
    background-color: #161A24;
    color: #ECEFF4;
    border: 1px solid #2E3446;
    border-radius: 8px;
    padding: 4px;
    outline: 0px;
    selection-background-color: #213C3F;
    selection-color: #FFFFFF;
}
QCheckBox {
    color: #E2E7F0;
    spacing: 10px;
    padding: 3px 0px;
}
QCheckBox::indicator {
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1px solid #3A4050;
    background-color: #12141A;
}
QCheckBox::indicator:hover {
    border-color: #39C5BB;
}
QCheckBox::indicator:checked {
    background-color: #39C5BB;
    border: 1px solid #44D0C6;
    {{CHECK_CSS}}
}
QSlider::groove:horizontal {
    background-color: #242A39;
    height: 5px;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background-color: #39C5BB;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background-color: #F4F7FA;
    border: 2px solid #39C5BB;
    width: 14px;
    height: 14px;
    margin: -5px 0px;
    border-radius: 8px;
}
QSlider::handle:horizontal:hover {
    background-color: #FFFFFF;
    border-color: #5CE4DA;
}
QProgressBar {
    background-color: #10141C;
    color: #DCE3ED;
    border: 1px solid #242B3A;
    border-radius: 3px;
    text-align: center;
    font-size: 11px;
    font-weight: 600;
}
QProgressBar::chunk {
    background-color: #39C5BB;
    border-radius: 2px;
}
QPushButton {
    background-color: #1E2432;
    color: #E8EDF4;
    border: 1px solid #2E3648;
    border-radius: 8px;
    padding: 6px 13px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #272F40;
    border-color: #414B62;
}
QPushButton:pressed {
    background-color: #171B25;
}
QPushButton:disabled {
    background-color: #161A23;
    color: #5E677A;
    border-color: #212633;
}
QPushButton#StepperBtn {
    background-color: #1A202C;
    color: #DCE2EC;
    border: 1px solid #2C3344;
    border-radius: 7px;
    padding: 0px;
    font-size: 14px;
    font-weight: 700;
}
QPushButton#StepperBtn:hover {
    background-color: #232A39;
    border-color: #39C5BB;
    color: #FFFFFF;
}
QPushButton#PresetChip {
    background-color: #141923;
    color: #9BA6BC;
    border: 1px solid #272E3E;
    border-radius: 7px;
    padding: 4px 9px;
    font-size: 11.5px;
    font-weight: 600;
}
QPushButton#PresetChip:hover {
    color: #EBF1F9;
    border-color: #39C5BB;
}
QPushButton#PresetChip:checked {
    background-color: #163336;
    color: #5CE4DA;
    border: 1px solid #39C5BB;
}
QPushButton#AccentButton {
    background-color: #39C5BB;
    color: #0D1418;
    border: 1px solid #4AD6CC;
    font-weight: 700;
}
QPushButton#AccentButton:hover {
    background-color: #48D6CC;
}
QPushButton#AccentButton:pressed {
    background-color: #2CB0A6;
}
QPushButton#AccentButton:disabled {
    background-color: #1A272A;
    color: #5A7476;
    border-color: #243538;
}
QPushButton#DangerButton {
    background-color: #2C1E25;
    color: #F6B2BF;
    border: 1px solid #633442;
    font-weight: 600;
}
QPushButton#DangerButton:hover {
    background-color: #3E2631;
    border-color: #D4657F;
    color: #FFE0E6;
}
QPushButton#DangerButton:pressed {
    background-color: #23171D;
}
QPushButton#DangerButton:disabled {
    background-color: #1A171D;
    color: #695760;
    border-color: #2C2228;
}
"""


if _REAL_QT:
    class _MikuToggleSwitch(QtWidgets.QCheckBox):
        """Modern pill toggle switch backed by QCheckBox state & signals."""

        def __init__(self, text: str = "", parent: Optional[QtWidgets.QWidget] = None) -> None:
            super().__init__(text, parent)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFixedSize(40, 22)

        def sizeHint(self) -> QtCore.QSize:
            return QtCore.QSize(40, 22)

        def hitButton(self, pos: QtCore.QPoint) -> bool:
            return self.rect().contains(pos)

        def paintEvent(self, event: QtGui.QPaintEvent) -> None:
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            checked = self.isChecked()
            enabled = self.isEnabled()
            hovered = self.underMouse()

            w, h = float(self.width()), float(self.height())
            track_rect = QtCore.QRectF(1.0, 1.0, w - 2.0, h - 2.0)
            r = track_rect.height() * 0.5

            if not enabled:
                track_col = QtGui.QColor("#1A202B")
                border_col = QtGui.QColor("#252D3D")
                knob_col = QtGui.QColor("#5C6678")
            elif checked:
                track_col = QtGui.QColor("#43D2C8" if hovered else "#39C5BB")
                border_col = QtGui.QColor("#5DE4DA")
                knob_col = QtGui.QColor("#0D1418")
            else:
                track_col = QtGui.QColor("#1D2332" if hovered else "#161B27")
                border_col = QtGui.QColor("#39C5BB" if hovered else "#313A4E")
                knob_col = QtGui.QColor("#C8D2E3")

            p.setBrush(track_col)
            p.setPen(QtGui.QPen(border_col, 1.2))
            p.drawRoundedRect(track_rect, r, r)

            knob_d = h - 8.0
            knob_x = (w - knob_d - 4.0) if checked else 4.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(knob_col)
            p.drawEllipse(QtCore.QRectF(knob_x, 4.0, knob_d, knob_d))
            p.end()

    def _make_nav_icon(kind: str, active: bool = False) -> QtGui.QIcon:
        pm = QtGui.QPixmap(16, 16)
        pm.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        col = QtGui.QColor("#4CE0D5" if active else "#8E98AC")
        p.setPen(QtGui.QPen(col, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "general":
            p.drawLine(2, 4, 14, 4)
            p.drawLine(2, 8, 14, 8)
            p.drawLine(2, 12, 14, 12)
            p.setBrush(col)
            p.drawEllipse(QtCore.QPointF(5.5, 4.0), 1.6, 1.6)
            p.drawEllipse(QtCore.QPointF(10.5, 8.0), 1.6, 1.6)
            p.drawEllipse(QtCore.QPointF(6.5, 12.0), 1.6, 1.6)
        elif kind == "behavior":
            p.drawEllipse(QtCore.QRectF(4.0, 7.2, 8.0, 5.8))
            p.setBrush(col)
            for cx, cy in ((3.2, 5.2), (6.0, 3.6), (10.0, 3.6), (12.8, 5.2)):
                p.drawEllipse(QtCore.QPointF(cx, cy), 1.1, 1.3)
        elif kind == "sound":
            p.drawRoundedRect(QtCore.QRectF(2.5, 5.5, 3.5, 5.0), 1.0, 1.0)
            p.drawLine(6, 5, 10, 2.5)
            p.drawLine(10, 2.5, 10, 13.5)
            p.drawLine(6, 11, 10, 13.5)
            p.drawArc(QtCore.QRectF(9.5, 4.0, 4.5, 8.0), -60 * 16, 120 * 16)
        elif kind == "hotkeys":
            p.drawRoundedRect(QtCore.QRectF(2.0, 3.0, 12.0, 10.0), 2.5, 2.5)
            p.drawLine(5, 7, 7, 8.5)
            p.drawLine(7, 8.5, 5, 10)
            p.drawLine(8.5, 10, 11, 10)
        else:
            p.drawLine(8, 2.5, 8, 10.5)
            p.drawLine(5.5, 8.0, 8, 10.5)
            p.drawLine(10.5, 8.0, 8, 10.5)
            p.drawLine(3, 13, 13, 13)
        p.end()
        return QtGui.QIcon(pm)
else:
    _MikuToggleSwitch = QtWidgets.QCheckBox  # type: ignore[misc, assignment]

    def _make_nav_icon(kind: str, active: bool = False) -> Optional[QtGui.QIcon]:
        return None


def _build_stylesheet() -> str:
    icon_path = find_tray_icon_path()
    check_css = ""
    chevron_css = ""
    if icon_path is not None:
        assets_dir = icon_path.parent
        chk_p = assets_dir / "ui_check.png"
        chv_p = assets_dir / "ui_chevron_down.png"
        if chk_p.is_file():
            chk_url = str(chk_p).replace("\\", "/")
            check_css = f'image: url("{chk_url}");'
        if chv_p.is_file():
            chv_url = str(chv_p).replace("\\", "/")
            chevron_css = (
                f'QComboBox::down-arrow {{ image: url("{chv_url}"); width: 12px; height: 12px; }}'
            )
    return (
        _DIALOG_STYLESHEET_TEMPLATE
        .replace("{{CHECK_CSS}}", check_css)
        .replace("{{CHEVRON_CSS}}", chevron_css)
    )


def _clone_config(config: PetConfig) -> PetConfig:
    if is_dataclass(config):
        cfg = replace(config)
    else:
        cfg = copy.copy(config)
    if hasattr(cfg, "clamp"):
        cfg.clamp()
    return cfg


def _build_dark_palette() -> QtGui.QPalette:
    pal = QtGui.QPalette()
    pal.setColor(QtGui.QPalette.ColorRole.Window, QtGui.QColor("#12151E"))
    pal.setColor(QtGui.QPalette.ColorRole.WindowText, QtGui.QColor("#EDF1F7"))
    pal.setColor(QtGui.QPalette.ColorRole.Base, QtGui.QColor("#10131A"))
    pal.setColor(QtGui.QPalette.ColorRole.AlternateBase, QtGui.QColor("#171B26"))
    pal.setColor(QtGui.QPalette.ColorRole.ToolTipBase, QtGui.QColor("#171B26"))
    pal.setColor(QtGui.QPalette.ColorRole.ToolTipText, QtGui.QColor("#EDF1F7"))
    pal.setColor(QtGui.QPalette.ColorRole.Text, QtGui.QColor("#EDF1F7"))
    pal.setColor(QtGui.QPalette.ColorRole.Button, QtGui.QColor("#1E2432"))
    pal.setColor(QtGui.QPalette.ColorRole.ButtonText, QtGui.QColor("#EDF1F7"))
    pal.setColor(QtGui.QPalette.ColorRole.BrightText, QtGui.QColor("#FFFFFF"))
    pal.setColor(QtGui.QPalette.ColorRole.Highlight, QtGui.QColor("#39C5BB"))
    pal.setColor(QtGui.QPalette.ColorRole.HighlightedText, QtGui.QColor("#0D1418"))
    accent_role = getattr(QtGui.QPalette.ColorRole, "Accent", None)
    if accent_role is not None:
        pal.setColor(accent_role, QtGui.QColor("#39C5BB"))
    return pal


class MikuSettingsDialog(QtWidgets.QDialog):
    """Modern left-sidebar Settings & Preferences dialog."""

    def __init__(
        self,
        config: PetConfig,
        *,
        on_config_changed: Callable[[PetConfig, bool], None],
        on_toggle_autostart: Callable[[bool], bool],
        on_test_sound: Callable[[str], None],
        on_rebind_hotkey: Callable[[str], Tuple[bool, str]],
        on_setup_wayland_hotkey: Callable[[str], Tuple[bool, str]],
        on_check_updates: Callable[[], None],
        on_install_update: Callable[[], None],
        on_reset_defaults: Optional[Callable[[], Tuple[bool, str]]] = None,
        on_cleanup_data: Optional[Callable[[], Tuple[bool, str]]] = None,
        on_quit_app: Optional[Callable[[], None]] = None,
        parent: Optional[QtWidgets.QWidget] = None,
    ) -> None:
        super().__init__(parent)
        flags = (
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowFlags(flags)
        if parent is not None and not parent.windowIcon().isNull():
            self.setWindowIcon(parent.windowIcon())

        self._config: PetConfig = _clone_config(config)
        self._on_config_changed = on_config_changed
        self._on_toggle_autostart = on_toggle_autostart
        self._on_test_sound = on_test_sound
        self._on_rebind_hotkey = on_rebind_hotkey
        self._on_setup_wayland_hotkey = on_setup_wayland_hotkey
        self._on_check_updates = on_check_updates
        self._on_install_update = on_install_update
        self._on_reset_defaults = on_reset_defaults
        self._on_cleanup_data = on_cleanup_data
        self._on_quit_app = on_quit_app

        self._syncing: bool = False
        self._install_info: InstallInfo = detect_install_mode()
        self._update_info: Optional[ReleaseUpdateInfo] = None
        self._update_busy: bool = False
        self._pending_maintenance_action: Optional[str] = None
        self._bool_checks: List[Tuple[str, QtWidgets.QCheckBox]] = []
        self._combos: List[Tuple[str, QtWidgets.QComboBox]] = []
        self._nav_buttons: List[QtWidgets.QPushButton] = []
        self._nav_kinds: Tuple[str, ...] = ("general", "behavior", "sound", "hotkeys", "updates")
        self._fps_chips: List[Tuple[int, QtWidgets.QPushButton]] = []
        self._keycap_layout: Optional[QtWidgets.QHBoxLayout] = None

        self.setObjectName("MikuSettingsDialog")
        self.setPalette(_build_dark_palette())
        self.setStyleSheet(_build_stylesheet())
        self.setMinimumSize(620, 500)
        self.resize(690, 545)

        self._build_ui()
        self.sync_state(
            self._config,
            total_pets=self._config.total_pets,
            autostart_enabled=False,
            install_info=self._install_info,
            hotkey_status="",
            gnome_ext_active=None,
        )

    # ------------------------------------------------------------------
    # UI construction helpers
    # ------------------------------------------------------------------

    def _make_card(
        self, object_name: str = "CardFrame"
    ) -> Tuple[QtWidgets.QFrame, QtWidgets.QVBoxLayout]:
        frame = QtWidgets.QFrame()
        frame.setObjectName(object_name)
        lay = QtWidgets.QVBoxLayout(frame)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(10)
        return frame, lay

    def _make_page_header(self, title: str, subtitle: str) -> QtWidgets.QWidget:
        box = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(box)
        lay.setContentsMargins(2, 0, 2, 4)
        lay.setSpacing(2)
        t = QtWidgets.QLabel(title)
        t.setObjectName("PageTitle")
        s = QtWidgets.QLabel(subtitle)
        s.setObjectName("PageSubtitle")
        lay.addWidget(t)
        lay.addWidget(s)
        return box

    def _make_section_title(self, text: str) -> QtWidgets.QLabel:
        lbl = QtWidgets.QLabel(text.upper())
        lbl.setObjectName("SectionTitle")
        return lbl

    def _make_field_label(self, text: str) -> QtWidgets.QLabel:
        lbl = QtWidgets.QLabel(text)
        lbl.setObjectName("FieldLabel")
        return lbl

    def _make_hint_label(self, text: str) -> QtWidgets.QLabel:
        lbl = QtWidgets.QLabel(text)
        lbl.setObjectName("HintLabel")
        lbl.setWordWrap(True)
        return lbl

    def _make_button(
        self,
        text: str,
        slot: Callable[[], None],
        *,
        accent: bool = False,
        danger: bool = False,
    ) -> QtWidgets.QPushButton:
        btn = QtWidgets.QPushButton(text)
        btn.setAutoDefault(False)
        btn.setDefault(False)
        if hasattr(btn, "setCursor"):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if accent:
            btn.setObjectName("AccentButton")
        elif danger:
            btn.setObjectName("DangerButton")
        btn.clicked.connect(lambda _checked=False: slot())
        return btn

    def _make_divider(self) -> QtWidgets.QFrame:
        line = QtWidgets.QFrame()
        line.setObjectName("CardDivider")
        return line

    @staticmethod
    def _repolish_widget(widget: QtWidgets.QWidget, object_name: str) -> None:
        widget.setObjectName(object_name)
        style = widget.style()
        if style is not None:
            style.unpolish(widget)
            style.polish(widget)

    def _make_switch(
        self,
        field_name: str,
        *,
        layout_or_fps: bool = False,
        on_toggled: Optional[Callable[[bool], None]] = None,
    ) -> QtWidgets.QCheckBox:
        chk: QtWidgets.QCheckBox = _MikuToggleSwitch("")
        if hasattr(chk, "setCursor"):
            chk.setCursor(Qt.CursorShape.PointingHandCursor)
        if on_toggled is not None:
            chk.toggled.connect(on_toggled)
        else:
            chk.toggled.connect(
                lambda checked, fn=field_name, lof=layout_or_fps: self._on_bool_toggled(
                    fn, checked, lof
                )
            )
            self._bool_checks.append((field_name, chk))
        return chk

    def _make_toggle_row(
        self,
        title: str,
        hint: str,
        field_name: str,
        *,
        layout_or_fps: bool = False,
        on_toggled: Optional[Callable[[bool], None]] = None,
    ) -> Tuple[QtWidgets.QHBoxLayout, QtWidgets.QCheckBox]:
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(12)
        text_col = QtWidgets.QVBoxLayout()
        text_col.setSpacing(1)
        text_col.addWidget(self._make_field_label(title))
        if hint:
            text_col.addWidget(self._make_hint_label(hint))
        chk = self._make_switch(
            field_name, layout_or_fps=layout_or_fps, on_toggled=on_toggled
        )
        row.addLayout(text_col, 1)
        row.addWidget(chk)
        return row, chk

    def _make_combo(
        self,
        items: Sequence[Tuple[str, Any]],
        field_name: str,
    ) -> QtWidgets.QComboBox:
        combo = QtWidgets.QComboBox()
        for label, val in items:
            combo.addItem(label, val)
        combo.currentIndexChanged.connect(
            lambda _idx, fn=field_name, cb=combo: self._on_combo_changed(fn, cb)
        )
        self._combos.append((field_name, combo))
        return combo

    def _wrap_tab(self, content: QtWidgets.QWidget) -> QtWidgets.QScrollArea:
        content.setObjectName("TabContent")
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.viewport().setObjectName("TabViewport")
        scroll.setWidget(content)
        return scroll

    def _select_tab(self, index: int) -> None:
        if hasattr(self._tabs, "setCurrentIndex"):
            self._tabs.setCurrentIndex(index)
        self._sync_nav_selection(index)

    def _on_tab_index_changed(self, index: int) -> None:
        self._sync_nav_selection(index)

    def _sync_nav_selection(self, index: int) -> None:
        for i, btn in enumerate(self._nav_buttons):
            active = i == index
            if hasattr(btn, "setChecked"):
                btn.setChecked(active)
            if _REAL_QT and i < len(self._nav_kinds) and hasattr(btn, "setIcon"):
                ico = _make_nav_icon(self._nav_kinds[i], active=active)
                if ico is not None:
                    btn.setIcon(ico)

    def _step_fps(self, delta: int) -> None:
        cur = int(self._fps_spin.value())
        self._fps_spin.setValue(max(15, min(60, cur + delta)))

    def _sync_fps_chips(self, fps: int) -> None:
        for val, chip in self._fps_chips:
            if hasattr(chip, "setChecked"):
                chip.setChecked(val == fps)

    def _update_keycaps(self, spec: str) -> None:
        if self._keycap_layout is None or not _REAL_QT:
            return
        while self._keycap_layout.count():
            item = self._keycap_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        parts = [p.strip() for p in (spec or "").split("+") if p.strip()]
        if not parts:
            parts = ["None"]
        for i, part in enumerate(parts):
            if i > 0:
                plus = QtWidgets.QLabel("+")
                plus.setObjectName("KeycapPlus")
                self._keycap_layout.addWidget(plus)
            chip = QtWidgets.QLabel(part)
            chip.setObjectName("KeycapChip")
            self._keycap_layout.addWidget(chip)
        self._keycap_layout.addStretch(1)

    # ------------------------------------------------------------------
    # Layout assembly
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Left navigation rail
        sidebar = QtWidgets.QFrame()
        sidebar.setObjectName("SidebarNav")
        if hasattr(sidebar, "setFixedWidth"):
            sidebar.setFixedWidth(198)
        s_lay = QtWidgets.QVBoxLayout(sidebar)
        s_lay.setContentsMargins(14, 16, 14, 14)
        s_lay.setSpacing(14)

        hero_col = QtWidgets.QVBoxLayout()
        hero_col.setSpacing(8)

        hero_top = QtWidgets.QHBoxLayout()
        hero_top.setSpacing(10)
        avatar_lbl = QtWidgets.QLabel()
        avatar_lbl.setObjectName("HeaderAvatar")
        if hasattr(avatar_lbl, "setFixedSize"):
            avatar_lbl.setFixedSize(46, 46)
        avatar_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_path = find_tray_icon_path()
        if icon_path is not None and hasattr(avatar_lbl, "setPixmap"):
            try:
                pm = QtGui.QPixmap(str(icon_path))
                if not pm.isNull() and hasattr(pm, "scaled"):
                    tmode = getattr(
                        QtCore.Qt.TransformationMode,
                        "SmoothTransformation",
                        getattr(QtCore.Qt.TransformationMode, "FastTransformation", None),
                    )
                    if tmode is not None:
                        pm = pm.scaled(38, 38, Qt.AspectRatioMode.KeepAspectRatio, tmode)
                avatar_lbl.setPixmap(pm)
            except Exception:
                pass
        hero_top.addWidget(avatar_lbl)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        self._header_title = QtWidgets.QLabel("")
        self._header_title.setObjectName("MikuHeaderTitle")
        self._header_sub = QtWidgets.QLabel("Desktop Companion")
        self._header_sub.setObjectName("MikuHeaderSub")
        title_col.addWidget(self._header_title)
        title_col.addWidget(self._header_sub)
        hero_top.addLayout(title_col, 1)
        hero_col.addLayout(hero_top)

        badges_row = QtWidgets.QHBoxLayout()
        badges_row.setSpacing(6)
        self._version_badge = QtWidgets.QLabel(f"v{__version__}")
        self._version_badge.setObjectName("VersionBadge")
        self._streak_badge = QtWidgets.QLabel("1d · 0 treats")
        self._streak_badge.setObjectName("TelemetryPill")
        badges_row.addWidget(self._version_badge)
        badges_row.addWidget(self._streak_badge, 1)
        hero_col.addLayout(badges_row)
        s_lay.addLayout(hero_col)
        s_lay.addWidget(self._make_divider())

        tab_specs = (
            ("General", self._build_tab_general()),
            ("Behavior", self._build_tab_behavior()),
            ("Sound & Music", self._build_tab_sound()),
            ("Hotkeys & Portal", self._build_tab_hotkeys()),
            ("Updates & About", self._build_tab_updates()),
        )

        self._tabs = QtWidgets.QTabWidget()
        nav_group = QtWidgets.QVBoxLayout()
        nav_group.setSpacing(4)
        for idx, (raw_title, page_widget) in enumerate(tab_specs):
            self._tabs.addTab(self._wrap_tab(page_widget), raw_title)
            nav_btn = QtWidgets.QPushButton(raw_title.replace("&", "&&"))
            nav_btn.setObjectName("NavButton")
            nav_btn.setAutoDefault(False)
            nav_btn.setDefault(False)
            if hasattr(nav_btn, "setCheckable"):
                nav_btn.setCheckable(True)
            if hasattr(nav_btn, "setChecked"):
                nav_btn.setChecked(idx == 0)
            if hasattr(nav_btn, "setCursor"):
                nav_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if _REAL_QT and idx < len(self._nav_kinds) and hasattr(nav_btn, "setIcon"):
                ico = _make_nav_icon(self._nav_kinds[idx], active=(idx == 0))
                if ico is not None:
                    nav_btn.setIcon(ico)
                    nav_btn.setIconSize(QtCore.QSize(16, 16))
            nav_btn.clicked.connect(lambda _checked=False, i=idx: self._select_tab(i))
            self._nav_buttons.append(nav_btn)
            nav_group.addWidget(nav_btn)

        s_lay.addLayout(nav_group)
        s_lay.addStretch(1)

        tab_bar = self._tabs.tabBar() if hasattr(self._tabs, "tabBar") else None
        if tab_bar is not None and hasattr(tab_bar, "hide"):
            tab_bar.hide()
        if hasattr(self._tabs, "currentChanged"):
            self._tabs.currentChanged.connect(self._on_tab_index_changed)

        outer.addWidget(sidebar)

        # Right content viewport + footer
        right = QtWidgets.QWidget()
        right_lay = QtWidgets.QVBoxLayout(right)
        right_lay.setContentsMargins(20, 16, 20, 14)
        right_lay.setSpacing(12)
        right_lay.addWidget(self._tabs, 1)

        footer = QtWidgets.QHBoxLayout()
        footer.setContentsMargins(2, 0, 2, 0)
        self._footer_status = self._make_hint_label("Changes save automatically.")
        self._close_btn = self._make_button("Done", self.accept)
        footer.addWidget(self._footer_status, 1)
        footer.addWidget(self._close_btn)
        right_lay.addLayout(footer)
        outer.addWidget(right, 1)

    def _build_tab_general(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 4)
        lay.setSpacing(12)
        lay.addWidget(self._make_page_header("General", "Name, display scale, refresh rate, and startup"))

        card, c_lay = self._make_card()
        c_lay.addWidget(self._make_section_title("Appearance & Startup"))

        form = QtWidgets.QGridLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(12)
        form.setColumnStretch(1, 1)

        form.addWidget(self._make_field_label("Pet Name"), 0, 0)
        name_row = QtWidgets.QHBoxLayout()
        name_row.setSpacing(8)
        self._name_edit = QtWidgets.QLineEdit()
        self._name_edit.setMaxLength(24)
        self._name_edit.setPlaceholderText("Miku")
        self._name_edit.editingFinished.connect(self._apply_pet_name)
        self._name_edit.returnPressed.connect(self._apply_pet_name)
        self._name_apply_btn = self._make_button("Save", self._apply_pet_name)
        name_row.addWidget(self._name_edit, 1)
        name_row.addWidget(self._name_apply_btn)
        form.addLayout(name_row, 0, 1)

        form.addWidget(self._make_field_label("Display Scale"), 1, 0)
        size_row = QtWidgets.QHBoxLayout()
        size_row.setSpacing(10)
        self._size_slider = QtWidgets.QSlider(Qt.Orientation.Horizontal)
        self._size_slider.setRange(60, 220)
        self._size_slider.setSingleStep(5)
        self._size_slider.setPageStep(10)
        self._size_slider.valueChanged.connect(self._on_size_changed)
        self._size_readout = QtWidgets.QLabel("1.00x")
        self._size_readout.setObjectName("ReadoutPill")
        self._size_readout.setMinimumWidth(54)
        self._size_readout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        size_row.addWidget(self._size_slider, 1)
        size_row.addWidget(self._size_readout)
        form.addLayout(size_row, 1, 1)

        form.addWidget(self._make_field_label("Animation FPS"), 2, 0)
        self._fps_spin = QtWidgets.QSpinBox()
        self._fps_spin.setObjectName("FpsSpin")
        self._fps_spin.setRange(15, 60)
        self._fps_spin.setSuffix(" fps")
        self._fps_spin.setMaximumWidth(78)
        if hasattr(self._fps_spin, "setAlignment"):
            self._fps_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        abstract_sb = getattr(QtWidgets, "QAbstractSpinBox", None)
        no_btns = getattr(getattr(abstract_sb, "ButtonSymbols", None), "NoButtons", None)
        if no_btns is not None and hasattr(self._fps_spin, "setButtonSymbols"):
            self._fps_spin.setButtonSymbols(no_btns)
        self._fps_spin.valueChanged.connect(self._on_fps_changed)

        self._fps_dec_btn = self._make_button("-", lambda: self._step_fps(-5))
        self._fps_dec_btn.setObjectName("StepperBtn")
        if hasattr(self._fps_dec_btn, "setFixedSize"):
            self._fps_dec_btn.setFixedSize(26, 26)
        self._fps_inc_btn = self._make_button("+", lambda: self._step_fps(5))
        self._fps_inc_btn.setObjectName("StepperBtn")
        if hasattr(self._fps_inc_btn, "setFixedSize"):
            self._fps_inc_btn.setFixedSize(26, 26)

        fps_row = QtWidgets.QHBoxLayout()
        fps_row.setSpacing(6)
        fps_row.addWidget(self._fps_dec_btn)
        fps_row.addWidget(self._fps_spin)
        fps_row.addWidget(self._fps_inc_btn)
        if hasattr(fps_row, "addSpacing"):
            fps_row.addSpacing(6)
        for preset in (24, 30, 45, 60):
            chip = self._make_button(f"{preset}", lambda p=preset: self._fps_spin.setValue(p))
            chip.setObjectName("PresetChip")
            if hasattr(chip, "setCheckable"):
                chip.setCheckable(True)
            self._fps_chips.append((preset, chip))
            fps_row.addWidget(chip)
        fps_row.addStretch(1)
        form.addLayout(fps_row, 2, 1)

        c_lay.addLayout(form)
        c_lay.addWidget(self._make_divider())

        auto_row, self._autostart_chk = self._make_toggle_row(
            "Launch on Login",
            "Start Miku automatically when your desktop session begins.",
            "",
            on_toggled=self._on_autostart_toggled,
        )
        c_lay.addLayout(auto_row)
        c_lay.addWidget(self._make_divider())

        hud_row, self._debug_hud_chk = self._make_toggle_row(
            "Debug State Overlay",
            "Show live AI state name and pixel coordinates above Miku.",
            "debug_hud",
        )
        c_lay.addLayout(hud_row)
        lay.addWidget(card)

        m_card, m_lay = self._make_card("MilestoneCard")
        m_top = QtWidgets.QHBoxLayout()
        m_top.addWidget(self._make_section_title("Pet Milestones"))
        m_top.addStretch(1)
        self._total_pets_label = QtWidgets.QLabel("Total Pets: 0")
        self._total_pets_label.setObjectName("TotalPetsValue")
        m_top.addWidget(self._total_pets_label)
        m_lay.addLayout(m_top)

        self._milestone_9_label = self._make_hint_label("Next Miku~ (9th pet): 0 / 9")
        self._milestone_9_bar = QtWidgets.QProgressBar()
        self._milestone_9_bar.setRange(0, 9)
        self._milestone_9_bar.setFormat("%v / %m")
        if hasattr(self._milestone_9_bar, "setTextVisible"):
            self._milestone_9_bar.setTextVisible(False)
        if hasattr(self._milestone_9_bar, "setFixedHeight"):
            self._milestone_9_bar.setFixedHeight(6)
        m_lay.addWidget(self._milestone_9_label)
        m_lay.addWidget(self._milestone_9_bar)

        self._milestone_39_label = self._make_hint_label("Next Miku! 39 (39th pet): 0 / 39")
        self._milestone_39_bar = QtWidgets.QProgressBar()
        self._milestone_39_bar.setRange(0, 39)
        self._milestone_39_bar.setFormat("%v / %m")
        if hasattr(self._milestone_39_bar, "setTextVisible"):
            self._milestone_39_bar.setTextVisible(False)
        if hasattr(self._milestone_39_bar, "setFixedHeight"):
            self._milestone_39_bar.setFixedHeight(6)
        m_lay.addWidget(self._milestone_39_label)
        m_lay.addWidget(self._milestone_39_bar)

        lay.addWidget(m_card)
        lay.addStretch(1)
        return page

    def _build_tab_behavior(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 4)
        lay.setSpacing(12)
        lay.addWidget(self._make_page_header("Behavior", "Roaming zones, cursor physics, and autonomous habits"))

        move_card, mv_lay = self._make_card()
        mv_lay.addWidget(self._make_section_title("Movement && Interaction"))

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)

        grid.addWidget(self._make_field_label("Roam Area"), 0, 0)
        self._roam_combo = self._make_combo(
            [("Full Screen + Taskbar", "fullscreen"), ("Taskbar Only", "taskbar")],
            "roam_mode",
        )
        grid.addWidget(self._roam_combo, 0, 1)

        grid.addWidget(self._make_field_label("Mouse Cursor"), 1, 0)
        self._cursor_combo = self._make_combo(
            [("Playful", "playful"), ("Always Chase", "chase"), ("Ignore", "ignore")],
            "cursor_mode",
        )
        grid.addWidget(self._cursor_combo, 1, 1)

        grid.addWidget(self._make_field_label("Pomodoro Stretch"), 2, 0)
        pomo_items = [(_POMODORO_LABELS.get(m, f"{m} min"), m) for m in POMODORO_INTERVALS]
        self._pomodoro_combo = self._make_combo(pomo_items, "pomodoro_minutes")
        grid.addWidget(self._pomodoro_combo, 2, 1)

        mv_lay.addLayout(grid)
        lay.addWidget(move_card)

        beh_card, b_lay = self._make_card()
        b_lay.addWidget(self._make_section_title("Desktop Presence"))
        row_specs = [
            ("Head Tracks Cursor", "Turn her head naturally toward nearby mouse movement.", "head_tracking", False),
            ("Perch on Active Windows", "Hop onto top edges of focused desktop windows.", "perch_on_windows", False),
            ("Calm Mode", "Prefer cozy lounging and naps over high-energy zoomies.", "calm_mode", False),
            ("AFK Auto-Sleep", "Curl up for a nap after 5 minutes of desktop inactivity.", "afk_sleep_enabled", False),
            ("Soft Paw Shadow", "Render a subtle grounded shadow under Miku on desktops.", "ground_shadow_enabled", True),
            ("Auto-Hide in Fullscreen", "Temporarily slip into a portal when games or videos go fullscreen.", "auto_hide_fullscreen", False),
        ]
        built_checks: List[QtWidgets.QCheckBox] = []
        for idx, (title, hint, field_name, lof) in enumerate(row_specs):
            if idx > 0:
                b_lay.addWidget(self._make_divider())
            r_lay, chk = self._make_toggle_row(title, hint, field_name, layout_or_fps=lof)
            b_lay.addLayout(r_lay)
            built_checks.append(chk)
        (
            self._head_track_chk,
            self._perch_chk,
            self._calm_chk,
            self._afk_sleep_chk,
            self._ground_shadow_chk,
            self._fullscreen_hide_chk,
        ) = built_checks

        lay.addWidget(beh_card)
        lay.addStretch(1)
        return page

    def _build_tab_sound(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 4)
        lay.setSpacing(12)
        lay.addWidget(self._make_page_header("Sound & Music", "Synthesized vocal chirps, volume, and player sync"))

        snd_card, s_lay = self._make_card()
        s_lay.addWidget(self._make_section_title("Sound Effects"))
        snd_row, self._sound_enabled_chk = self._make_toggle_row(
            "Cat & Portal Audio",
            "Play lightweight procedural meows, purrs, chimes, and portal sounds.",
            "sound_enabled",
        )
        s_lay.addLayout(snd_row)
        s_lay.addWidget(self._make_divider())

        vol_row = QtWidgets.QHBoxLayout()
        vol_row.setSpacing(10)
        vol_row.addWidget(self._make_field_label("Master Volume"))
        self._volume_slider = QtWidgets.QSlider(Qt.Orientation.Horizontal)
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setSingleStep(1)
        self._volume_slider.setPageStep(5)
        self._volume_slider.valueChanged.connect(self._on_volume_changed)
        self._volume_label = QtWidgets.QLabel("35%")
        self._volume_label.setObjectName("ReadoutPill")
        self._volume_label.setMinimumWidth(48)
        self._volume_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vol_row.addWidget(self._volume_slider, 1)
        vol_row.addWidget(self._volume_label)
        s_lay.addLayout(vol_row)

        s_lay.addWidget(self._make_divider())

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(8)
        self._test_meow_btn = self._make_button(
            "Test Meow", lambda: self._on_test_sound("meow")
        )
        self._test_39_btn = self._make_button(
            "Test 39 Chime", lambda: self._on_test_sound("miku39")
        )
        self._test_portal_btn = self._make_button(
            "Test Portal", lambda: self._on_test_sound("portal_out")
        )
        btn_row.addWidget(self._test_meow_btn)
        btn_row.addWidget(self._test_39_btn)
        btn_row.addWidget(self._test_portal_btn)
        btn_row.addStretch(1)
        s_lay.addLayout(btn_row)
        lay.addWidget(snd_card)

        mpris_card, mp_lay = self._make_card()
        mp_lay.addWidget(self._make_section_title("Music Reactivity"))
        mpris_row, self._mpris_chk = self._make_toggle_row(
            "Music Reactive Notes (MPRIS)",
            "Float teal musical notes while media playback is active on Linux.",
            "mpris_reactive",
        )
        mp_lay.addLayout(mpris_row)
        lay.addWidget(mpris_card)
        lay.addStretch(1)
        return page

    def _build_tab_hotkeys(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 4)
        lay.setSpacing(12)
        lay.addWidget(self._make_page_header("Hotkeys & Portal", "Portal transitions and global hide/show keybind"))

        portal_card, p_lay = self._make_card()
        p_lay.addWidget(self._make_section_title("Portal Transitions"))
        p_anim_row, self._portal_anim_chk = self._make_toggle_row(
            "Portal Leap Animation",
            "Play the swirling Miku-teal vortex sequence when hiding or appearing.",
            "portal_animation",
        )
        p_lay.addLayout(p_anim_row)
        p_lay.addWidget(self._make_divider())

        p_hop_row, self._portal_hop_chk = self._make_toggle_row(
            "Multi-Monitor Portal Hop",
            "Step through a portal instead of walking long distances across displays.",
            "portal_monitor_hop",
        )
        p_lay.addLayout(p_hop_row)
        p_lay.addWidget(self._make_divider())

        p_cur_row, self._spawn_cursor_chk = self._make_toggle_row(
            "Emerge Near Cursor",
            "Open the return portal close to your active mouse position on unhide.",
            "spawn_near_cursor_on_unhide",
        )
        p_lay.addLayout(p_cur_row)
        lay.addWidget(portal_card)

        hk_card, h_lay = self._make_card()
        h_lay.addWidget(self._make_section_title("Hide / Unhide Shortcut"))

        if _REAL_QT:
            self._keycap_layout = QtWidgets.QHBoxLayout()
            self._keycap_layout.setSpacing(5)
            h_lay.addLayout(self._keycap_layout)

        hk_row = QtWidgets.QHBoxLayout()
        hk_row.setSpacing(8)
        hk_row.addWidget(self._make_field_label("Shortcut"))
        self._hotkey_edit = QtWidgets.QLineEdit()
        self._hotkey_edit.setMaxLength(40)
        self._hotkey_edit.setPlaceholderText("Ctrl+Alt+M")
        self._hotkey_edit.returnPressed.connect(self._on_apply_hotkey_clicked)
        self._hotkey_edit.textChanged.connect(self._on_hotkey_text_changed)
        self._apply_hotkey_btn = self._make_button(
            "Apply", self._on_apply_hotkey_clicked, accent=True
        )
        hk_row.addWidget(self._hotkey_edit, 1)
        hk_row.addWidget(self._apply_hotkey_btn)
        h_lay.addLayout(hk_row)

        self._hotkey_status_label = self._make_hint_label("")
        h_lay.addWidget(self._hotkey_status_label)

        self._wayland_info_label = self._make_hint_label("")
        h_lay.addWidget(self._wayland_info_label)

        self._snippet_box = QtWidgets.QPlainTextEdit()
        self._snippet_box.setReadOnly(True)
        self._snippet_box.setMaximumHeight(64)
        self._snippet_box.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.WidgetWidth)
        self._snippet_box.setFont(
            QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont)
        )
        h_lay.addWidget(self._snippet_box)

        de_row = QtWidgets.QHBoxLayout()
        de_row.setSpacing(8)
        self._copy_snippet_btn = self._make_button(
            "Copy Command", self._on_copy_snippet_clicked
        )
        self._bind_de_btn = self._make_button(
            "Auto-Bind DE Shortcut", self._on_setup_de_shortcut_clicked
        )
        de_row.addWidget(self._copy_snippet_btn)
        de_row.addWidget(self._bind_de_btn)
        de_row.addStretch(1)
        h_lay.addLayout(de_row)

        lay.addWidget(hk_card)
        lay.addStretch(1)
        return page

    def _build_tab_updates(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 4)
        lay.setSpacing(12)
        lay.addWidget(self._make_page_header("Updates & About", "Runtime diagnostics, verified releases, and reset tools"))

        about_card, a_lay = self._make_card()
        a_lay.addWidget(self._make_section_title("Environment"))

        ver_row = QtWidgets.QHBoxLayout()
        ver_row.addWidget(self._make_field_label("Version"))
        ver_row.addStretch(1)
        self._version_label = QtWidgets.QLabel(f"v{__version__}")
        self._version_label.setObjectName("ReadoutLabel")
        ver_row.addWidget(self._version_label)
        a_lay.addLayout(ver_row)

        inst_row = QtWidgets.QHBoxLayout()
        inst_row.addWidget(self._make_field_label("Install Mode"))
        inst_row.addStretch(1)
        self._install_label = QtWidgets.QLabel("")
        self._install_label.setObjectName("HintLabel")
        inst_row.addWidget(self._install_label)
        a_lay.addLayout(inst_row)

        self._install_reason_label = self._make_hint_label("")
        self._install_reason_label.setVisible(False)
        a_lay.addWidget(self._install_reason_label)

        ext_row = QtWidgets.QHBoxLayout()
        ext_row.addWidget(self._make_field_label("GNOME Extension"))
        ext_row.addStretch(1)
        self._gnome_badge = QtWidgets.QLabel("Not Detected")
        self._gnome_badge.setObjectName("BadgeNeutral")
        ext_row.addWidget(self._gnome_badge)
        a_lay.addLayout(ext_row)
        lay.addWidget(about_card)

        upd_card, u_lay = self._make_card()
        u_lay.addWidget(self._make_section_title("Updates (SHA-256 Verified)"))

        chk_row, self._auto_check_chk = self._make_toggle_row(
            "Check Daily on Launch",
            "Check GitHub Releases once per day for verified updates.",
            "auto_check_updates",
        )
        u_lay.addLayout(chk_row)
        u_lay.addWidget(self._make_divider())

        inst_auto_row, self._auto_install_chk = self._make_toggle_row(
            "Auto-Install Verified Updates",
            "Applies to writable Windows zip, AppImage, and Linux tarball installs.",
            "auto_install_updates",
        )
        u_lay.addLayout(inst_auto_row)
        u_lay.addWidget(self._make_divider())

        self._update_status_label = self._make_hint_label(
            "Ready to check GitHub Releases for updates."
        )
        u_lay.addWidget(self._update_status_label)

        self._update_progress_bar = QtWidgets.QProgressBar()
        self._update_progress_bar.setRange(0, 100)
        self._update_progress_bar.setValue(0)
        self._update_progress_bar.setVisible(False)
        if hasattr(self._update_progress_bar, "setFixedHeight"):
            self._update_progress_bar.setFixedHeight(7)
        u_lay.addWidget(self._update_progress_bar)

        upd_btns = QtWidgets.QHBoxLayout()
        upd_btns.setSpacing(8)
        self._check_updates_btn = self._make_button(
            "Check for Updates", lambda: self._on_check_updates()
        )
        self._install_update_btn = self._make_button(
            "Update && Restart", lambda: self._on_install_update(), accent=True
        )
        self._install_update_btn.setEnabled(False)
        upd_btns.addWidget(self._check_updates_btn)
        upd_btns.addWidget(self._install_update_btn)
        upd_btns.addStretch(1)
        u_lay.addLayout(upd_btns)

        lay.addWidget(upd_card)

        clean_card, cl_lay = self._make_card("DangerCard")
        danger_title = QtWidgets.QLabel("RESET & UNINSTALL CLEANUP")
        danger_title.setObjectName("DangerSectionTitle")
        cl_lay.addWidget(danger_title)

        reset_row = QtWidgets.QHBoxLayout()
        reset_row.setSpacing(12)
        reset_info = QtWidgets.QVBoxLayout()
        reset_info.setSpacing(2)
        reset_info.addWidget(self._make_field_label("Reset to Factory Defaults"))
        reset_info.addWidget(
            self._make_hint_label(
                "Restore default name, scale, behavior, sound, and hotkey preferences."
            )
        )
        self._reset_defaults_btn = self._make_button(
            "Reset Defaults", lambda: self._request_maintenance_confirm("reset")
        )
        reset_row.addLayout(reset_info, 1)
        reset_row.addWidget(self._reset_defaults_btn)
        cl_lay.addLayout(reset_row)

        cl_lay.addWidget(self._make_divider())

        cleanup_row = QtWidgets.QHBoxLayout()
        cleanup_row.setSpacing(12)
        cleanup_info = QtWidgets.QVBoxLayout()
        cleanup_info.setSpacing(2)
        cleanup_info.addWidget(self._make_field_label("Remove Autostart && Config"))
        self._cleanup_hint_label = self._make_hint_label(
            "Delete %APPDATA%\\linux-cat-pet and Startup Registry entries before uninstalling."
            if detect_linux_session().os_name == "windows"
            else "Delete ~/.config/linux-cat-pet, autostart entries, app launcher shortcut, and GNOME hotkey before uninstalling."
        )
        cleanup_info.addWidget(self._cleanup_hint_label)
        self._cleanup_data_btn = self._make_button(
            "Clean User Data",
            lambda: self._request_maintenance_confirm("cleanup"),
            danger=True,
        )
        cleanup_row.addLayout(cleanup_info, 1)
        cleanup_row.addWidget(self._cleanup_data_btn)
        cl_lay.addLayout(cleanup_row)

        self._confirm_box = QtWidgets.QFrame()
        self._confirm_box.setObjectName("ConfirmBox")
        self._confirm_box.setVisible(False)
        cb_lay = QtWidgets.QVBoxLayout(self._confirm_box)
        cb_lay.setContentsMargins(12, 10, 12, 10)
        cb_lay.setSpacing(8)
        self._confirm_msg_label = self._make_hint_label("")
        cb_lay.addWidget(self._confirm_msg_label)

        cb_btns = QtWidgets.QHBoxLayout()
        cb_btns.setSpacing(8)
        self._confirm_reset_btn = self._make_button(
            "Confirm Reset", self._execute_maintenance_action, accent=True
        )
        self._confirm_cleanup_btn = self._make_button(
            "Confirm Remove Data", self._execute_maintenance_action, danger=True
        )
        self._confirm_cancel_btn = self._make_button(
            "Cancel", self._cancel_maintenance_confirm
        )
        cb_btns.addStretch(1)
        cb_btns.addWidget(self._confirm_cancel_btn)
        cb_btns.addWidget(self._confirm_reset_btn)
        cb_btns.addWidget(self._confirm_cleanup_btn)
        cb_lay.addLayout(cb_btns)
        cl_lay.addWidget(self._confirm_box)

        maint_row = QtWidgets.QHBoxLayout()
        maint_row.setSpacing(8)
        self._maintenance_status_label = self._make_hint_label("")
        self._maintenance_status_label.setVisible(False)
        self._quit_after_cleanup_btn = self._make_button(
            "Quit Miku", self._on_quit_after_cleanup_clicked
        )
        self._quit_after_cleanup_btn.setVisible(False)
        maint_row.addWidget(self._maintenance_status_label, 1)
        maint_row.addWidget(self._quit_after_cleanup_btn)
        cl_lay.addLayout(maint_row)

        lay.addWidget(clean_card)
        lay.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # Public synchronization API
    # ------------------------------------------------------------------

    def sync_state(
        self,
        config: PetConfig,
        *,
        total_pets: int,
        autostart_enabled: bool,
        install_info: InstallInfo,
        hotkey_status: str = "",
        gnome_ext_active: Optional[bool] = None,
    ) -> None:
        """Synchronize dialog widgets from external state without firing config signals."""
        cfg = _clone_config(config)
        pets = max(0, int(total_pets))
        cfg.total_pets = pets

        self._syncing = True
        try:
            self._config = cfg
            self._install_info = install_info

            self._update_title_and_header(cfg.pet_name)
            days = max(1, int(getattr(cfg, "days_together", 1)))
            treats = max(0, int(getattr(cfg, "treats_fed", 0)))
            self._streak_badge.setText(f"{days}d · {treats} treats")
            self._name_edit.setText(cfg.pet_name)

            scale_pct = max(60, min(220, int(round(cfg.scale * 100.0))))
            self._size_slider.setValue(scale_pct)
            self._size_readout.setText(f"{scale_pct / 100.0:.2f}x")

            fps_val = max(15, min(60, int(cfg.fps)))
            self._fps_spin.setValue(fps_val)
            self._sync_fps_chips(fps_val)
            self._autostart_chk.setChecked(bool(autostart_enabled))

            vol_pct = max(0, min(100, int(round(cfg.sound_volume * 100.0))))
            self._volume_slider.setValue(vol_pct)
            self._volume_label.setText(f"{vol_pct}%")

            self._hotkey_edit.setText(cfg.hide_hotkey)
            self._update_keycaps(cfg.hide_hotkey)

            for field_name, chk in self._bool_checks:
                chk.setChecked(bool(getattr(cfg, field_name)))

            for field_name, combo in self._combos:
                target_val = getattr(cfg, field_name)
                idx = combo.findData(target_val)
                if idx >= 0:
                    combo.setCurrentIndex(idx)

            self._update_milestone_card(pets)
            self._refresh_hotkey_helper(cfg.hide_hotkey)

            if hotkey_status:
                self._set_hotkey_status(hotkey_status, success=None)
            else:
                info = get_hotkey_setup_info(cfg.hide_hotkey)
                self._set_hotkey_status(str(info.get("instructions", "")), success=None)

            self._update_about_and_install(install_info, gnome_ext_active)
            self._refresh_update_buttons()
        finally:
            self._syncing = False

    def set_update_state(
        self,
        *,
        status_text: str,
        update_info: Optional[ReleaseUpdateInfo] = None,
        busy: bool = False,
        progress_pct: int = -1,
    ) -> None:
        """Update the auto-updater status, progress bar, and button availability."""
        self._update_info = update_info
        self._update_busy = bool(busy)
        self._update_status_label.setText(status_text or "")

        if progress_pct >= 0:
            pct = max(0, min(100, int(progress_pct)))
            self._update_progress_bar.setRange(0, 100)
            self._update_progress_bar.setValue(pct)
            self._update_progress_bar.setVisible(True)
        else:
            self._update_progress_bar.setVisible(False)

        self._refresh_update_buttons()

    # ------------------------------------------------------------------
    # Internal state helpers
    # ------------------------------------------------------------------

    def _emit_config_changed(self, layout_or_fps_changed: bool) -> None:
        self._config.clamp()
        self._on_config_changed(_clone_config(self._config), bool(layout_or_fps_changed))

    def _update_title_and_header(self, pet_name: str) -> None:
        self.setWindowTitle(f"{pet_name} — Settings")
        self._header_title.setText(pet_name)

    def _update_milestone_card(self, total_pets: int) -> None:
        pets = max(0, int(total_pets))
        self._total_pets_label.setText(f"Total Pets: {pets}")

        p9 = 0 if pets == 0 else ((pets % 9) or 9)
        rem9 = 9 if pets == 0 else (9 - (pets % 9)) % 9
        self._milestone_9_bar.setValue(p9)
        if pets > 0 and pets % 9 == 0:
            self._milestone_9_label.setText(f"Miku~ (9th pet) — {p9} / 9 · Celebration unlocked")
        else:
            self._milestone_9_label.setText(
                f"Next Miku~ (9th pet) — {p9} / 9 ({rem9} remaining)"
            )

        p39 = 0 if pets == 0 else ((pets % 39) or 39)
        rem39 = 39 if pets == 0 else (39 - (pets % 39)) % 39
        self._milestone_39_bar.setValue(p39)
        if pets > 0 and pets % 39 == 0:
            self._milestone_39_label.setText(
                f"Miku! 39 (39th pet) — {p39} / 39 · 39 Celebration unlocked"
            )
        else:
            self._milestone_39_label.setText(
                f"Next Miku! 39 (39th pet) — {p39} / 39 ({rem39} remaining)"
            )

    def _refresh_hotkey_helper(self, spec: str) -> None:
        self._update_keycaps(spec)
        info = get_hotkey_setup_info(spec)
        sess = str(info.get("session_type") or "desktop")
        comp = str(info.get("compositor") or "native")
        instructions = str(info.get("instructions") or "")
        if not info.get("valid", True) and info.get("error"):
            self._wayland_info_label.setText(
                f"Invalid hotkey: {info['error']}"
            )
            self._repolish_widget(self._wayland_info_label, "StatusError")
        elif detect_linux_session().os_name == "windows":
            self._wayland_info_label.setText(instructions)
            self._repolish_widget(self._wayland_info_label, "HintLabel")
        else:
            self._wayland_info_label.setText(
                f"Session: {sess} | Compositor: {comp} — {instructions}"
            )
            self._repolish_widget(self._wayland_info_label, "HintLabel")

        snippet = str(info.get("snippet") or info.get("command") or "")
        self._snippet_box.setPlainText(snippet)
        is_windows_sess = detect_linux_session().os_name == "windows"
        self._bind_de_btn.setEnabled(not is_windows_sess)
        self._bind_de_btn.setVisible(not is_windows_sess)

    def _set_hotkey_status(self, text: str, *, success: Optional[bool]) -> None:
        self._hotkey_status_label.setText(text)
        if success is True:
            self._repolish_widget(self._hotkey_status_label, "StatusSuccess")
        elif success is False:
            self._repolish_widget(self._hotkey_status_label, "StatusError")
        else:
            self._repolish_widget(self._hotkey_status_label, "StatusNeutral")

    def _update_about_and_install(
        self, install_info: InstallInfo, gnome_ext_active: Optional[bool]
    ) -> None:
        access = "Writable" if install_info.writable else "Read-only"
        self._install_label.setText(f"{install_info.mode} · {install_info.arch} · {access}")
        reason = (install_info.reason or "").strip()
        if reason:
            self._install_reason_label.setText(reason)
            self._install_reason_label.setVisible(True)
        else:
            self._install_reason_label.clear()
            self._install_reason_label.setVisible(False)

        session = detect_linux_session()
        is_win = session.os_name == "windows"
        self._cleanup_hint_label.setText(
            "Delete %APPDATA%\\linux-cat-pet and Startup Registry entries before uninstalling."
            if is_win
            else "Delete ~/.config/linux-cat-pet, autostart entries, app launcher shortcut, and GNOME hotkey before uninstalling."
        )
        if gnome_ext_active is True:
            badge_text = "Active"
            badge_obj = "BadgeActive"
        elif is_win:
            badge_text = "Windows (Not Needed)"
            badge_obj = "BadgeNeutral"
        elif session.session_type == "x11" or (
            session.os_name == "linux" and session.session_type != "wayland"
        ):
            badge_text = "X11 Session (Not Needed)"
            badge_obj = "BadgeNeutral"
        else:
            badge_text = "Not Detected"
            badge_obj = "BadgeWarn"
        self._gnome_badge.setText(badge_text)
        self._repolish_widget(self._gnome_badge, badge_obj)

    def _refresh_update_buttons(self) -> None:
        self._check_updates_btn.setEnabled(not self._update_busy)
        can_install = bool(
            (not self._update_busy)
            and (self._update_info is not None)
            and bool(self._update_info.has_update)
            and (self._install_info is not None)
            and bool(self._install_info.writable)
        )
        self._install_update_btn.setEnabled(can_install)

    # ------------------------------------------------------------------
    # Widget event slots
    # ------------------------------------------------------------------

    def _apply_pet_name(self) -> None:
        if self._syncing:
            return
        cleaned = (self._name_edit.text().strip() or "Miku")[:24]
        if self._name_edit.text() != cleaned:
            prev_sync = self._syncing
            self._syncing = True
            try:
                self._name_edit.setText(cleaned)
            finally:
                self._syncing = prev_sync
        if cleaned != self._config.pet_name:
            self._config.pet_name = cleaned
            self._update_title_and_header(cleaned)
            self._footer_status.setText(f"Updated pet name to '{cleaned}'.")
            self._emit_config_changed(False)

    def _on_size_changed(self, value: int) -> None:
        scale = round(max(60, min(220, int(value))) / 100.0, 2)
        self._size_readout.setText(f"{scale:.2f}x")
        if self._syncing:
            return
        if abs(scale - self._config.scale) >= 1e-4:
            self._config.scale = scale
            self._emit_config_changed(True)

    def _on_fps_changed(self, value: int) -> None:
        fps = max(15, min(60, int(value)))
        self._sync_fps_chips(fps)
        if self._syncing:
            return
        if fps != self._config.fps:
            self._config.fps = fps
            self._emit_config_changed(True)

    def _on_autostart_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        ok = bool(self._on_toggle_autostart(bool(checked)))
        if not ok:
            prev_sync = self._syncing
            self._syncing = True
            try:
                self._autostart_chk.setChecked(not bool(checked))
            finally:
                self._syncing = prev_sync
            self._footer_status.setText("Could not update autostart entry.")
            return
        self._footer_status.setText(
            "Launch on Login enabled." if checked else "Launch on Login disabled."
        )

    def _on_bool_toggled(self, field_name: str, checked: bool, layout_or_fps: bool) -> None:
        if self._syncing:
            return
        val = bool(checked)
        if getattr(self._config, field_name) != val:
            setattr(self._config, field_name, val)
            self._emit_config_changed(layout_or_fps)

    def _on_combo_changed(self, field_name: str, combo: QtWidgets.QComboBox) -> None:
        if self._syncing:
            return
        val = combo.currentData()
        if val is not None and getattr(self._config, field_name) != val:
            setattr(self._config, field_name, val)
            self._emit_config_changed(False)

    def _on_volume_changed(self, value: int) -> None:
        pct = max(0, min(100, int(value)))
        self._volume_label.setText(f"{pct}%")
        if self._syncing:
            return
        vol = round(pct / 100.0, 2)
        if abs(vol - self._config.sound_volume) >= 1e-4:
            self._config.sound_volume = vol
            self._emit_config_changed(False)

    def _on_hotkey_text_changed(self, text: str) -> None:
        if self._syncing:
            return
        self._refresh_hotkey_helper(text.strip())

    def _on_apply_hotkey_clicked(self) -> None:
        spec = self._hotkey_edit.text().strip()
        ok, msg = self._on_rebind_hotkey(spec)
        self._set_hotkey_status(msg or ("Hotkey updated." if ok else "Hotkey failed."), success=ok)
        if ok:
            info = get_hotkey_setup_info(spec)
            if info.get("valid", False):
                canonical = str(info["hotkey"])
                self._config.hide_hotkey = canonical
                prev_sync = self._syncing
                self._syncing = True
                try:
                    self._hotkey_edit.setText(canonical)
                finally:
                    self._syncing = prev_sync
        self._refresh_hotkey_helper(self._hotkey_edit.text().strip())

    def _on_copy_snippet_clicked(self) -> None:
        cb = QtWidgets.QApplication.clipboard()
        if cb is not None:
            cb.setText(self._snippet_box.toPlainText())
            self._set_hotkey_status("Copied command to clipboard.", success=True)
        else:
            self._set_hotkey_status("Clipboard unavailable.", success=False)

    def _on_setup_de_shortcut_clicked(self) -> None:
        spec = self._hotkey_edit.text().strip()
        ok, msg = self._on_setup_wayland_hotkey(spec)
        self._set_hotkey_status(
            msg or ("DE shortcut registered." if ok else "Manual setup required."),
            success=ok,
        )
        if ok:
            info = get_hotkey_setup_info(spec)
            if info.get("valid", False):
                self._config.hide_hotkey = str(info["hotkey"])
        self._refresh_hotkey_helper(spec)

    def _set_maintenance_status(
        self, text: str, *, success: Optional[bool], show_quit: bool = False
    ) -> None:
        self._maintenance_status_label.setText(text)
        if success is True:
            self._repolish_widget(self._maintenance_status_label, "StatusSuccess")
        elif success is False:
            self._repolish_widget(self._maintenance_status_label, "StatusError")
        else:
            self._repolish_widget(self._maintenance_status_label, "StatusNeutral")
        self._maintenance_status_label.setVisible(bool(text))
        self._quit_after_cleanup_btn.setVisible(bool(show_quit))

    def _request_maintenance_confirm(self, action: str) -> None:
        self._pending_maintenance_action = action
        is_cleanup = action == "cleanup"
        self._repolish_widget(
            self._confirm_box,
            "ConfirmBoxDanger" if is_cleanup else "ConfirmBox",
        )
        if is_cleanup:
            if detect_linux_session().os_name == "windows":
                self._confirm_msg_label.setText(
                    "Remove %APPDATA%\\linux-cat-pet, Windows Startup Registry entry, IPC state, and Start Menu shortcut? "
                    "Exit afterwards so nothing is left behind."
                )
            else:
                self._confirm_msg_label.setText(
                    "Remove ~/.config/linux-cat-pet, autostart entries, app launcher shortcut, and GNOME hotkey? "
                    "Exit without saving afterwards so nothing is left behind."
                )
        else:
            self._confirm_msg_label.setText(
                "Reset all settings (pet name, scale, FPS, behavior, sound, hotkey & counters) to factory defaults?"
            )
        self._confirm_reset_btn.setVisible(not is_cleanup)
        self._confirm_cleanup_btn.setVisible(is_cleanup)
        self._confirm_box.setVisible(True)
        self._quit_after_cleanup_btn.setVisible(False)

    def _cancel_maintenance_confirm(self) -> None:
        self._pending_maintenance_action = None
        self._confirm_box.setVisible(False)

    def _execute_maintenance_action(self) -> None:
        action = self._pending_maintenance_action
        self._pending_maintenance_action = None
        self._confirm_box.setVisible(False)
        if action == "reset":
            if self._on_reset_defaults is not None:
                ok, msg = self._on_reset_defaults()
            else:
                fresh = PetConfig()
                fresh.clamp()
                save_config(fresh)
                self._config = fresh
                self._emit_config_changed(True)
                self.sync_state(
                    fresh,
                    total_pets=fresh.total_pets,
                    autostart_enabled=self._autostart_chk.isChecked(),
                    install_info=self._install_info,
                    hotkey_status="",
                )
                ok, msg = True, "Restored all settings to factory defaults."
            self._set_maintenance_status(msg, success=ok, show_quit=False)
            self._footer_status.setText(msg)
        elif action == "cleanup":
            if self._on_cleanup_data is not None:
                ok, msg = self._on_cleanup_data()
            else:
                set_autostart(False)
                report = cleanup_user_data()
                ok = report.ok
                msg = format_cleanup_summary(report)
                self._syncing = True
                try:
                    self._autostart_chk.setChecked(False)
                finally:
                    self._syncing = False
            self._set_maintenance_status(
                msg,
                success=ok,
                show_quit=bool(ok and self._on_quit_app is not None),
            )
            self._footer_status.setText(msg)

    def _on_quit_after_cleanup_clicked(self) -> None:
        if self._on_quit_app is not None:
            self._on_quit_app()

    # ------------------------------------------------------------------
    # Dialog lifecycle overrides
    # ------------------------------------------------------------------

    def accept(self) -> None:
        if self.isVisible():
            self._apply_pet_name()
        super().accept()

    def reject(self) -> None:
        if self.isVisible():
            self._apply_pet_name()
        super().reject()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self.isVisible():
            self._apply_pet_name()
        super().closeEvent(event)
