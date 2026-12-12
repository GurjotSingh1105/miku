"""CLI entrypoint and backend auto-selector for Linux Desktop Cat Pet."""

from __future__ import annotations

import argparse
import ctypes
import inspect
import os
import sys
import threading
from pathlib import Path

from .config import POMODORO_INTERVALS, PetConfig, load_config, record_daily_visit, save_config
from .platform_linux import detect_linux_session, send_ipc_command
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
    p.add_argument("--call", action="store_true", help="Call Miku to your cursor (or send to running instance)")
    p.add_argument("--jam", action="store_true", help="Trigger Miku 39 ♪ celebration (or send to running instance)")
    p.add_argument("--toss-ball", action="store_true", help="Toss a bouncy red yarn ball (or send to running instance)")
    p.add_argument("--treat", action="store_true", help="Toss a fish treat snack (or send to running instance)")
    p.add_argument("--stretch", action="store_true", help="Tell Miku to stretch (or send to running instance)")
    p.add_argument("--toggle-hide", action="store_true", help="Toggle Miku portal hide/show (or send to running instance)")
    p.add_argument("--hide", action="store_true", help="Hide Miku into her portal (or send to running instance)")
    p.add_argument("--show", action="store_true", help="Show Miku out of her portal (or send to running instance)")
    p.add_argument("--settings", action="store_true", help="Open Miku settings window (or send to running instance)")
    p.add_argument("--sound", action="store_true", help="Enable soft synthesized cat sound effects")
    p.add_argument(
        "--pomodoro",
        type=int,
        choices=POMODORO_INTERVALS,
        default=None,
        help="Pomodoro stretch break reminder interval in minutes (0, 25, or 45)",
    )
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


def _collect_ipc_commands(args: argparse.Namespace) -> list[str]:
    cmds: list[str] = []
    if args.call:
        cmds.append("call")
    if args.jam:
        cmds.append("jam")
    if args.toss_ball:
        cmds.append("toss")
    if getattr(args, "treat", False):
        cmds.append("treat")
    if args.stretch:
        cmds.append("stretch")
    if getattr(args, "toggle_hide", False):
        cmds.append("toggle_hide")
    if getattr(args, "hide", False):
        cmds.append("hide")
    if getattr(args, "show", False):
        cmds.append("show")
    if getattr(args, "settings", False):
        cmds.append("settings")
    return cmds


def _run_with_initial_ipc(runner, library: SpriteLibrary, config: PetConfig, ipc_cmds: list[str]) -> int:
    """Run backend entrypoint, forwarding queued initial commands directly or over IPC."""
    if not ipc_cmds:
        return runner(library, config)

    try:
        params = inspect.signature(runner).parameters
        supports_initial = (
            "initial_commands" in params
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        )
    except (TypeError, ValueError):
        supports_initial = False

    if supports_initial:
        return runner(library, config, initial_commands=ipc_cmds)

    ev = threading.Event()

    def _dispatch_initial() -> None:
        for _ in range(30):
            if ev.is_set():
                return
            if send_ipc_command(ipc_cmds[0]):
                for cmd in ipc_cmds[1:]:
                    send_ipc_command(cmd)
                return
            ev.wait(0.08)

    ipc_thread = threading.Thread(target=_dispatch_initial, name="miku-init-ipc", daemon=True)
    ipc_thread.start()

    try:
        return runner(library, config)
    finally:
        ev.set()
        ipc_thread.join(timeout=0.15)


def _set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "GurjotSingh1105.MikuDesktopCat"
        )
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    _set_windows_app_id()
    args = parse_args(argv)
    ipc_cmds = _collect_ipc_commands(args)
    if ipc_cmds and send_ipc_command(ipc_cmds[0]):
        for cmd in ipc_cmds[1:]:
            send_ipc_command(cmd)
        return 0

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
    if args.sound:
        config.sound_enabled = True
    if args.pomodoro is not None:
        config.pomodoro_minutes = args.pomodoro
    config.clamp()
    if record_daily_visit(config):
        save_config(config)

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
        return _run_with_initial_ipc(run_wayland_app, library, config, ipc_cmds)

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
    return _run_with_initial_ipc(run_qt_app, library, config, ipc_cmds)


if __name__ == "__main__":
    raise SystemExit(main())
