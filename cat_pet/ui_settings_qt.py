"""PySide6 / PyQt6 tabbed settings dialog for Miku Desktop Pet."""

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

_DIALOG_STYLESHEET_TEMPLATE = """
#MikuSettingsDialog {
    background-color: #111317;
    color: #ECEFF4;
    font-size: 13px;
}
#HeaderAvatar {
    background-color: #191C23;
    border: 1px solid #272B36;
    border-radius: 10px;
}
#MikuHeaderTitle {
    color: #F4F6FA;
    font-size: 16px;
    font-weight: 700;
}
#MikuHeaderSub {
    color: #848D9E;
    font-size: 12px;
}
#VersionBadge {
    background-color: #191C23;
    color: #9CA5B7;
    border: 1px solid #292E3A;
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}
#NavTrack {
    background-color: #171920;
    border: 1px solid #242834;
    border-radius: 10px;
}
QPushButton#NavButton {
    background-color: transparent;
    color: #8992A3;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#NavButton:hover {
    color: #E4E8F0;
    background-color: rgba(255, 255, 255, 0.04);
}
QPushButton#NavButton:checked {
    background-color: #252935;
    color: #FFFFFF;
    border: 1px solid #353B4C;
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
    margin: 4px 1px 4px 1px;
}
QScrollBar::handle:vertical {
    background-color: #2B303E;
    min-height: 28px;
    border-radius: 3px;
}
QScrollBar::handle:vertical:hover {
    background-color: #41495E;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    height: 0px;
    background: none;
}
#CardFrame {
    background-color: #181A20;
    border: 1px solid #242833;
    border-radius: 12px;
}
#MilestoneCard {
    background-color: #181A20;
    border: 1px solid #243439;
    border-radius: 12px;
}
#DangerCard {
    background-color: #181A20;
    border: 1px solid #362730;
    border-radius: 12px;
}
#CardDivider {
    background-color: #232732;
    max-height: 1px;
    min-height: 1px;
}
#ConfirmBox {
    background-color: #13161C;
    border: 1px solid #2D7E78;
    border-radius: 9px;
}
#ConfirmBoxDanger {
    background-color: #1D151A;
    border: 1px solid #8A4050;
    border-radius: 9px;
}
#SectionTitle {
    color: #E8ECF2;
    font-size: 13px;
    font-weight: 700;
}
#DangerSectionTitle {
    color: #F098AA;
    font-size: 13px;
    font-weight: 700;
}
#FieldLabel {
    color: #DCE2EC;
    font-size: 13px;
    font-weight: 600;
}
#HintLabel {
    color: #8891A2;
    font-size: 12px;
}
#ReadoutLabel {
    color: #4AD7CD;
    font-weight: 700;
}
#ReadoutPill {
    background-color: #12141A;
    color: #52DCD2;
    border: 1px solid #282D3B;
    border-radius: 7px;
    padding: 3px 8px;
    font-size: 12px;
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
    background-color: #153636;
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
    background-color: #1D212B;
    color: #9FA8BA;
    border: 1px solid #2F3545;
    border-radius: 10px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 700;
}
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {
    background-color: #12141A;
    color: #EDF1F7;
    border: 1px solid #2A2E3B;
    border-radius: 8px;
    padding: 6px 10px;
    selection-background-color: #39C5BB;
    selection-color: #0E1318;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {
    border: 1px solid #39C5BB;
}
QSpinBox#FpsSpin {
    padding: 5px 8px;
    font-weight: 600;
}
QComboBox {
    padding-right: 28px;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border: none;
    border-left: 1px solid #242834;
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
}
{{CHEVRON_CSS}}
QComboBox QAbstractItemView {
    background-color: #161920;
    color: #ECEFF4;
    border: 1px solid #2E3443;
    border-radius: 8px;
    padding: 4px;
    outline: 0px;
    selection-background-color: #243C3E;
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
    background-color: #262B38;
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
    background-color: #12141A;
    color: #DCE3ED;
    border: 1px solid #252A36;
    border-radius: 4px;
    text-align: center;
    font-size: 11px;
    font-weight: 600;
}
QProgressBar::chunk {
    background-color: #39C5BB;
    border-radius: 3px;
}
QPushButton {
    background-color: #20242E;
    color: #E8EDF4;
    border: 1px solid #2F3544;
    border-radius: 8px;
    padding: 6px 13px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #282D3A;
    border-color: #41495E;
}
QPushButton:pressed {
    background-color: #191C24;
}
QPushButton:disabled {
    background-color: #171A22;
    color: #61697A;
    border-color: #222631;
}
QPushButton#StepperBtn {
    background-color: #1C202A;
    color: #DCE2EC;
    border: 1px solid #2C3140;
    border-radius: 7px;
    padding: 0px;
    font-size: 14px;
    font-weight: 700;
}
QPushButton#StepperBtn:hover {
    background-color: #252A37;
    border-color: #39C5BB;
    color: #FFFFFF;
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
    background-color: #1B282A;
    color: #5A7476;
    border-color: #253638;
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
    pal.setColor(QtGui.QPalette.ColorRole.Window, QtGui.QColor("#111317"))
    pal.setColor(QtGui.QPalette.ColorRole.WindowText, QtGui.QColor("#ECEFF4"))
    pal.setColor(QtGui.QPalette.ColorRole.Base, QtGui.QColor("#12141A"))
    pal.setColor(QtGui.QPalette.ColorRole.AlternateBase, QtGui.QColor("#181A20"))
    pal.setColor(QtGui.QPalette.ColorRole.ToolTipBase, QtGui.QColor("#181A20"))
    pal.setColor(QtGui.QPalette.ColorRole.ToolTipText, QtGui.QColor("#ECEFF4"))
    pal.setColor(QtGui.QPalette.ColorRole.Text, QtGui.QColor("#ECEFF4"))
    pal.setColor(QtGui.QPalette.ColorRole.Button, QtGui.QColor("#20242E"))
    pal.setColor(QtGui.QPalette.ColorRole.ButtonText, QtGui.QColor("#ECEFF4"))
    pal.setColor(QtGui.QPalette.ColorRole.BrightText, QtGui.QColor("#FFFFFF"))
    pal.setColor(QtGui.QPalette.ColorRole.Highlight, QtGui.QColor("#39C5BB"))
    pal.setColor(QtGui.QPalette.ColorRole.HighlightedText, QtGui.QColor("#0D1418"))
    accent_role = getattr(QtGui.QPalette.ColorRole, "Accent", None)
    if accent_role is not None:
        pal.setColor(accent_role, QtGui.QColor("#39C5BB"))
    return pal


class MikuSettingsDialog(QtWidgets.QDialog):
    """Focused 5-tab Settings dialog with refined dark native styling."""

    def __init__(
        self,
        config: PetConfig,
        *,
        on_config_changed: Callable[[PetConfig, bool], None],  # (cfg, layout_or_fps_changed)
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

        self.setObjectName("MikuSettingsDialog")
        self.setPalette(_build_dark_palette())
        self.setStyleSheet(_build_stylesheet())
        self.setMinimumSize(500, 470)
        self.resize(550, 540)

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
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        return frame, lay

    def _make_section_title(self, text: str) -> QtWidgets.QLabel:
        lbl = QtWidgets.QLabel(text)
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

    def _make_checkbox(
        self,
        text: str,
        field_name: str,
        *,
        layout_or_fps: bool = False,
    ) -> QtWidgets.QCheckBox:
        chk = QtWidgets.QCheckBox(text)
        if hasattr(chk, "setCursor"):
            chk.setCursor(Qt.CursorShape.PointingHandCursor)
        chk.toggled.connect(
            lambda checked, fn=field_name, lof=layout_or_fps: self._on_bool_toggled(
                fn, checked, lof
            )
        )
        self._bool_checks.append((field_name, chk))
        return chk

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
        for i, btn in enumerate(self._nav_buttons):
            if hasattr(btn, "setChecked"):
                btn.setChecked(i == index)

    def _on_tab_index_changed(self, index: int) -> None:
        for i, btn in enumerate(self._nav_buttons):
            if hasattr(btn, "setChecked"):
                btn.setChecked(i == index)

    def _step_fps(self, delta: int) -> None:
        cur = int(self._fps_spin.value())
        self._fps_spin.setValue(max(15, min(60, cur + delta)))

    # ------------------------------------------------------------------
    # Layout assembly
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # Clean borderless header bar
        header = QtWidgets.QWidget()
        h_lay = QtWidgets.QHBoxLayout(header)
        h_lay.setContentsMargins(2, 0, 2, 0)
        h_lay.setSpacing(11)

        avatar_lbl = QtWidgets.QLabel()
        avatar_lbl.setObjectName("HeaderAvatar")
        if hasattr(avatar_lbl, "setFixedSize"):
            avatar_lbl.setFixedSize(38, 38)
        avatar_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_path = find_tray_icon_path()
        loaded_avatar = False
        if icon_path is not None and hasattr(avatar_lbl, "setPixmap"):
            try:
                pm = QtGui.QPixmap(str(icon_path))
                if not pm.isNull() and hasattr(pm, "scaled"):
                    tmode = getattr(
                        QtCore.Qt.TransformationMode,
                        "FastTransformation",
                        None,
                    )
                    if tmode is not None:
                        pm = pm.scaled(30, 30, Qt.AspectRatioMode.KeepAspectRatio, tmode)
                avatar_lbl.setPixmap(pm)
                loaded_avatar = True
            except Exception:
                loaded_avatar = False
        if loaded_avatar:
            h_lay.addWidget(avatar_lbl)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(1)
        self._header_title = QtWidgets.QLabel("")
        self._header_title.setObjectName("MikuHeaderTitle")
        self._header_sub = QtWidgets.QLabel("Desktop pet & preferences")
        self._header_sub.setObjectName("MikuHeaderSub")
        title_col.addWidget(self._header_title)
        title_col.addWidget(self._header_sub)
        h_lay.addLayout(title_col, 1)

        self._version_badge = QtWidgets.QLabel(f"v{__version__}")
        self._version_badge.setObjectName("VersionBadge")
        h_lay.addWidget(self._version_badge)
        root.addWidget(header)

        # Segmented pill switcher bar (avoids Qt & mnemonic stripping and dated tab borders)
        tab_specs = (
            ("General", self._build_tab_general()),
            ("Behavior", self._build_tab_behavior()),
            ("Sound & Music", self._build_tab_sound()),
            ("Hotkeys & Portal", self._build_tab_hotkeys()),
            ("Updates & About", self._build_tab_updates()),
        )

        nav_track = QtWidgets.QFrame()
        nav_track.setObjectName("NavTrack")
        nav_lay = QtWidgets.QHBoxLayout(nav_track)
        nav_lay.setContentsMargins(3, 3, 3, 3)
        nav_lay.setSpacing(3)

        self._tabs = QtWidgets.QTabWidget()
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
            nav_btn.clicked.connect(lambda _checked=False, i=idx: self._select_tab(i))
            self._nav_buttons.append(nav_btn)
            nav_lay.addWidget(nav_btn, 1)

        tab_bar = self._tabs.tabBar() if hasattr(self._tabs, "tabBar") else None
        if tab_bar is not None and hasattr(tab_bar, "hide"):
            tab_bar.hide()
            root.addWidget(nav_track)
        if hasattr(self._tabs, "currentChanged"):
            self._tabs.currentChanged.connect(self._on_tab_index_changed)

        root.addWidget(self._tabs, 1)

        footer = QtWidgets.QHBoxLayout()
        footer.setContentsMargins(2, 0, 2, 0)
        self._footer_status = self._make_hint_label("Saved automatically.")
        self._close_btn = self._make_button("Done", self.accept)
        footer.addWidget(self._footer_status, 1)
        footer.addWidget(self._close_btn)
        root.addLayout(footer)

    def _build_tab_general(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 2, 2, 4)
        lay.setSpacing(10)

        card, c_lay = self._make_card()
        c_lay.addWidget(self._make_section_title("Appearance & Startup"))

        form = QtWidgets.QGridLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(11)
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

        form.addWidget(self._make_field_label("Scale"), 1, 0)
        size_row = QtWidgets.QHBoxLayout()
        size_row.setSpacing(10)
        self._size_slider = QtWidgets.QSlider(Qt.Orientation.Horizontal)
        self._size_slider.setRange(60, 220)
        self._size_slider.setSingleStep(5)
        self._size_slider.setPageStep(10)
        self._size_slider.valueChanged.connect(self._on_size_changed)
        self._size_readout = QtWidgets.QLabel("1.00x")
        self._size_readout.setObjectName("ReadoutPill")
        self._size_readout.setMinimumWidth(52)
        self._size_readout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        size_row.addWidget(self._size_slider, 1)
        size_row.addWidget(self._size_readout)
        form.addLayout(size_row, 1, 1)

        form.addWidget(self._make_field_label("Animation FPS"), 2, 0)
        self._fps_spin = QtWidgets.QSpinBox()
        self._fps_spin.setObjectName("FpsSpin")
        self._fps_spin.setRange(15, 60)
        self._fps_spin.setSuffix(" fps")
        self._fps_spin.setMaximumWidth(86)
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
            self._fps_dec_btn.setFixedSize(28, 28)
        self._fps_inc_btn = self._make_button("+", lambda: self._step_fps(5))
        self._fps_inc_btn.setObjectName("StepperBtn")
        if hasattr(self._fps_inc_btn, "setFixedSize"):
            self._fps_inc_btn.setFixedSize(28, 28)

        fps_row = QtWidgets.QHBoxLayout()
        fps_row.setSpacing(6)
        fps_row.addWidget(self._fps_dec_btn)
        fps_row.addWidget(self._fps_spin)
        fps_row.addWidget(self._fps_inc_btn)
        fps_row.addStretch(1)
        form.addLayout(fps_row, 2, 1)

        c_lay.addLayout(form)
        c_lay.addWidget(self._make_divider())

        self._autostart_chk = QtWidgets.QCheckBox("Launch on Login (Autostart)")
        if hasattr(self._autostart_chk, "setCursor"):
            self._autostart_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self._autostart_chk.toggled.connect(self._on_autostart_toggled)
        c_lay.addWidget(self._autostart_chk)

        self._debug_hud_chk = self._make_checkbox("Show Debug HUD", "debug_hud")
        c_lay.addWidget(self._debug_hud_chk)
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
            self._milestone_9_bar.setFixedHeight(7)
        m_lay.addWidget(self._milestone_9_label)
        m_lay.addWidget(self._milestone_9_bar)

        self._milestone_39_label = self._make_hint_label("Next Miku! 39 (39th pet): 0 / 39")
        self._milestone_39_bar = QtWidgets.QProgressBar()
        self._milestone_39_bar.setRange(0, 39)
        self._milestone_39_bar.setFormat("%v / %m")
        if hasattr(self._milestone_39_bar, "setTextVisible"):
            self._milestone_39_bar.setTextVisible(False)
        if hasattr(self._milestone_39_bar, "setFixedHeight"):
            self._milestone_39_bar.setFixedHeight(7)
        m_lay.addWidget(self._milestone_39_label)
        m_lay.addWidget(self._milestone_39_bar)

        lay.addWidget(m_card)
        lay.addStretch(1)
        return page

    def _build_tab_behavior(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 2, 2, 4)
        lay.setSpacing(10)

        move_card, mv_lay = self._make_card()
        mv_lay.addWidget(self._make_section_title("Movement & Cursor Interaction"))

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
        b_lay.addWidget(self._make_section_title("Desktop Behavior"))
        self._head_track_chk = self._make_checkbox("Head Tracks Cursor", "head_tracking")
        self._perch_chk = self._make_checkbox("Perch on Active Windows", "perch_on_windows")
        self._calm_chk = self._make_checkbox("Calm Mode (More Naps)", "calm_mode")
        self._fullscreen_hide_chk = self._make_checkbox(
            "Auto-Hide in Fullscreen Apps && Games", "auto_hide_fullscreen"
        )
        for chk in (
            self._head_track_chk,
            self._perch_chk,
            self._calm_chk,
            self._fullscreen_hide_chk,
        ):
            b_lay.addWidget(chk)

        lay.addWidget(beh_card)
        lay.addStretch(1)
        return page

    def _build_tab_sound(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 2, 2, 4)
        lay.setSpacing(10)

        snd_card, s_lay = self._make_card()
        s_lay.addWidget(self._make_section_title("Sound Effects"))
        self._sound_enabled_chk = self._make_checkbox("Enable Cat & Portal Sounds", "sound_enabled")
        s_lay.addWidget(self._sound_enabled_chk)

        vol_row = QtWidgets.QHBoxLayout()
        vol_row.setSpacing(10)
        vol_row.addWidget(self._make_field_label("Volume"))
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
        self._mpris_chk = self._make_checkbox("Music Reactive Notes (MPRIS)", "mpris_reactive")
        mp_lay.addWidget(self._mpris_chk)
        mp_lay.addWidget(
            self._make_hint_label(
                "Shows floating musical notes when playback is active on supported Linux MPRIS players."
            )
        )
        lay.addWidget(mpris_card)
        lay.addStretch(1)
        return page

    def _build_tab_hotkeys(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 2, 2, 4)
        lay.setSpacing(10)

        portal_card, p_lay = self._make_card()
        p_lay.addWidget(self._make_section_title("Portal Transitions"))
        self._portal_anim_chk = self._make_checkbox("Portal Animation Enabled", "portal_animation")
        self._portal_hop_chk = self._make_checkbox(
            "Monitor Portal-Hop Enabled", "portal_monitor_hop"
        )
        self._spawn_cursor_chk = self._make_checkbox(
            "Spawn Near Cursor on Unhide", "spawn_near_cursor_on_unhide"
        )
        p_lay.addWidget(self._portal_anim_chk)
        p_lay.addWidget(self._portal_hop_chk)
        p_lay.addWidget(self._spawn_cursor_chk)
        lay.addWidget(portal_card)

        hk_card, h_lay = self._make_card()
        h_lay.addWidget(self._make_section_title("Hide / Unhide Global Hotkey"))

        hk_row = QtWidgets.QHBoxLayout()
        hk_row.setSpacing(8)
        hk_row.addWidget(self._make_field_label("Hotkey"))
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
        self._snippet_box.setMaximumHeight(68)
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
        lay.setContentsMargins(0, 2, 2, 4)
        lay.setSpacing(10)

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

        self._auto_check_chk = self._make_checkbox(
            "Check for Updates Daily", "auto_check_updates"
        )
        u_lay.addWidget(self._auto_check_chk)

        self._auto_install_chk = self._make_checkbox(
            "Install Verified Updates Automatically", "auto_install_updates"
        )
        u_lay.addWidget(self._auto_install_chk)
        u_lay.addWidget(
            self._make_hint_label(
                "Applies to writable Windows zip, AppImage, and Linux tarball installs."
            )
        )

        self._update_status_label = self._make_hint_label(
            "Ready to check GitHub Releases for updates."
        )
        u_lay.addWidget(self._update_status_label)

        self._update_progress_bar = QtWidgets.QProgressBar()
        self._update_progress_bar.setRange(0, 100)
        self._update_progress_bar.setValue(0)
        self._update_progress_bar.setVisible(False)
        if hasattr(self._update_progress_bar, "setFixedHeight"):
            self._update_progress_bar.setFixedHeight(8)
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
        danger_title = QtWidgets.QLabel("Reset & Uninstall Cleanup")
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
            self._name_edit.setText(cfg.pet_name)

            scale_pct = max(60, min(220, int(round(cfg.scale * 100.0))))
            self._size_slider.setValue(scale_pct)
            self._size_readout.setText(f"{scale_pct / 100.0:.2f}x")

            self._fps_spin.setValue(max(15, min(60, int(cfg.fps))))
            self._autostart_chk.setChecked(bool(autostart_enabled))

            vol_pct = max(0, min(100, int(round(cfg.sound_volume * 100.0))))
            self._volume_slider.setValue(vol_pct)
            self._volume_label.setText(f"{vol_pct}%")

            self._hotkey_edit.setText(cfg.hide_hotkey)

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
        if self._syncing:
            return
        fps = max(15, min(60, int(value)))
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
