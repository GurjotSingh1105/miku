"""Native GTK3 tabbed Settings & Preferences window for Miku Desktop Cat."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
from typing import Callable, Dict, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
try:
    gi.require_version("GdkPixbuf", "2.0")
except Exception:
    pass

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

from . import __version__
from .config import POMODORO_INTERVALS, PetConfig, save_config
from .platform_linux import (
    InstallInfo,
    ReleaseUpdateInfo,
    cleanup_user_data,
    detect_linux_session,
    find_tray_icon_path,
    format_cleanup_summary,
    get_hotkey_setup_info,
    set_autostart,
)


_MIKU_TEAL = "#39C5BB"

_SETTINGS_CSS = b"""
.miku-settings-window {
    background-color: #131822;
    color: #eaf2fa;
}
.miku-settings-window .miku-header {
    background-color: #182130;
    background-image: none;
    border-top: 3px solid #39C5BB;
    border-bottom: 1px solid #263246;
    padding: 12px 16px;
}
.miku-settings-window .miku-avatar-frame {
    background-color: #101622;
    border: 1px solid #2f7e79;
    border-radius: 8px;
    padding: 3px;
}
.miku-settings-window .miku-title {
    font-size: 15px;
    font-weight: bold;
    color: #f4f8fc;
}
.miku-settings-window .miku-subtitle {
    font-size: 11px;
    color: #95a8bd;
}
.miku-settings-window .miku-badge {
    background-color: rgba(57, 197, 187, 0.16);
    color: #4ce0d6;
    border: 1px solid rgba(57, 197, 187, 0.50);
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: bold;
}
.miku-settings-window scrollbar {
    background-color: #141a24;
    border-style: none;
}
.miku-settings-window scrollbar slider {
    background-color: #2c3a52;
    border-radius: 4px;
    min-width: 7px;
    min-height: 24px;
}
.miku-settings-window scrollbar slider:hover {
    background-color: #39C5BB;
}
.miku-settings-window notebook {
    background-color: #131822;
    border-style: none;
}
.miku-settings-window notebook > header {
    background-color: #18202e;
    background-image: none;
    border-bottom: 1px solid #263246;
    padding: 4px 8px 0 8px;
}
.miku-settings-window notebook > header tab {
    background-color: transparent;
    background-image: none;
    color: #95a8bd;
    padding: 7px 11px;
    border-width: 0 0 2px 0;
    border-style: solid;
    border-color: transparent;
    font-weight: bold;
}
.miku-settings-window notebook > header tab:hover {
    color: #eaf2fa;
    background-color: rgba(57, 197, 187, 0.08);
}
.miku-settings-window notebook > header tab:checked {
    color: #39C5BB;
    border-color: #39C5BB;
    background-color: rgba(57, 197, 187, 0.12);
}
.miku-settings-window notebook > stack {
    background-color: #131822;
    border-style: none;
}
.miku-settings-window scrolledwindow,
.miku-settings-window viewport {
    background-color: transparent;
    border-style: none;
}
.miku-settings-window .miku-card {
    background-color: #1b2332;
    border: 1px solid #2a364b;
    border-radius: 10px;
    padding: 13px 15px;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.20);
}
.miku-settings-window .miku-milestone-card {
    background-color: #162430;
    border: 1px solid rgba(57, 197, 187, 0.48);
    border-radius: 10px;
    padding: 13px 15px;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.20);
}
.miku-settings-window .miku-danger-card {
    background-color: #1b2230;
    border: 1px solid #443342;
    border-radius: 10px;
    padding: 13px 15px;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.20);
}
.miku-settings-window .miku-divider {
    background-color: #263246;
    min-height: 1px;
}
.miku-settings-window .miku-confirm-box {
    background-color: #121a26;
    border: 1px solid #328c86;
    border-radius: 8px;
    padding: 10px 12px;
}
.miku-settings-window .miku-confirm-box.miku-confirm-danger {
    background-color: #1f1720;
    border: 1px solid #964357;
}
.miku-settings-window .miku-section-title {
    font-size: 12px;
    font-weight: bold;
    color: #5ee4da;
}
.miku-settings-window .miku-danger-title {
    font-size: 12px;
    font-weight: bold;
    color: #f29aaa;
}
.miku-settings-window .miku-row-label {
    color: #e6eef7;
    font-weight: bold;
}
.miku-settings-window .miku-value-pill {
    background-color: #111620;
    color: #39C5BB;
    border: 1px solid #2d3c53;
    border-radius: 6px;
    padding: 3px 8px;
    font-weight: bold;
    font-size: 11px;
}
.miku-settings-window .miku-muted {
    color: #95a8bd;
    font-size: 11px;
}
.miku-settings-window .miku-status-ok {
    color: #39C5BB;
    font-size: 11px;
    font-weight: bold;
}
.miku-settings-window .miku-status-warn {
    color: #ffb86c;
    font-size: 11px;
    font-weight: bold;
}
.miku-settings-window .miku-status-err {
    color: #ff6b81;
    font-size: 11px;
    font-weight: bold;
}
.miku-settings-window entry {
    background-color: #111620;
    background-image: none;
    color: #f2f7fc;
    border: 1px solid #303e56;
    border-radius: 6px;
    padding: 5px 9px;
    caret-color: #39C5BB;
}
.miku-settings-window entry:focus {
    border-color: #39C5BB;
}
.miku-settings-window spinbutton {
    background-color: #111620;
    background-image: none;
    color: #f2f7fc;
    border: 1px solid #303e56;
    border-radius: 6px;
}
.miku-settings-window spinbutton entry {
    border-style: none;
    background-color: transparent;
}
.miku-settings-window spinbutton button {
    background-color: #1e2738;
    background-image: none;
    color: #eaf2fa;
    border-style: none;
    border-left: 1px solid #303e56;
    padding: 3px 8px;
}
.miku-settings-window combobox button {
    background-color: #111620;
    background-image: none;
    color: #f2f7fc;
    border: 1px solid #303e56;
    border-radius: 6px;
    padding: 5px 10px;
}
.miku-settings-window combobox button:hover {
    border-color: #39C5BB;
}
.miku-settings-window combobox cellview {
    color: #f2f7fc;
}
.miku-settings-window button {
    background-color: #232d40;
    background-image: none;
    color: #eaf2fa;
    border: 1px solid #34435d;
    border-radius: 6px;
    padding: 6px 12px;
}
.miku-settings-window button:hover {
    background-color: #2b384f;
    border-color: #39C5BB;
}
.miku-settings-window button:disabled {
    background-color: #19202e;
    color: #67778b;
    border-color: #252f42;
}
.miku-settings-window button.miku-primary {
    background-color: #39C5BB;
    background-image: none;
    color: #0b141a;
    border: 1px solid #59ddd4;
    font-weight: bold;
}
.miku-settings-window button.miku-primary:hover {
    background-color: #4dd7cd;
}
.miku-settings-window button.miku-primary:disabled {
    background-color: #21494b;
    color: #7da5a4;
    border-color: #2c5c5e;
}
.miku-settings-window button.miku-danger {
    background-color: #312028;
    background-image: none;
    color: #ffc0cb;
    border: 1px solid #6f3847;
    font-weight: bold;
}
.miku-settings-window button.miku-danger:hover {
    background-color: #462834;
    border-color: #e06c88;
    color: #ffe4ea;
}
.miku-settings-window button.miku-danger:disabled {
    background-color: #1f1b22;
    color: #705d66;
    border-color: #31262d;
}
.miku-settings-window switch {
    background-color: #283347;
    background-image: none;
    border: 1px solid #394863;
    border-radius: 12px;
    color: transparent;
}
.miku-settings-window switch:checked {
    background-color: #39C5BB;
    border-color: #53dcd3;
}
.miku-settings-window switch slider {
    background-color: #eef5fc;
    background-image: none;
    border-radius: 10px;
    min-width: 18px;
    min-height: 18px;
}
.miku-settings-window scale trough {
    background-color: #273246;
    border-radius: 4px;
    min-height: 6px;
}
.miku-settings-window scale highlight {
    background-color: #39C5BB;
    background-image: none;
    border-radius: 4px;
}
.miku-settings-window scale slider {
    background-color: #eaf6f6;
    background-image: none;
    border: 2px solid #39C5BB;
    border-radius: 9px;
    min-width: 14px;
    min-height: 14px;
}
.miku-settings-window progressbar trough {
    background-color: #243043;
    border-radius: 5px;
    min-height: 14px;
    border: 1px solid #2e3d54;
}
.miku-settings-window progressbar progress {
    background-color: #39C5BB;
    background-image: none;
    border-radius: 5px;
    min-height: 14px;
}
.miku-settings-window progressbar text {
    color: #f4f8fc;
    font-size: 10px;
    font-weight: bold;
}
.miku-settings-window .miku-code-scroll {
    border: 1px solid #2f3d54;
    border-radius: 6px;
    background-color: #0e131b;
}
.miku-settings-window .miku-code-view,
.miku-settings-window .miku-code-view text {
    background-color: #0e131b;
    color: #9eeae4;
    font-family: monospace;
    font-size: 11px;
}
.miku-settings-window .miku-footer {
    background-color: #18202e;
    background-image: none;
    border-top: 1px solid #263246;
    padding: 9px 16px;
}
"""

_STATUS_CLASSES = ("miku-muted", "miku-status-ok", "miku-status-warn", "miku-status-err")
_INSTALL_MODE_LABELS: Dict[str, str] = {
    "appimage": "AppImage",
    "tarball": "Tarball Bundle",
    "source": "Python Source",
    "readonly": "Read-Only Package",
}

_CSS_REGISTERED = False


def _ensure_css_loaded() -> None:
    """Install scoped `.miku-settings-window` CSS rules once on the default screen."""
    global _CSS_REGISTERED
    if _CSS_REGISTERED:
        return
    screen = Gdk.Screen.get_default()
    if screen is None:
        return
    provider = Gtk.CssProvider()
    try:
        provider.load_from_data(_SETTINGS_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        _CSS_REGISTERED = True
    except Exception:
        pass


def _set_status_tone(label: Gtk.Label, tone: str) -> None:
    """Update semantic status CSS class on a Gtk.Label cleanly."""
    ctx = label.get_style_context()
    for cls in _STATUS_CLASSES:
        ctx.remove_class(cls)
    target = tone if tone in _STATUS_CLASSES else f"miku-status-{tone}"
    if target not in _STATUS_CLASSES:
        target = "miku-muted"
    ctx.add_class(target)


def _tone_from_message(ok: bool, msg: str) -> str:
    low = msg.lower()
    if ok:
        return "ok"
    if any(tok in low for tok in ("error", "failed", "invalid", "mismatch", "unsafe", "refusing")):
        return "err"
    return "warn"


def _make_card(
    title: Optional[str] = None,
    *,
    milestone: bool = False,
    danger: bool = False,
) -> Gtk.Box:
    """Build a dark styled section card with an optional semantic heading."""
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    card_cls = "miku-danger-card" if danger else ("miku-milestone-card" if milestone else "miku-card")
    card.get_style_context().add_class(card_cls)
    if title:
        heading = Gtk.Label(label=title)
        heading.set_xalign(0.0)
        heading.get_style_context().add_class("miku-danger-title" if danger else "miku-section-title")
        card.pack_start(heading, False, False, 0)
    return card


def _make_divider() -> Gtk.Box:
    line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    line.get_style_context().add_class("miku-divider")
    return line


def _make_label_stack(title: str, subtitle: Optional[str] = None) -> Gtk.Box:
    """Create a left-aligned title + optional muted subtitle stack."""
    col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    lbl = Gtk.Label(label=title)
    lbl.set_xalign(0.0)
    lbl.get_style_context().add_class("miku-row-label")
    col.pack_start(lbl, False, False, 0)
    if subtitle:
        sub = Gtk.Label(label=subtitle)
        sub.set_xalign(0.0)
        sub.set_line_wrap(True)
        sub.get_style_context().add_class("miku-muted")
        col.pack_start(sub, False, False, 0)
    return col


def _make_labeled_row(
    title: str,
    widget: Gtk.Widget,
    *,
    subtitle: Optional[str] = None,
    expand_widget: bool = False,
) -> Gtk.Box:
    """Create a horizontal setting row pairing label text with a control widget."""
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    text_box = _make_label_stack(title, subtitle)
    row.pack_start(text_box, True, True, 0)
    widget.set_valign(Gtk.Align.CENTER)
    row.pack_end(widget, expand_widget, expand_widget, 0)
    return row


def _make_switch_row(
    title: str,
    initial: bool,
    on_toggled: Callable[[bool], None],
    *,
    subtitle: Optional[str] = None,
) -> Tuple[Gtk.Box, Gtk.Switch]:
    """Create a setting row containing a Gtk.Switch wired to `on_toggled`."""
    switch = Gtk.Switch()
    switch.set_active(bool(initial))
    switch.connect("notify::active", lambda sw, _pspec: on_toggled(bool(sw.get_active())))
    return _make_labeled_row(title, switch, subtitle=subtitle), switch


def _wrap_tab_page(content: Gtk.Box) -> Gtk.ScrolledWindow:
    """Wrap a tab's vertical layout in a clean vertical-only scrolled container."""
    content.set_margin_top(14)
    content.set_margin_bottom(14)
    content.set_margin_start(14)
    content.set_margin_end(14)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_shadow_type(Gtk.ShadowType.NONE)
    scroll.add(content)
    return scroll


