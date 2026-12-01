"""CLI entrypoint and backend auto-selector for Linux Desktop Cat Pet."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .config import PetConfig, load_config
from .platform_linux import detect_linux_session
from .sprites import SpriteLibrary


def _can_use_wayland_gtk() -> bool:
    try:
        import gi  # type: ignore

        gi.require_version("Gtk", "3.0")
        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell  # type: ignore  # noqa: F401
        return True
    except Exception:
        return False


def _can_use_qt() -> bool:
    for mod in ("PySide6", "PyQt6"):
        try:
            __import__(mod)
            return True
        except Exception:
            continue
    return False


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Miku — Interactive Linux Desktop Cat Pet")
    p.add_argument("--name", type=str, default=None, help="Pet display name (default: Miku)")
    p.add_argument("--backend", choices=("auto", "qt", "wayland"), default=None, help="Display backend")
    p.add_argument("--scale", type=float, default=None, help="Sprite display scale (0.6 - 2.2)")
    p.add_argument("--roam", choices=("fullscreen", "taskbar"), default=None, help="Roaming area")
    p.add_argument("--cursor-mode", choices=("playful", "chase", "ignore"), default=None, help="Mouse cursor interaction mode")
    p.add_argument("--calm", action="store_true", help="Calm mode (fewer zoomies, more napping)")
    p.add_argument("--debug-hud", action="store_true", help="Show debug state & coordinates overlay")
    p.add_argument("--assets-dir", type=Path, default=None, help="Override assets directory")
    return p.parse_args(argv)


def choose_backend(requested: str) -> str:
    session = detect_linux_session()
    if requested == "wayland":
        return "wayland"
    if requested == "qt":
        return "qt"

    # Auto selection
    if session.os_name == "linux" and session.session_type == "wayland":
        if session.compositor in ("hyprland", "sway", "kde", "unknown") and _can_use_wayland_gtk():
            return "wayland"
    if _can_use_qt():
        return "qt"
    if _can_use_wayland_gtk():
        return "wayland"
    return "qt"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config: PetConfig = load_config()

    if args.name is not None:
        config.pet_name = args.name
    if args.backend is not None:
        config.backend = args.backend
    if args.scale is not None:
        config.scale = args.scale
    if args.roam is not None:
        config.roam_mode = args.roam
    if args.cursor_mode is not None:
        config.cursor_mode = args.cursor_mode
    if args.calm:
        config.calm_mode = True
    if args.debug_hud:
        config.debug_hud = True
    config.clamp()

    library = SpriteLibrary(args.assets_dir)
    backend = choose_backend(config.backend)
    session = detect_linux_session()

    if backend == "wayland":
        if not _can_use_wayland_gtk():
            print(
                "Error: Wayland native backend requires PyGObject (python3-gi) and gtk-layer-shell.",
                file=sys.stderr,
            )
            return 1
        from .backend_wayland_gtk import run_wayland_app
        return run_wayland_app(library, config)

    # Qt backend: force XCB (XWayland) on Wayland sessions so global move() & QCursor.pos() work!
    if session.os_name == "linux" and session.session_type == "wayland":
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

    if not _can_use_qt():
        print(
            "Error: Qt backend requires PySide6 or PyQt6.\n"
            "Install with: pip install PySide6  (or sudo apt install python3-pyqt6)",
            file=sys.stderr,
        )
        return 1

    from .backend_qt import run_qt_app
    return run_qt_app(library, config)


if __name__ == "__main__":
    raise SystemExit(main())