def _apply_window_icon(window: Gtk.Window) -> None:
    cand = find_tray_icon_path()
    if cand is not None:
        try:
            window.set_icon_from_file(str(cand))
        except Exception:
            pass


class MikuSettingsWindow(Gtk.Window):
    """
    Standard focused GTK3 Settings & Preferences window for the Wayland backend.
    Deliberately does NOT use GtkLayerShell so entries, sliders, and tabs
    receive normal Wayland keyboard and pointer focus.
    """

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
    ) -> None:
        super().__init__(title=f"{config.pet_name} — Settings & Preferences")

        self._config: PetConfig = replace(config)
        self._config.clamp()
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

        self._syncing: bool = True
        self._install_info: Optional[InstallInfo] = None
        self._update_info: Optional[ReleaseUpdateInfo] = None
        self._update_busy: bool = False
        self._pending_maintenance_action: Optional[str] = None
        self._snippet_timer_id: Optional[int] = None
        self._last_helper_spec: str = ""

        _ensure_css_loaded()
        self.get_style_context().add_class("miku-settings-window")
        self.set_default_size(585, 540)
        self.set_size_request(520, 460)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_resizable(True)
        _apply_window_icon(self)

        self.connect("delete-event", self._on_delete_event)
        self.connect("destroy", self._on_window_destroy)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._root_box = root
        self.add(root)

        root.pack_start(self._build_header(), False, False, 0)

        notebook = Gtk.Notebook()
        notebook.set_scrollable(True)
        self._notebook = notebook
        notebook.append_page(self._build_general_tab(), Gtk.Label(label="General"))
        notebook.append_page(self._build_behavior_tab(), Gtk.Label(label="Behavior"))
        notebook.append_page(self._build_sound_tab(), Gtk.Label(label="Sound & Music"))
        notebook.append_page(self._build_hotkeys_tab(), Gtk.Label(label="Hotkeys & Portal"))
        notebook.append_page(self._build_updates_tab(), Gtk.Label(label="Updates & About"))
        root.pack_start(notebook, True, True, 0)

        root.pack_start(self._build_footer(), False, False, 0)

        try:
            self._update_milestones(self._config.total_pets)
            self._refresh_hotkey_helper(self._config.hide_hotkey)
            self._refresh_update_buttons()
        finally:
            self._syncing = False

        # Show all child widgets inside the container while keeping the top-level
        # window hidden until backend calls `present()` / `show_all()`.
        root.show_all()

    # ------------------------------------------------------------------
    # Header & Footer
    # ------------------------------------------------------------------

    def _build_header(self) -> Gtk.Box:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.get_style_context().add_class("miku-header")

        icon_path = find_tray_icon_path()
        if icon_path is not None and hasattr(Gtk, "Image"):
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file(str(icon_path))
                interp = getattr(
                    getattr(GdkPixbuf, "InterpType", None),
                    "BILINEAR",
                    getattr(getattr(GdkPixbuf, "InterpType", None), "NEAREST", None),
                )
                if interp is not None and hasattr(pb, "scale_simple"):
                    scaled = pb.scale_simple(38, 38, interp)
                    if scaled is not None:
                        pb = scaled
                img = Gtk.Image.new_from_pixbuf(pb)
                frame = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
                frame.get_style_context().add_class("miku-avatar-frame")
                frame.set_valign(Gtk.Align.CENTER)
                frame.pack_start(img, False, False, 0)
                header.pack_start(frame, False, False, 0)
            except Exception:
                pass

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        left.set_valign(Gtk.Align.CENTER)
        self._header_title = Gtk.Label(label=f"{self._config.pet_name} — Settings & Preferences")
        self._header_title.set_xalign(0.0)
        self._header_title.get_style_context().add_class("miku-title")

        sub = Gtk.Label(label="Customize appearance, behavior, sound, portal hotkeys, and updates")
        sub.set_xalign(0.0)
        sub.get_style_context().add_class("miku-subtitle")
        left.pack_start(self._header_title, False, False, 0)
        left.pack_start(sub, False, False, 0)

        badge = Gtk.Label(label=f"v{__version__}")
        badge.set_valign(Gtk.Align.CENTER)
        badge.get_style_context().add_class("miku-badge")

        header.pack_start(left, True, True, 0)
        header.pack_end(badge, False, False, 0)
        return header

    def _build_footer(self) -> Gtk.Box:
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.get_style_context().add_class("miku-footer")

        hint = Gtk.Label(label="Changes save automatically")
        hint.set_xalign(0.0)
        hint.get_style_context().add_class("miku-muted")
        footer.pack_start(hint, True, True, 0)

        close_btn = Gtk.Button(label="Close")
        close_btn.connect("clicked", lambda *_: self._hide_safely())
        footer.pack_end(close_btn, False, False, 0)
        return footer

    # ------------------------------------------------------------------
    # Tab 1: General
    # ------------------------------------------------------------------

    def _build_general_tab(self) -> Gtk.ScrolledWindow:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        core_card = _make_card("Companion & Display")

        name_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._pet_name_entry = Gtk.Entry()
        self._pet_name_entry.set_max_length(24)
        self._pet_name_entry.set_width_chars(16)
        self._pet_name_entry.set_text(self._config.pet_name)
        self._pet_name_entry.connect("activate", lambda *_: self._commit_pet_name())
        self._pet_name_entry.connect("focus-out-event", lambda *_: (self._commit_pet_name(), False)[1])
        name_apply_btn = Gtk.Button(label="Apply")
        name_apply_btn.connect("clicked", lambda *_: self._commit_pet_name())
        name_box.pack_start(self._pet_name_entry, False, False, 0)
        name_box.pack_start(name_apply_btn, False, False, 0)
        core_card.pack_start(
            _make_labeled_row("Pet Name", name_box, subtitle="Shown in menus, whispers, and celebrations"),
            False,
            False,
            0,
        )

        size_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        size_box.set_hexpand(True)
        self._scale_adj = Gtk.Adjustment(
            value=self._config.scale,
            lower=0.60,
            upper=2.20,
            step_increment=0.05,
            page_increment=0.10,
            page_size=0.0,
        )
        self._scale_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self._scale_adj)
        self._scale_scale.set_digits(2)
        self._scale_scale.set_draw_value(False)
        self._scale_scale.set_size_request(160, -1)
        self._scale_scale.set_hexpand(True)
        self._scale_scale.connect("value-changed", self._on_scale_changed)
        self._scale_value_label = Gtk.Label(label=f"{self._config.scale:.2f}x")
        self._scale_value_label.set_width_chars(6)
        self._scale_value_label.get_style_context().add_class("miku-value-pill")
        size_box.pack_start(self._scale_scale, True, True, 0)
        size_box.pack_start(self._scale_value_label, False, False, 0)
        core_card.pack_start(
            _make_labeled_row("Live Size", size_box, subtitle="0.60x to 2.20x desktop scale", expand_widget=True),
            False,
            False,
            0,
        )

        fps_adj = Gtk.Adjustment(
            value=self._config.fps,
            lower=15,
            upper=60,
            step_increment=1,
            page_increment=5,
            page_size=0,
        )
        self._fps_spin = Gtk.SpinButton(adjustment=fps_adj, climb_rate=1.0, digits=0)
        self._fps_spin.set_numeric(True)
        self._fps_spin.set_width_chars(4)
        self._fps_spin.connect("value-changed", self._on_fps_changed)
        core_card.pack_start(
            _make_labeled_row("Animation FPS", self._fps_spin, subtitle="15 to 60 frames per second"),
            False,
            False,
            0,
        )

        autostart_row, self._autostart_switch = _make_switch_row(
            "Launch on Login",
            False,
            self._on_autostart_switched,
            subtitle="Start Miku automatically via XDG autostart",
        )
        core_card.pack_start(autostart_row, False, False, 0)

        self._autostart_status_label = Gtk.Label(label="")
        self._autostart_status_label.set_xalign(0.0)
        self._autostart_status_label.set_line_wrap(True)
        self._autostart_status_label.set_no_show_all(True)
        self._autostart_status_label.hide()
        core_card.pack_start(self._autostart_status_label, False, False, 0)

        debug_row, self._debug_hud_switch = _make_switch_row(
            "Debug HUD",
            self._config.debug_hud,
            lambda active: self._set_bool_field("debug_hud", active),
            subtitle="Display current state and screen coordinates",
        )
        core_card.pack_start(debug_row, False, False, 0)
        page.pack_start(core_card, False, False, 0)

        milestone_card = _make_card(None, milestone=True)
        m_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        m_title = Gtk.Label(label="Miku Milestone Card")
        m_title.set_xalign(0.0)
        m_title.get_style_context().add_class("miku-section-title")
        self._total_pets_badge = Gtk.Label(label="Total Pets: 0")
        self._total_pets_badge.get_style_context().add_class("miku-badge")
        m_top.pack_start(m_title, True, True, 0)
        m_top.pack_end(self._total_pets_badge, False, False, 0)
        milestone_card.pack_start(m_top, False, False, 0)

        lbl9 = Gtk.Label(label="Every 9th Pet (Mini Miku~ ♪)")
        lbl9.set_xalign(0.0)
        lbl9.get_style_context().add_class("miku-muted")
        self._milestone9_bar = Gtk.ProgressBar()
        self._milestone9_bar.set_show_text(True)
        milestone_card.pack_start(lbl9, False, False, 0)
        milestone_card.pack_start(self._milestone9_bar, False, False, 0)

        lbl39 = Gtk.Label(label="Every 39th Pet (Miku! 39 ♪ Celebration)")
        lbl39.set_xalign(0.0)
        lbl39.get_style_context().add_class("miku-muted")
        self._milestone39_bar = Gtk.ProgressBar()
        self._milestone39_bar.set_show_text(True)
        milestone_card.pack_start(lbl39, False, False, 0)
        milestone_card.pack_start(self._milestone39_bar, False, False, 0)

        page.pack_start(milestone_card, False, False, 0)
        return _wrap_tab_page(page)

    # ------------------------------------------------------------------
    # Tab 2: Behavior
    # ------------------------------------------------------------------

    def _build_behavior_tab(self) -> Gtk.ScrolledWindow:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        nav_card = _make_card("Movement & Interaction")

        self._roam_combo = Gtk.ComboBoxText()
        self._roam_combo.append("fullscreen", "Full Screen + Taskbar")
        self._roam_combo.append("taskbar", "Taskbar Only")
        self._roam_combo.set_active_id(self._config.roam_mode)
        self._roam_combo.connect("changed", self._on_roam_changed)
        nav_card.pack_start(_make_labeled_row("Roam Area", self._roam_combo), False, False, 0)

        self._cursor_combo = Gtk.ComboBoxText()
        self._cursor_combo.append("playful", "Playful")
        self._cursor_combo.append("chase", "Always Chase")
        self._cursor_combo.append("ignore", "Ignore")
        self._cursor_combo.set_active_id(self._config.cursor_mode)
        self._cursor_combo.connect("changed", self._on_cursor_changed)
        nav_card.pack_start(_make_labeled_row("Mouse Cursor", self._cursor_combo), False, False, 0)

        head_row, self._head_tracking_switch = _make_switch_row(
            "Head Tracks Cursor",
            self._config.head_tracking,
            lambda active: self._set_bool_field("head_tracking", active),
            subtitle="Turn head toward nearby pointer while sitting",
        )
        nav_card.pack_start(head_row, False, False, 0)

        perch_row, self._perch_switch = _make_switch_row(
            "Perch on Windows",
            self._config.perch_on_windows,
            lambda active: self._set_bool_field("perch_on_windows", active),
            subtitle="Jump and lounge along active window titlebars",
        )
        nav_card.pack_start(perch_row, False, False, 0)
        page.pack_start(nav_card, False, False, 0)

        mood_card = _make_card("Focus & Wellness")

        calm_row, self._calm_switch = _make_switch_row(
            "Calm Mode",
            self._config.calm_mode,
            lambda active: self._set_bool_field("calm_mode", active),
            subtitle="Reduces zoomies and favors cozy taskbar naps",
        )
        mood_card.pack_start(calm_row, False, False, 0)

        afk_row, self._afk_sleep_switch = _make_switch_row(
            "AFK Auto-Sleep",
            bool(getattr(self._config, "afk_sleep_enabled", True)),
            lambda active: self._set_bool_field("afk_sleep_enabled", active),
            subtitle="Curl up for a nap after 5 minutes of desktop inactivity",
        )
        mood_card.pack_start(afk_row, False, False, 0)

        shadow_row, self._ground_shadow_switch = _make_switch_row(
            "Soft Paw Shadow",
            bool(getattr(self._config, "ground_shadow_enabled", True)),
            lambda active: self._set_bool_field("ground_shadow_enabled", active),
            subtitle="Draw a subtle grounded shadow beneath Miku",
        )
        mood_card.pack_start(shadow_row, False, False, 0)

        fs_row, self._auto_hide_fs_switch = _make_switch_row(
            "Auto-Hide in Fullscreen Apps/Games",
            self._config.auto_hide_fullscreen,
            lambda active: self._set_bool_field("auto_hide_fullscreen", active),
            subtitle="Portal away automatically when a fullscreen app is focused",
        )
        mood_card.pack_start(fs_row, False, False, 0)

        self._pomodoro_combo = Gtk.ComboBoxText()
        for mins in POMODORO_INTERVALS:
            self._pomodoro_combo.append(str(mins), "Off" if mins == 0 else f"{mins} min")
        self._pomodoro_combo.set_active_id(str(self._config.pomodoro_minutes))
        self._pomodoro_combo.connect("changed", self._on_pomodoro_changed)
        mood_card.pack_start(
            _make_labeled_row(
                "Pomodoro Stretch",
                self._pomodoro_combo,
                subtitle="Periodic stretch reminder break",
            ),
            False,
            False,
            0,
        )
        page.pack_start(mood_card, False, False, 0)

        return _wrap_tab_page(page)

    # ------------------------------------------------------------------
    # Tab 3: Sound & Music
    # ------------------------------------------------------------------

    def _build_sound_tab(self) -> Gtk.ScrolledWindow:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        audio_card = _make_card("Synthesized Cat Sounds")

        sfx_row, self._sound_enabled_switch = _make_switch_row(
            "Sound Effects",
            self._config.sound_enabled,
            lambda active: self._set_bool_field("sound_enabled", active),
            subtitle="Play soft procedural purrs, meows, chirps, and portal audio",
        )
        audio_card.pack_start(sfx_row, False, False, 0)

        vol_pct = int(round(self._config.sound_volume * 100))
        vol_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vol_box.set_hexpand(True)
        self._volume_adj = Gtk.Adjustment(
            value=vol_pct,
            lower=0,
            upper=100,
            step_increment=1,
            page_increment=5,
            page_size=0,
        )
        self._volume_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self._volume_adj)
        self._volume_scale.set_digits(0)
        self._volume_scale.set_draw_value(False)
        self._volume_scale.set_size_request(160, -1)
        self._volume_scale.set_hexpand(True)
        self._volume_scale.connect("value-changed", self._on_volume_changed)
        self._volume_value_label = Gtk.Label(label=f"{vol_pct}%")
        self._volume_value_label.set_width_chars(5)
        self._volume_value_label.get_style_context().add_class("miku-value-pill")
        vol_box.pack_start(self._volume_scale, True, True, 0)
        vol_box.pack_start(self._volume_value_label, False, False, 0)
        audio_card.pack_start(_make_labeled_row("Volume", vol_box, expand_widget=True), False, False, 0)

        test_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        test_lbl = Gtk.Label(label="Sound Preview")
        test_lbl.set_xalign(0.0)
        test_lbl.get_style_context().add_class("miku-muted")
        test_row.pack_start(test_lbl, True, True, 0)

        for label, event_name in (
            ("Test Meow", "meow"),
            ("Test 39 ♪", "miku39"),
            ("Test Portal", "portal_out"),
        ):
            btn = Gtk.Button(label=label)
            btn.connect("clicked", lambda _w, ev=event_name: self._on_test_sound(ev))
            test_row.pack_end(btn, False, False, 0)
        audio_card.pack_start(test_row, False, False, 0)
        page.pack_start(audio_card, False, False, 0)

        mpris_card = _make_card("Music Integration")
        mpris_row, self._mpris_switch = _make_switch_row(
            "Music Reactive (MPRIS ♪)",
            self._config.mpris_reactive,
            lambda active: self._set_bool_field("mpris_reactive", active),
            subtitle="Spawn floating teal ♪ notes when desktop music players are playing",
        )
        mpris_card.pack_start(mpris_row, False, False, 0)
        page.pack_start(mpris_card, False, False, 0)

        return _wrap_tab_page(page)

    # ------------------------------------------------------------------
    # Tab 4: Hotkeys & Portal
    # ------------------------------------------------------------------

    def _build_hotkeys_tab(self) -> Gtk.ScrolledWindow:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        portal_card = _make_card("Portal & Multi-Monitor Behavior")

        p_anim_row, self._portal_anim_switch = _make_switch_row(
            "Portal Animation",
            self._config.portal_animation,
            lambda active: self._set_bool_field("portal_animation", active),
            subtitle="Animate Miku jumping into and out of a glowing teal portal",
        )
        portal_card.pack_start(p_anim_row, False, False, 0)

        p_hop_row, self._portal_hop_switch = _make_switch_row(
            "Monitor Portal-Hop",
            self._config.portal_monitor_hop,
            lambda active: self._set_bool_field("portal_monitor_hop", active),
            subtitle="Use a portal when crossing between monitors",
        )
        portal_card.pack_start(p_hop_row, False, False, 0)

        p_cur_row, self._spawn_cursor_switch = _make_switch_row(
            "Spawn Near Cursor on Unhide",
            self._config.spawn_near_cursor_on_unhide,
            lambda active: self._set_bool_field("spawn_near_cursor_on_unhide", active),
            subtitle="Open return portal on your cursor's monitor",
        )
        portal_card.pack_start(p_cur_row, False, False, 0)
        page.pack_start(portal_card, False, False, 0)

        hk_card = _make_card("Hide / Unhide Global Hotkey")

        hk_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._hotkey_entry = Gtk.Entry()
        self._hotkey_entry.set_max_length(40)
        self._hotkey_entry.set_width_chars(18)
        self._hotkey_entry.set_text(self._config.hide_hotkey)
        self._hotkey_entry.connect("activate", lambda *_: self._apply_hotkey_clicked())
        self._hotkey_entry.connect("changed", self._on_hotkey_entry_changed)
        apply_hk_btn = Gtk.Button(label="Apply")
        apply_hk_btn.get_style_context().add_class("miku-primary")
        apply_hk_btn.connect("clicked", lambda *_: self._apply_hotkey_clicked())
        hk_box.pack_start(self._hotkey_entry, False, False, 0)
        hk_box.pack_start(apply_hk_btn, False, False, 0)
        hk_card.pack_start(
            _make_labeled_row("Hide/Unhide Hotkey", hk_box, subtitle="Example: Ctrl+Alt+M or Super+M"),
            False,
            False,
            0,
        )

        self._hotkey_status_label = Gtk.Label(label="")
        self._hotkey_status_label.set_xalign(0.0)
        self._hotkey_status_label.set_line_wrap(True)
        self._hotkey_status_label.set_selectable(True)
        self._hotkey_status_label.get_style_context().add_class("miku-muted")
        hk_card.pack_start(self._hotkey_status_label, False, False, 0)

        self._hotkey_helper_info_label = Gtk.Label(label="")
        self._hotkey_helper_info_label.set_xalign(0.0)
        self._hotkey_helper_info_label.set_line_wrap(True)
        self._hotkey_helper_info_label.get_style_context().add_class("miku-muted")
        hk_card.pack_start(self._hotkey_helper_info_label, False, False, 0)

        self._snippet_view = Gtk.TextView()
        self._snippet_view.set_editable(False)
        self._snippet_view.set_cursor_visible(False)
        self._snippet_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._snippet_view.set_left_margin(8)
        self._snippet_view.set_right_margin(8)
        self._snippet_view.set_top_margin(6)
        self._snippet_view.set_bottom_margin(6)
        self._snippet_view.get_style_context().add_class("miku-code-view")
        self._snippet_buffer = self._snippet_view.get_buffer()

        snippet_scroll = Gtk.ScrolledWindow()
        snippet_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        snippet_scroll.set_min_content_height(60)
        if hasattr(snippet_scroll, "set_max_content_height"):
            snippet_scroll.set_max_content_height(92)
        snippet_scroll.get_style_context().add_class("miku-code-scroll")
        snippet_scroll.add(self._snippet_view)
        hk_card.pack_start(snippet_scroll, False, False, 0)

        hk_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        copy_btn = Gtk.Button(label="Copy Snippet")
        copy_btn.connect("clicked", lambda *_: self._copy_snippet_clicked())
        setup_de_btn = Gtk.Button(label="Setup DE Shortcut")
        setup_de_btn.connect("clicked", lambda *_: self._setup_de_shortcut_clicked())
        hk_actions.pack_start(copy_btn, False, False, 0)
        hk_actions.pack_start(setup_de_btn, False, False, 0)
        hk_card.pack_start(hk_actions, False, False, 0)

        page.pack_start(hk_card, False, False, 0)
        return _wrap_tab_page(page)

    # ------------------------------------------------------------------
    # Tab 5: Updates & About
    # ------------------------------------------------------------------

    def _build_updates_tab(self) -> Gtk.ScrolledWindow:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        about_card = _make_card("Installation & Environment")

        self._version_label = Gtk.Label(label=f"v{__version__}")
        self._version_label.get_style_context().add_class("miku-value-pill")
        about_card.pack_start(_make_labeled_row("Version", self._version_label), False, False, 0)

        self._install_summary_label = Gtk.Label(label="Detecting install mode...")
        self._install_summary_label.set_xalign(1.0)
        self._install_summary_label.get_style_context().add_class("miku-muted")
        about_card.pack_start(_make_labeled_row("Install Mode", self._install_summary_label), False, False, 0)

        self._install_path_label = Gtk.Label(label="")
        self._install_path_label.set_xalign(0.0)
        self._install_path_label.set_line_wrap(True)
        self._install_path_label.set_selectable(True)
        self._install_path_label.get_style_context().add_class("miku-muted")
        about_card.pack_start(self._install_path_label, False, False, 0)

        self._gnome_ext_label = Gtk.Label(label="Checking...")
        self._gnome_ext_label.get_style_context().add_class("miku-muted")
        about_card.pack_start(
            _make_labeled_row("GNOME Companion Extension", self._gnome_ext_label),
            False,
            False,
            0,
        )
        page.pack_start(about_card, False, False, 0)

        upd_card = _make_card("In-Device SHA-256 Auto-Updater")

        auto_chk_row, self._auto_check_switch = _make_switch_row(
            "Auto-Check Updates Daily",
            self._config.auto_check_updates,
            lambda active: self._set_bool_field("auto_check_updates", active),
            subtitle="Check GitHub Releases once every 24 hours on startup",
        )
        upd_card.pack_start(auto_chk_row, False, False, 0)

        auto_inst_row, self._auto_install_switch = _make_switch_row(
            "Auto-Install Updates",
            self._config.auto_install_updates,
            lambda active: self._set_bool_field("auto_install_updates", active),
            subtitle="Download, SHA-256 verify, and apply writable updates automatically",
        )
        upd_card.pack_start(auto_inst_row, False, False, 0)

        self._update_status_label = Gtk.Label(label="Ready to check for updates.")
        self._update_status_label.set_xalign(0.0)
        self._update_status_label.set_line_wrap(True)
        self._update_status_label.set_selectable(True)
        self._update_status_label.get_style_context().add_class("miku-muted")
        upd_card.pack_start(self._update_status_label, False, False, 0)

        self._update_progress = Gtk.ProgressBar()
        self._update_progress.set_show_text(True)
        self._update_progress.set_no_show_all(True)
        self._update_progress.hide()
        upd_card.pack_start(self._update_progress, False, False, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._check_updates_btn = Gtk.Button(label="Check for Updates")
        self._check_updates_btn.connect("clicked", lambda *_: self._on_check_updates())
        self._install_update_btn = Gtk.Button(label="Update & Restart Miku")
        self._install_update_btn.get_style_context().add_class("miku-primary")
        self._install_update_btn.connect("clicked", lambda *_: self._on_install_update())
        self._release_link_btn = Gtk.LinkButton(uri="", label="Release Notes")
        self._release_link_btn.set_no_show_all(True)
        self._release_link_btn.hide()

        btn_row.pack_start(self._check_updates_btn, False, False, 0)
        btn_row.pack_start(self._install_update_btn, False, False, 0)
        btn_row.pack_end(self._release_link_btn, False, False, 0)
        upd_card.pack_start(btn_row, False, False, 0)

        page.pack_start(upd_card, False, False, 0)

        clean_card = _make_card("Reset & Uninstall Cleanup", danger=True)

        self._reset_defaults_btn = Gtk.Button(label="Reset to Defaults")
        self._reset_defaults_btn.connect("clicked", lambda *_: self._request_maintenance_confirm("reset"))
        clean_card.pack_start(
            _make_labeled_row(
                "Reset to Factory Defaults",
                self._reset_defaults_btn,
                subtitle="Restore default pet name, size, behavior, sound, and hotkey settings.",
            ),
            False,
            False,
            0,
        )

        clean_card.pack_start(_make_divider(), False, False, 0)

        self._cleanup_data_btn = Gtk.Button(label="Remove Autostart & Config")
        self._cleanup_data_btn.get_style_context().add_class("miku-danger")
        self._cleanup_data_btn.connect("clicked", lambda *_: self._request_maintenance_confirm("cleanup"))
        clean_card.pack_start(
            _make_labeled_row(
                "Remove Autostart & Config",
                self._cleanup_data_btn,
                subtitle="Delete ~/.config/linux-cat-pet, autostart entries, app launcher shortcut, and GNOME hotkey before uninstalling.",
            ),
            False,
            False,
            0,
        )

        self._confirm_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._confirm_box.get_style_context().add_class("miku-confirm-box")
        self._confirm_box.set_no_show_all(True)
        self._confirm_box.hide()

        self._confirm_msg_label = Gtk.Label(label="")
        self._confirm_msg_label.set_xalign(0.0)
        self._confirm_msg_label.set_line_wrap(True)
        self._confirm_msg_label.get_style_context().add_class("miku-muted")
        self._confirm_box.pack_start(self._confirm_msg_label, False, False, 0)

        confirm_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._confirm_cancel_btn = Gtk.Button(label="Cancel")
        self._confirm_cancel_btn.connect("clicked", lambda *_: self._cancel_maintenance_confirm())
        self._confirm_reset_btn = Gtk.Button(label="Confirm Reset")
        self._confirm_reset_btn.get_style_context().add_class("miku-primary")
        self._confirm_reset_btn.set_no_show_all(True)
        self._confirm_reset_btn.hide()
        self._confirm_reset_btn.connect("clicked", lambda *_: self._execute_maintenance_action())
        self._confirm_cleanup_btn = Gtk.Button(label="Confirm Remove Data")
        self._confirm_cleanup_btn.get_style_context().add_class("miku-danger")
        self._confirm_cleanup_btn.set_no_show_all(True)
        self._confirm_cleanup_btn.hide()
        self._confirm_cleanup_btn.connect("clicked", lambda *_: self._execute_maintenance_action())
        confirm_btns.pack_end(self._confirm_cleanup_btn, False, False, 0)
        confirm_btns.pack_end(self._confirm_reset_btn, False, False, 0)
        confirm_btns.pack_end(self._confirm_cancel_btn, False, False, 0)
        self._confirm_box.pack_start(confirm_btns, False, False, 0)
        clean_card.pack_start(self._confirm_box, False, False, 0)

        maint_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._maintenance_status_label = Gtk.Label(label="")
        self._maintenance_status_label.set_xalign(0.0)
        self._maintenance_status_label.set_line_wrap(True)
        self._maintenance_status_label.get_style_context().add_class("miku-muted")
        self._maintenance_status_label.set_no_show_all(True)
        self._maintenance_status_label.hide()

        self._quit_after_cleanup_btn = Gtk.Button(label="Quit Miku")
        self._quit_after_cleanup_btn.set_no_show_all(True)
        self._quit_after_cleanup_btn.hide()
        self._quit_after_cleanup_btn.connect("clicked", lambda *_: self._on_quit_after_cleanup_clicked())
        maint_row.pack_start(self._maintenance_status_label, True, True, 0)
        maint_row.pack_end(self._quit_after_cleanup_btn, False, False, 0)
        clean_card.pack_start(maint_row, False, False, 0)

        page.pack_start(clean_card, False, False, 0)
        return _wrap_tab_page(page)

    # ------------------------------------------------------------------
    # Public Sync & Update APIs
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
        """Synchronize all controls from authoritative backend state without looping saves."""
        self._syncing = True
        try:
            self._config = replace(config)
            self._config.total_pets = max(0, int(total_pets))
            self._config.clamp()
            self._install_info = install_info

            self._refresh_header_title()
            self._pet_name_entry.set_text(self._config.pet_name)
            self._scale_adj.set_value(self._config.scale)
            self._scale_value_label.set_text(f"{self._config.scale:.2f}x")
            self._fps_spin.set_value(self._config.fps)
            self._autostart_switch.set_active(bool(autostart_enabled))
            self._autostart_status_label.hide()
            self._debug_hud_switch.set_active(bool(self._config.debug_hud))
            self._update_milestones(self._config.total_pets)

            self._roam_combo.set_active_id(self._config.roam_mode)
            self._cursor_combo.set_active_id(self._config.cursor_mode)
            self._head_tracking_switch.set_active(bool(self._config.head_tracking))
            self._perch_switch.set_active(bool(self._config.perch_on_windows))
            self._calm_switch.set_active(bool(self._config.calm_mode))
            self._afk_sleep_switch.set_active(bool(getattr(self._config, "afk_sleep_enabled", True)))
            self._ground_shadow_switch.set_active(bool(getattr(self._config, "ground_shadow_enabled", True)))
            self._auto_hide_fs_switch.set_active(bool(self._config.auto_hide_fullscreen))
            self._pomodoro_combo.set_active_id(str(self._config.pomodoro_minutes))

            vol_pct = int(round(self._config.sound_volume * 100))
            self._sound_enabled_switch.set_active(bool(self._config.sound_enabled))
            self._volume_adj.set_value(vol_pct)
            self._volume_value_label.set_text(f"{vol_pct}%")
            self._mpris_switch.set_active(bool(self._config.mpris_reactive))

            self._portal_anim_switch.set_active(bool(self._config.portal_animation))
            self._portal_hop_switch.set_active(bool(self._config.portal_monitor_hop))
            self._spawn_cursor_switch.set_active(bool(self._config.spawn_near_cursor_on_unhide))

            self._cancel_snippet_timer()
            self._hotkey_entry.set_text(self._config.hide_hotkey)
            if hotkey_status:
                low = hotkey_status.lower()
                tone = "warn" if any(t in low for t in ("error", "failed", "invalid", "unavailable")) else "ok"
                self._set_hotkey_status(hotkey_status, tone)
            self._refresh_hotkey_helper(self._config.hide_hotkey)

            mode_label = _INSTALL_MODE_LABELS.get(install_info.mode, install_info.mode)
            writable_txt = "Writable" if install_info.writable else "Read-Only"
            self._install_summary_label.set_text(f"{mode_label} • {install_info.arch} • {writable_txt}")
            path_parts = [f"Path: {install_info.install_path}"]
            if install_info.reason:
                path_parts.append(install_info.reason)
            self._install_path_label.set_text("\n".join(path_parts))

            self._update_gnome_ext_label(gnome_ext_active)
            self._auto_check_switch.set_active(bool(self._config.auto_check_updates))
            self._auto_install_switch.set_active(bool(self._config.auto_install_updates))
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
        """Update auto-updater status readout, progress bar, and button states."""
        self._update_busy = bool(busy)
        if update_info is not None:
            self._update_info = update_info

        self._update_status_label.set_text(status_text)
        low = status_text.lower()
        if any(tok in low for tok in ("fail", "error", "mismatch", "refusing", "cannot")):
            _set_status_tone(self._update_status_label, "err")
        elif (
            (self._update_info is not None and self._update_info.has_update)
            or "up to date" in low
            or "verified" in low
            or "ready" in low
        ):
            _set_status_tone(self._update_status_label, "ok")
        else:
            _set_status_tone(self._update_status_label, "muted")

        if progress_pct >= 0:
            pct = max(0, min(100, int(progress_pct)))
            self._update_progress.set_fraction(pct / 100.0)
            self._update_progress.set_text(f"{pct}%")
            self._update_progress.set_show_text(True)
            self._update_progress.show()
        elif self._update_busy:
            self._update_progress.set_text("Working...")
            self._update_progress.set_show_text(True)
            self._update_progress.pulse()
            self._update_progress.show()
        else:
            self._update_progress.hide()

        if self._update_info is not None and self._update_info.has_update and self._update_info.html_url:
            self._release_link_btn.set_uri(self._update_info.html_url)
            self._release_link_btn.set_label(f"Release {self._update_info.tag}")
            self._release_link_btn.show()
        else:
            self._release_link_btn.hide()

        self._refresh_update_buttons()

    # ------------------------------------------------------------------
    # Internal Handlers & Helpers
    # ------------------------------------------------------------------

    def _emit_config(self, layout_or_fps_changed: bool) -> None:
        self._config.clamp()
        self._on_config_changed(replace(self._config), bool(layout_or_fps_changed))

    def _set_bool_field(self, field_name: str, active: bool) -> None:
        if self._syncing:
            return
        val = bool(active)
        if getattr(self._config, field_name) == val:
            return
        setattr(self._config, field_name, val)
        self._emit_config(False)

    def _refresh_header_title(self) -> None:
        title = f"{self._config.pet_name} — Settings & Preferences"
        self.set_title(title)
        self._header_title.set_text(title)

    def _commit_pet_name(self) -> None:
        if self._syncing:
            return
        cleaned = self._pet_name_entry.get_text().strip()[:24].strip() or "Miku"
        if self._pet_name_entry.get_text() != cleaned:
            prev_sync = self._syncing
            self._syncing = True
            try:
                self._pet_name_entry.set_text(cleaned)
            finally:
                self._syncing = prev_sync
        if cleaned != self._config.pet_name:
            self._config.pet_name = cleaned
            self._refresh_header_title()
            self._emit_config(False)

    def _on_scale_changed(self, scale: Gtk.Scale) -> None:
        val = round(max(0.60, min(2.20, float(scale.get_value()))), 2)
        self._scale_value_label.set_text(f"{val:.2f}x")
        if self._syncing:
            return
        if abs(val - self._config.scale) >= 0.005:
            self._config.scale = val
            self._emit_config(True)

    def _on_fps_changed(self, spin: Gtk.SpinButton) -> None:
        if self._syncing:
            return
        fps = max(15, min(60, int(spin.get_value_as_int())))
        if fps != self._config.fps:
            self._config.fps = fps
            self._emit_config(True)

    def _on_autostart_switched(self, active: bool) -> None:
        if self._syncing:
            return
        desired = bool(active)
        ok = bool(self._on_toggle_autostart(desired))
        if not ok:
            self._syncing = True
            try:
                self._autostart_switch.set_active(not desired)
            finally:
                self._syncing = False
            self._autostart_status_label.set_text("Could not update XDG autostart desktop entry.")
            _set_status_tone(self._autostart_status_label, "warn")
            self._autostart_status_label.show()
        else:
            self._autostart_status_label.hide()

    def _update_milestones(self, total_pets: int) -> None:
        pets = max(0, int(total_pets))
        self._total_pets_badge.set_text(f"Total Pets: {pets}")

        if pets > 0 and pets % 9 == 0:
            self._milestone9_bar.set_fraction(1.0)
            self._milestone9_bar.set_text("9 / 9 — Miku~ ♪ reached! (9 to next)")
        else:
            prog9 = pets % 9
            rem9 = 9 - prog9
            self._milestone9_bar.set_fraction(prog9 / 9.0)
            self._milestone9_bar.set_text(f"{prog9} / 9 ({rem9} left for Miku~ ♪)")

        if pets > 0 and pets % 39 == 0:
            self._milestone39_bar.set_fraction(1.0)
            self._milestone39_bar.set_text("39 / 39 — Miku! 39 ♪ reached! (39 to next)")
        else:
            prog39 = pets % 39
            rem39 = 39 - prog39
            self._milestone39_bar.set_fraction(prog39 / 39.0)
            self._milestone39_bar.set_text(f"{prog39} / 39 ({rem39} left for Miku! 39 ♪)")

    def _on_roam_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._syncing:
            return
        mode = combo.get_active_id()
        if mode and mode != self._config.roam_mode:
            self._config.roam_mode = mode
            self._emit_config(False)

    def _on_cursor_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._syncing:
            return
        mode = combo.get_active_id()
        if mode and mode != self._config.cursor_mode:
            self._config.cursor_mode = mode
            self._emit_config(False)

    def _on_pomodoro_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._syncing:
            return
        raw = combo.get_active_id()
        if raw is None:
            return
        try:
            mins = int(raw)
        except ValueError:
            return
        if mins != self._config.pomodoro_minutes:
            self._config.pomodoro_minutes = mins
            self._emit_config(False)

    def _on_volume_changed(self, scale: Gtk.Scale) -> None:
        pct = max(0, min(100, int(round(scale.get_value()))))
        self._volume_value_label.set_text(f"{pct}%")
        if self._syncing:
            return
        vol = round(pct / 100.0, 2)
        if abs(vol - self._config.sound_volume) >= 0.005:
            self._config.sound_volume = vol
            self._emit_config(False)

    def _set_hotkey_status(self, text: str, tone: str) -> None:
        self._hotkey_status_label.set_text(text)
        _set_status_tone(self._hotkey_status_label, tone)

    def _refresh_hotkey_helper(self, spec: str) -> Dict[str, object]:
        target = spec.strip() or self._config.hide_hotkey or "Ctrl+Alt+M"
        info = get_hotkey_setup_info(target)
        self._last_helper_spec = target

        sess_type = str(info.get("session_type") or "unknown").upper()
        comp = str(info.get("compositor") or "unknown")
        instructions = str(info.get("instructions") or "")
        if info.get("valid", True):
            self._hotkey_helper_info_label.set_text(
                f"Session: {sess_type} ({comp}) — {instructions}"
            )
            _set_status_tone(self._hotkey_helper_info_label, "muted")
        else:
            err = str(info.get("error") or "Invalid hotkey syntax")
            self._hotkey_helper_info_label.set_text(
                f"Hotkey preview fallback ({err}) — {instructions}"
            )
            _set_status_tone(self._hotkey_helper_info_label, "warn")

        snippet = str(info.get("snippet") or info.get("command") or "")
        self._snippet_buffer.set_text(snippet)
        return info

    def _cancel_snippet_timer(self) -> None:
        if self._snippet_timer_id is not None:
            GLib.source_remove(self._snippet_timer_id)
            self._snippet_timer_id = None

    def _on_hotkey_entry_changed(self, _entry: Gtk.Entry) -> None:
        if self._syncing:
            return
        self._cancel_snippet_timer()
        self._snippet_timer_id = GLib.timeout_add(280, self._on_snippet_timer_fire)

    def _on_snippet_timer_fire(self) -> bool:
        self._snippet_timer_id = None
        spec = self._hotkey_entry.get_text().strip() or self._config.hide_hotkey
        self._refresh_hotkey_helper(spec)
        return False

    def _apply_hotkey_clicked(self) -> None:
        self._cancel_snippet_timer()
        spec = self._hotkey_entry.get_text().strip() or "Ctrl+Alt+M"
        ok, msg = self._on_rebind_hotkey(spec)
        self._set_hotkey_status(msg, _tone_from_message(ok, msg))
        info = self._refresh_hotkey_helper(spec)
        if ok and info.get("valid", True):
            canonical = str(info.get("hotkey") or spec)
            self._config.hide_hotkey = canonical

    def _copy_snippet_clicked(self) -> None:
        self._cancel_snippet_timer()
        spec = self._hotkey_entry.get_text().strip() or self._config.hide_hotkey
        if spec != self._last_helper_spec:
            self._refresh_hotkey_helper(spec)
        start, end = self._snippet_buffer.get_bounds()
        snippet = self._snippet_buffer.get_text(start, end, False)
        if not snippet:
            return
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(snippet, -1)
        try:
            clipboard.store()
        except Exception:
            pass
        self._set_hotkey_status("Shortcut snippet copied to clipboard.", "ok")

    def _setup_de_shortcut_clicked(self) -> None:
        self._cancel_snippet_timer()
        spec = self._hotkey_entry.get_text().strip() or self._config.hide_hotkey
        ok, msg = self._on_setup_wayland_hotkey(spec)
        self._set_hotkey_status(msg, _tone_from_message(ok, msg))
        self._refresh_hotkey_helper(spec)

    def _set_maintenance_status(
        self, text: str, *, ok: bool, show_quit: bool = False
    ) -> None:
        self._maintenance_status_label.set_text(text)
        _set_status_tone(self._maintenance_status_label, "ok" if ok else "err")
        if text:
            self._maintenance_status_label.show()
        else:
            self._maintenance_status_label.hide()
        if show_quit:
            self._quit_after_cleanup_btn.show()
        else:
            self._quit_after_cleanup_btn.hide()

    def _request_maintenance_confirm(self, action: str) -> None:
        self._pending_maintenance_action = action
        is_cleanup = action == "cleanup"
        ctx = self._confirm_box.get_style_context()
        if is_cleanup:
            ctx.add_class("miku-confirm-danger")
            self._confirm_msg_label.set_text(
                "Remove ~/.config/linux-cat-pet, autostart entries, app launcher shortcut, and GNOME hotkey? "
                "Exit afterwards so nothing is left on disk."
            )
            self._confirm_reset_btn.hide()
            self._confirm_cleanup_btn.show()
        else:
            ctx.remove_class("miku-confirm-danger")
            self._confirm_msg_label.set_text(
                "Reset all settings (pet name, scale, FPS, behavior, sound, hotkey & counters) to factory defaults?"
            )
            self._confirm_cleanup_btn.hide()
            self._confirm_reset_btn.show()
        self._confirm_msg_label.show()
        self._confirm_cancel_btn.show()
        self._confirm_box.show()
        self._quit_after_cleanup_btn.hide()

    def _cancel_maintenance_confirm(self) -> None:
        self._pending_maintenance_action = None
        self._confirm_box.hide()

    def _execute_maintenance_action(self) -> None:
        action = self._pending_maintenance_action
        self._pending_maintenance_action = None
        self._confirm_box.hide()
        if action == "reset":
            if self._on_reset_defaults is not None:
                ok, msg = self._on_reset_defaults()
            else:
                fresh = PetConfig()
                fresh.clamp()
                save_config(fresh)
                self._config = fresh
                self._emit_config(True)
                self.sync_state(
                    fresh,
                    total_pets=fresh.total_pets,
                    autostart_enabled=bool(self._autostart_switch.get_active()),
                    install_info=self._install_info or InstallInfo("source", "x86_64", Path("/tmp"), False),
                    hotkey_status="",
                )
                ok, msg = True, "Restored all settings to factory defaults."
            self._set_maintenance_status(msg, ok=ok, show_quit=False)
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
                    self._autostart_switch.set_active(False)
                finally:
                    self._syncing = False
            self._set_maintenance_status(
                msg,
                ok=ok,
                show_quit=bool(ok and self._on_quit_app is not None),
            )

    def _on_quit_after_cleanup_clicked(self) -> None:
        if self._on_quit_app is not None:
            self._on_quit_app()

    def _update_gnome_ext_label(self, gnome_ext_active: Optional[bool]) -> None:
        session = detect_linux_session()
        if gnome_ext_active is True:
            self._gnome_ext_label.set_text("Active")
            _set_status_tone(self._gnome_ext_label, "ok")
        elif session.session_type == "wayland" and session.compositor != "gnome":
            self._gnome_ext_label.set_text("Wayland Non-GNOME")
            _set_status_tone(self._gnome_ext_label, "muted")
        elif gnome_ext_active is False:
            if session.session_type == "x11":
                self._gnome_ext_label.set_text("Not Detected (X11)")
                _set_status_tone(self._gnome_ext_label, "muted")
            else:
                self._gnome_ext_label.set_text("Not Detected")
                _set_status_tone(self._gnome_ext_label, "warn")
        else:
            if session.session_type == "x11":
                self._gnome_ext_label.set_text("Not Needed (X11)")
            else:
                self._gnome_ext_label.set_text("Checking...")
            _set_status_tone(self._gnome_ext_label, "muted")

    def _refresh_update_buttons(self) -> None:
        self._check_updates_btn.set_sensitive(not self._update_busy)
        can_install = (
            not self._update_busy
            and self._update_info is not None
            and bool(self._update_info.has_update)
            and bool(self._update_info.asset_url)
            and self._install_info is not None
            and bool(self._install_info.writable)
            and self._install_info.mode in ("appimage", "tarball")
        )
        self._install_update_btn.set_sensitive(can_install)

    def _hide_safely(self) -> None:
        self._commit_pet_name()
        self.hide()

    def _on_delete_event(self, _widget: Gtk.Widget, _event: Gdk.Event) -> bool:
        self._hide_safely()
        return True

    def _on_window_destroy(self, *_args: object) -> None:
        self._cancel_snippet_timer()
