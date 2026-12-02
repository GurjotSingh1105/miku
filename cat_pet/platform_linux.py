"""Linux desktop integration: X11 EWMH hints, ShapeInput click-through, window/music probing, IPC, autostart, and Wayland helpers."""

from __future__ import annotations

import ast
import ctypes
import ctypes.util
import hashlib
import hmac
import inspect
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .brain import ScreenBounds


_DEFAULT_RELEASE_API_URL = "https://api.github.com/repos/GurjotSingh1105/miku/releases/latest"
_DEFAULT_RELEASE_PAGE_URL = "https://github.com/GurjotSingh1105/miku/releases/latest"
_GNOME_COMPANION_DEST = "org.miku.DesktopCompanion"
_GNOME_COMPANION_PATH = "/org/miku/DesktopCompanion"
_GNOME_COMPANION_IFACE = "org.miku.DesktopCompanion"

_X11_KEY_PRESS = 2
_X11_BAD_ACCESS = 10
_X11_SHIFT_MASK = 0x01
_X11_LOCK_MASK = 0x02
_X11_CONTROL_MASK = 0x04
_X11_MOD1_MASK = 0x08
_X11_MOD2_MASK = 0x10
_X11_MOD4_MASK = 0x40
_X11_LOCK_VARIANTS = (0x00, _X11_LOCK_MASK, _X11_MOD2_MASK, _X11_LOCK_MASK | _X11_MOD2_MASK)

_MAX_UPDATE_DOWNLOAD_BYTES = 512 * 1024 * 1024
_MAX_CHECKSUM_BYTES = 262144

_GIO_CHECKED = False
_GIO_MOD: object = None
_GIO_BUS: object = None


@dataclass(frozen=True)
class SessionInfo:
    os_name: str
    session_type: str      # "x11", "wayland", or ""
    desktop: str
    compositor: str        # "hyprland", "sway", "kde", "gnome", "xfce", "unknown"


@dataclass(frozen=True)
class WindowRect:
    """Focused window geometry in virtual desktop coordinates."""

    x: int
    y: int
    width: int
    height: int
    window_id: int = 0
    title: str = ""


def detect_linux_session() -> SessionInfo:
    os_name = platform.system().lower()
    session_type = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").strip().lower()

    if not session_type and os_name == "linux":
        if os.environ.get("WAYLAND_DISPLAY"):
            session_type = "wayland"
        elif os.environ.get("DISPLAY"):
            session_type = "x11"

    compositor = "unknown"
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        compositor = "hyprland"
    elif os.environ.get("SWAYSOCK"):
        compositor = "sway"
    elif os.environ.get("KDE_FULL_SESSION") or "kde" in desktop or "plasma" in desktop:
        compositor = "kde"
    elif "gnome" in desktop or os.environ.get("GNOME_DESKTOP_SESSION_ID"):
        compositor = "gnome"
    elif "xfce" in desktop:
        compositor = "xfce"
    elif "cinnamon" in desktop:
        compositor = "cinnamon"
    elif "mate" in desktop:
        compositor = "mate"

    return SessionInfo(
        os_name=os_name,
        session_type=session_type,
        desktop=desktop,
        compositor=compositor,
    )


def compute_screen_bounds(
    geom: Tuple[int, int, int, int],
    avail: Tuple[int, int, int, int],
    taskbar_offset_px: int = 3,
) -> ScreenBounds:
    """
    Derive cat screen roaming bounds and taskbar perch Y from full screen
    geometry (x, y, w, h) and desktop available workarea (x, y, w, h).
    """
    gx, gy, gw, gh = geom
    ax, ay, aw, ah = avail

    screen_bottom = gy + gh
    avail_bottom = ay + ah
    bottom_panel_h = screen_bottom - avail_bottom
    top_panel_h = ay - gy

    top_panel_y: Optional[int] = None
    if bottom_panel_h >= 18:
        # Standard bottom taskbar / dock (KDE Plasma, XFCE, Mint, Dash-to-Dock, etc.)
        taskbar_y = avail_bottom + taskbar_offset_px
    elif top_panel_h >= 18:
        # Top bar desktop (default GNOME / Waybar top) — perch at screen bottom edge
        taskbar_y = screen_bottom - 2
        top_panel_y = ay + taskbar_offset_px
    else:
        # Auto-hide dock or minimal WM
        taskbar_y = screen_bottom - 4

    taskbar_y = max(gy + 80, min(screen_bottom - 1, taskbar_y))
    return ScreenBounds(
        left=gx,
        top=gy,
        right=gx + gw,
        bottom=screen_bottom,
        taskbar_y=taskbar_y,
        top_panel_y=top_panel_y,
    )


def build_virtual_screen_bounds(
    monitors: Sequence[Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]],
    taskbar_offset_px: int = 3,
    primary_index: int = 0,
) -> Tuple[Tuple[int, int, int, int], int, List[Tuple[int, int, int, int, int, Optional[int]]]]:
    """
    Combine multiple monitor (geometry, workarea) pairs into a virtual bounding rect,
    primary monitor taskbar_y, and per-monitor tuples
    `(left, top, right, bottom, taskbar_y, top_panel_y)`.
    """
    if not monitors:
        return ((0, 0, 1920, 1080), 1036, [])

    per_mon: List[Tuple[int, int, int, int, int, Optional[int]]] = []
    for geom, avail in monitors:
        sb = compute_screen_bounds(geom, avail, taskbar_offset_px=taskbar_offset_px)
        per_mon.append((sb.left, sb.top, sb.right, sb.bottom, sb.taskbar_y, sb.top_panel_y))

    v_left = min(m[0] for m in per_mon)
    v_top = min(m[1] for m in per_mon)
    v_right = max(m[2] for m in per_mon)
    v_bottom = max(m[3] for m in per_mon)
    p_idx = primary_index if 0 <= primary_index < len(per_mon) else 0
    primary_taskbar_y = per_mon[p_idx][4]
    return ((v_left, v_top, v_right, v_bottom), primary_taskbar_y, per_mon)


_DESKTOP_SHELL_TITLES = frozenset({
    "desktop",
    "xfdesktop",
    "plasmashell",
    "gnome-shell",
    "nemo-desktop",
    "pcmanfm-desktop",
    "caja-desktop",
    "nautilus-desktop",
})


def is_window_fullscreen(win: Optional[WindowRect], bounds: ScreenBounds) -> bool:
    """
    Return True when a real application window covers >= (mon.width - 2) x (mon.height - 2)
    of its MonitorRect, ignoring desktop shell windows.
    """
    if win is None or win.width <= 0 or win.height <= 0:
        return False

    title_norm = (win.title or "").strip().lower()
    if title_norm:
        if (
            title_norm in _DESKTOP_SHELL_TITLES
            or title_norm.startswith(("desktop @", "desktop — plasma", "desktop - plasma"))
            or any(tok in title_norm for tok in ("xfdesktop", "plasmashell", "gnome-shell"))
        ):
            return False

    if bounds.monitors:
        mon_rects: Tuple[Tuple[int, int, int, int], ...] = tuple(
            (m.left, m.top, m.right, m.bottom) for m in bounds.monitors
        )
    else:
        mon_rects = ((bounds.left, bounds.top, bounds.right, bounds.bottom),)

    wx1, wy1 = win.x, win.y
    wx2, wy2 = win.x + win.width, win.y + win.height
    cx = wx1 + win.width * 0.5
    cy = wy1 + win.height * 0.5

    chosen: Optional[Tuple[int, int, int, int]] = None
    for mr in mon_rects:
        if mr[0] <= cx < mr[2] and mr[1] <= cy < mr[3]:
            chosen = mr
            break

    if chosen is None:
        best_area = 0
        for mr in mon_rects:
            iw = min(wx2, mr[2]) - max(wx1, mr[0])
            ih = min(wy2, mr[3]) - max(wy1, mr[1])
            if iw > 0 and ih > 0 and iw * ih > best_area:
                best_area = iw * ih
                chosen = mr

    if chosen is None:
        return False

    mon_w = chosen[2] - chosen[0]
    mon_h = chosen[3] - chosen[1]
    if mon_w <= 2 or mon_h <= 2:
        return False

    inter_w = min(wx2, chosen[2]) - max(wx1, chosen[0])
    inter_h = min(wy2, chosen[3]) - max(wy1, chosen[1])
    return inter_w >= (mon_w - 2) and inter_h >= (mon_h - 2)


# ---------------------------------------------------------------------------
# Shared subprocess, IPC, and GNOME companion DBus helpers
# ---------------------------------------------------------------------------


def _frozen_bundle_prefixes(env: Mapping[str, str]) -> List[str]:
    """Return normalized root paths belonging to a PyInstaller/AppImage bundle."""
    prefixes: List[str] = []
    meipass = getattr(sys, "_MEIPASS", None)
    appdir = str(env.get("APPDIR", "")).strip()
    for cand in (meipass, appdir):
        if cand:
            norm = os.path.normpath(str(cand))
            if norm and norm != os.sep:
                prefixes.append(norm)
    if getattr(sys, "frozen", False):
        exe_dir = os.path.normpath(os.path.dirname(sys.executable))
        if exe_dir and exe_dir != os.sep:
            prefixes.append(exe_dir)
    return prefixes


def _path_matches_prefixes(entry: str, prefixes: Sequence[str]) -> bool:
    """Return True if *entry* equals or sits beneath any directory in *prefixes*."""
    norm = os.path.normpath(entry)
    return any(norm == p or norm.startswith(p + os.sep) for p in prefixes)


def _strip_prefixed_paths(cur: str, prefixes: Sequence[str]) -> Optional[str]:
    """Filter bundle-owned directories out of a PATH-style environment variable."""
    if not cur:
        return None
    if os.pathsep in cur:
        sep = os.pathsep
    elif os.name == "nt" and not cur.startswith("/") and (
        ":" not in cur or (len(cur) >= 2 and cur[1] == ":" and cur[0].isalpha())
    ):
        sep = os.pathsep
    else:
        sep = ":"
    kept = [entry for entry in cur.split(sep) if entry and not _path_matches_prefixes(entry, prefixes)]
    return sep.join(kept) if kept else None


def _clean_subprocess_env() -> Dict[str, str]:
    """
    Return an environment dict safe for external system helpers (`gdbus`,
    `dbus-send`, `swaymsg`), restoring `LD_LIBRARY_PATH` from `LD_LIBRARY_PATH_ORIG`
    and stripping PyInstaller `_MEIPASS` / AppImage `APPDIR` library paths.
    """
    env = os.environ.copy()
    if "LD_LIBRARY_PATH_ORIG" in env:
        orig = env["LD_LIBRARY_PATH_ORIG"]
        if orig:
            env["LD_LIBRARY_PATH"] = orig
        else:
            env.pop("LD_LIBRARY_PATH", None)

    cur = env.get("LD_LIBRARY_PATH", "")
    bad_prefixes = _frozen_bundle_prefixes(env)
    if not cur or not bad_prefixes:
        return env

    cleaned = _strip_prefixed_paths(cur, bad_prefixes)
    if cleaned:
        env["LD_LIBRARY_PATH"] = cleaned
    else:
        env.pop("LD_LIBRARY_PATH", None)
    return env


def clean_relaunch_env() -> Dict[str, str]:
    """
    Build a clean environment for relaunching an updated AppImage/tarball binary,
    removing bundle-scoped paths (`_MEIPASS2`, `APPDIR`, Qt plugins, Python/GTK
    bundle dirs) so the restarted process never inherits stale runtime mounts.
    """
    env = _clean_subprocess_env()
    bad_prefixes = _frozen_bundle_prefixes(env)
    for transient in ("_MEIPASS", "_MEIPASS2", "APPDIR"):
        env.pop(transient, None)
    if bad_prefixes:
        for var in (
            "QT_PLUGIN_PATH",
            "QT_QPA_PLATFORM_PLUGIN_PATH",
            "QML2_IMPORT_PATH",
            "PYTHONHOME",
            "PYTHONPATH",
            "GDK_PIXBUF_MODULE_FILE",
            "GI_TYPELIB_PATH",
        ):
            val = env.get(var, "")
            if not val:
                continue
            cleaned = _strip_prefixed_paths(val, bad_prefixes)
            if cleaned:
                env[var] = cleaned
            else:
                env.pop(var, None)
    return env


def _run_short_subprocess(
    args: Sequence[str],
    timeout: float,
    on_proc: Optional[Callable[[Optional[subprocess.Popen[bytes]]], None]] = None,
) -> Optional[str]:
    """Run a short-lived subprocess and always reap it cleanly (zero zombies)."""
    try:
        proc = subprocess.Popen(
            list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            env=_clean_subprocess_env(),
        )
    except OSError:
        return None

    if on_proc is not None:
        on_proc(proc)
    try:
        out, _ = proc.communicate(timeout=timeout)
        if proc.returncode != 0:
            return None
        return out.decode("utf-8", errors="ignore")
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.communicate()
        except Exception:
            pass
        return None
    except Exception:
        try:
            proc.kill()
            proc.wait()
        except Exception:
            pass
        return None
    finally:
        if on_proc is not None:
            on_proc(None)


def _find_hyprland_socket() -> Optional[Path]:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    xdg_rt = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not sig or not xdg_rt:
        return None
    cand = Path(xdg_rt) / "hypr" / sig / ".socket.sock"
    return cand if cand.exists() else None


def _query_hyprland_ipc(
    sock_path: Path,
    command: bytes,
    timeout: float = 0.05,
    max_bytes: int = 65536,
) -> object:
    """Query Hyprland UNIX socket and decode its JSON reply."""
    af_unix = getattr(socket, "AF_UNIX", None)
    if af_unix is None:
        raise OSError("AF_UNIX unavailable")
    chunks: List[bytes] = []
    total = 0
    with socket.socket(af_unix, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(sock_path))
        s.sendall(command)
        while total < max_bytes:
            chunk = s.recv(min(4096, max_bytes - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    raw = b"".join(chunks).decode("utf-8", errors="ignore").strip()
    if not raw:
        return {}
    return json.loads(raw)


_GVARIANT_TOKEN_RE = re.compile(
    r"""('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")|\b(true|false)\b|\b(?:int16|uint16|int32|uint32|int64|uint64|byte|double)\s+"""
)


def _gvariant_to_python_literal(text: str) -> str:
    def _repl(m: re.Match[str]) -> str:
        if m.group(1) is not None:
            return m.group(1)
        if m.group(2) is not None:
            return "True" if m.group(2) == "true" else "False"
        return ""

    return _GVARIANT_TOKEN_RE.sub(_repl, text.strip())


def _unwrap_single_tuple(val: object) -> object:
    if isinstance(val, tuple) and len(val) == 1 and isinstance(val[0], tuple):
        return val[0]
    return val


def _parse_gvariant_tuple(text: str) -> Optional[object]:
    cleaned = _gvariant_to_python_literal(text)
    if not cleaned:
        return None
    try:
        parsed = ast.literal_eval(cleaned)
    except Exception:
        return None
    return _unwrap_single_tuple(parsed)


def _get_gio_bus() -> Tuple[object, object]:
    global _GIO_CHECKED, _GIO_MOD, _GIO_BUS
    if not _GIO_CHECKED:
        _GIO_CHECKED = True
        try:
            import gi  # type: ignore

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio  # type: ignore

            _GIO_MOD = Gio
            _GIO_BUS = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            _GIO_MOD = None
            _GIO_BUS = None
    return _GIO_MOD, _GIO_BUS


def _query_gnome_companion(method: str, timeout: float = 0.05) -> Tuple[bool, Optional[object]]:
    """
    Query optional org.miku.DesktopCompanion DBus service on GNOME Wayland.
    Returns (service_responded, unpacked_value). Never activates missing service.
    """
    if platform.system().lower() != "linux":
        return False, None

    gio_mod, bus = _get_gio_bus()
    if gio_mod is not None and bus is not None:
        try:
            res = bus.call_sync(
                _GNOME_COMPANION_DEST,
                _GNOME_COMPANION_PATH,
                _GNOME_COMPANION_IFACE,
                method,
                None,
                None,
                gio_mod.DBusCallFlags.NO_AUTO_START,
                max(10, int(timeout * 1000)),
                None,
            )
            return True, _unwrap_single_tuple(res.unpack())
        except Exception:
            return False, None

    gdbus = shutil.which("gdbus")
    if not gdbus:
        return False, None
    out = _run_short_subprocess(
        [
            gdbus,
            "call",
            "--session",
            "--dest",
            _GNOME_COMPANION_DEST,
            "--object-path",
            _GNOME_COMPANION_PATH,
            "--method",
            f"{_GNOME_COMPANION_IFACE}.{method}",
        ],
        timeout=max(0.08, timeout),
    )
    if out is None:
        return False, None
    parsed = _parse_gvariant_tuple(out)
    if parsed is None:
        return False, None
    return True, parsed


def is_gnome_extension_active(timeout: float = 0.25) -> bool:
    """
    Check session DBus cleanly for `org.miku.DesktopCompanion` availability
    without blocking or raising on Windows / non-GNOME desktops.
    """
    if platform.system().lower() != "linux":
        return False
    try:
        sess = detect_linux_session()
        if sess.compositor not in ("gnome", "unknown"):
            return False
        ok, _ = _query_gnome_companion("GetCursorPos", timeout=max(0.05, float(timeout)))
        return bool(ok)
    except Exception:
        return False


def _unwrap_gnome_payload(val: object) -> object:
    if isinstance(val, tuple) and len(val) == 1:
        if isinstance(val[0], str):
            try:
                return json.loads(val[0])
            except Exception:
                return None
        if isinstance(val[0], dict):
            return val[0]
    return val


def _parse_gnome_cursor_result(val: object) -> Optional[Tuple[int, int]]:
    val = _unwrap_gnome_payload(val)
    if isinstance(val, dict) and "x" in val and "y" in val:
        try:
            return (int(val["x"]), int(val["y"]))
        except (TypeError, ValueError):
            return None
    if isinstance(val, (tuple, list)) and len(val) >= 2:
        try:
            return (int(val[0]), int(val[1]))
        except (TypeError, ValueError):
            return None
    return None


def _parse_gnome_window_result(val: object) -> Optional[WindowRect]:
    val = _unwrap_gnome_payload(val)
    if isinstance(val, dict):
        try:
            w = int(val.get("width", 0))
            h = int(val.get("height", 0))
            if w <= 0 or h <= 0:
                return None
            return WindowRect(
                x=int(val.get("x", 0)),
                y=int(val.get("y", 0)),
                width=w,
                height=h,
                window_id=int(val.get("window_id", 0) or 0),
                title=str(val.get("title", ""))[:120],
            )
        except (TypeError, ValueError):
            return None
    if isinstance(val, (tuple, list)) and len(val) >= 4:
        try:
            x, y, w, h = int(val[0]), int(val[1]), int(val[2]), int(val[3])
        except (TypeError, ValueError):
            return None
        win_id = 0
        title = ""
        if len(val) >= 5:
            extra = val[4]
            if isinstance(extra, bool):
                if not extra:
                    return None
            elif isinstance(extra, int):
                win_id = int(extra)
            elif isinstance(extra, str):
                title = extra[:120]
        if len(val) >= 6 and isinstance(val[5], str):
            title = val[5][:120]
        if w <= 0 or h <= 0:
            return None
        return WindowRect(x=x, y=y, width=w, height=h, window_id=win_id, title=title)
    return None


# ---------------------------------------------------------------------------
# X11 ctypes overlay & active-window helpers
# ---------------------------------------------------------------------------


class _XRectangle(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("width", ctypes.c_ushort),
        ("height", ctypes.c_ushort),
    ]


class _XClientMessageData(ctypes.Union):
    _fields_ = [
        ("b", ctypes.c_char * 20),
        ("s", ctypes.c_short * 10),
        ("l", ctypes.c_long * 5),
    ]


class _XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", _XClientMessageData),
    ]


class _XErrorEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("resourceid", ctypes.c_ulong),
        ("serial", ctypes.c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]


class _XKeyEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("root", ctypes.c_ulong),
        ("subwindow", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("x_root", ctypes.c_int),
        ("y_root", ctypes.c_int),
        ("state", ctypes.c_uint),
        ("keycode", ctypes.c_uint),
        ("same_screen", ctypes.c_int),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xkey", _XKeyEvent),
        ("pad", ctypes.c_long * 24),
    ]


_X11_ERR_CALLBACK_TYPE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def _load_x11_lib(with_xext: bool = False) -> Tuple[Optional[ctypes.CDLL], Optional[ctypes.CDLL]]:
    """Load libX11 (and optionally libXext) with shared ctypes prototypes."""
    if platform.system().lower() != "linux" or not os.environ.get("DISPLAY"):
        return None, None
    try:
        lib_x11_name = ctypes.util.find_library("X11") or "libX11.so.6"
        x11 = ctypes.cdll.LoadLibrary(lib_x11_name)

        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XChangeProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
        ]
        x11.XChangeProperty.restype = ctypes.c_int
        x11.XSendEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
            ctypes.c_long, ctypes.c_void_p,
        ]
        x11.XSendEvent.restype = ctypes.c_int
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XFlush.restype = ctypes.c_int
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XCloseDisplay.restype = ctypes.c_int

        x11.XGetWindowProperty.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_long,
            ctypes.c_long,
            ctypes.c_int,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        x11.XGetWindowProperty.restype = ctypes.c_int
        x11.XFree.argtypes = [ctypes.c_void_p]
        x11.XFree.restype = ctypes.c_int
        x11.XGetGeometry.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
        ]
        x11.XGetGeometry.restype = ctypes.c_int
        x11.XTranslateCoordinates.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong),
        ]
        x11.XTranslateCoordinates.restype = ctypes.c_int
        x11.XSetErrorHandler.argtypes = [ctypes.c_void_p]
        x11.XSetErrorHandler.restype = ctypes.c_void_p
        x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x11.XStringToKeysym.restype = ctypes.c_ulong
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        x11.XGrabKey.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ]
        x11.XGrabKey.restype = ctypes.c_int
        x11.XUngrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong]
        x11.XUngrabKey.restype = ctypes.c_int
        x11.XPending.argtypes = [ctypes.c_void_p]
        x11.XPending.restype = ctypes.c_int
        x11.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        x11.XNextEvent.restype = ctypes.c_int
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XSync.restype = ctypes.c_int

        xext: Optional[ctypes.CDLL] = None
        if with_xext:
            lib_xext_name = ctypes.util.find_library("Xext") or "libXext.so.6"
            xext = ctypes.cdll.LoadLibrary(lib_xext_name)
            xext.XShapeCombineRectangles.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                ctypes.c_int, ctypes.c_int,
                ctypes.POINTER(_XRectangle), ctypes.c_int,
                ctypes.c_int, ctypes.c_int,
            ]
        return x11, xext
    except Exception:
        return None, None


class X11OverlayHelper:
    """
    Zero-dependency X11 helper (via ctypes) for:
    1. Always-on-top, sticky across workspaces, skip taskbar & pager (_NET_WM_STATE).
    2. Pixel-accurate ShapeInput click-through so transparent pixels never intercept clicks.
    """

    SHAPE_SET = 0
    SHAPE_INPUT = 2
    YX_BANDED = 3
    PROP_MODE_REPLACE = 0
    CLIENT_MESSAGE = 33
    SUBSTRUCTURE_REDIRECT_MASK = 1 << 20
    SUBSTRUCTURE_NOTIFY_MASK = 1 << 19

    def __init__(self) -> None:
        self._available = False
        self._dpy = None
        self._root = 0
        self._x11 = None
        self._xext = None
        self._atoms: dict[str, int] = {}
        self._last_rects_sig: Optional[Tuple[Tuple[int, int, int, int], ...]] = None

        x11, xext = _load_x11_lib(with_xext=True)
        if x11 is None or xext is None:
            return
        try:
            dpy = x11.XOpenDisplay(None)
            if not dpy:
                return
            self._x11 = x11
            self._xext = xext
            self._dpy = dpy
            self._root = x11.XDefaultRootWindow(dpy)
            self._available = True
        except Exception:
            self._available = False

    @property
    def available(self) -> bool:
        return self._available

    def _atom(self, name: str) -> int:
        if name not in self._atoms and self._x11 and self._dpy:
            self._atoms[name] = int(self._x11.XInternAtom(self._dpy, name.encode("ascii"), 0))
        return self._atoms.get(name, 0)

    def apply_overlay_hints(self, win_id: int) -> None:
        """Mark X11 window always-on-top, sticky across virtual desktops, and hidden from taskbars."""
        if not self._available or not win_id:
            return
        try:
            net_wm_state = self._atom("_NET_WM_STATE")
            xa_atom = 4
            desired = [
                self._atom("_NET_WM_STATE_ABOVE"),
                self._atom("_NET_WM_STATE_STICKY"),
                self._atom("_NET_WM_STATE_SKIP_TASKBAR"),
                self._atom("_NET_WM_STATE_SKIP_PAGER"),
            ]
            desired = [a for a in desired if a]
            if net_wm_state and desired:
                arr = (ctypes.c_ulong * len(desired))(*desired)
                self._x11.XChangeProperty(
                    self._dpy,
                    ctypes.c_ulong(win_id),
                    ctypes.c_ulong(net_wm_state),
                    ctypes.c_ulong(xa_atom),
                    32,
                    self.PROP_MODE_REPLACE,
                    arr,
                    len(desired),
                )
                # Also send _NET_WM_STATE_ADD client messages for mapped windows
                for i in range(0, len(desired), 2):
                    ev = _XClientMessageEvent()
                    ev.type = self.CLIENT_MESSAGE
                    ev.send_event = 1
                    ev.display = self._dpy
                    ev.window = win_id
                    ev.message_type = net_wm_state
                    ev.format = 32
                    ev.data.l[0] = 1  # _NET_WM_STATE_ADD
                    ev.data.l[1] = desired[i]
                    ev.data.l[2] = desired[i + 1] if i + 1 < len(desired) else 0
                    ev.data.l[3] = 2  # source indication: pager/direct
                    self._x11.XSendEvent(
                        self._dpy,
                        ctypes.c_ulong(self._root),
                        0,
                        self.SUBSTRUCTURE_REDIRECT_MASK | self.SUBSTRUCTURE_NOTIFY_MASK,
                        ctypes.byref(ev),
                    )
            self._x11.XFlush(self._dpy)
        except Exception:
            pass

    def set_input_rects(self, win_id: int, rects: Sequence[Tuple[int, int, int, int]]) -> None:
        """
        Restrict pointer input strictly to `rects` (widget-local x, y, w, h)
        via XShape ShapeInput while leaving full RGBA rendering intact.
        """
        if not self._available or not win_id:
            return
        sig = tuple(rects)
        if sig == self._last_rects_sig:
            return
        self._last_rects_sig = sig
        try:
            if not rects:
                c_rects = (_XRectangle * 1)(_XRectangle(0, 0, 1, 1))
                n = 0
            else:
                c_rects = (_XRectangle * len(rects))(
                    *(_XRectangle(int(x), int(y), max(1, int(w)), max(1, int(h))) for x, y, w, h in rects)
                )
                n = len(rects)
            self._xext.XShapeCombineRectangles(
                self._dpy,
                ctypes.c_ulong(win_id),
                self.SHAPE_INPUT,
                0,
                0,
                c_rects,
                n,
                self.SHAPE_SET,
                self.YX_BANDED,
            )
            self._x11.XFlush(self._dpy)
        except Exception:
            pass

    def close(self) -> None:
        if self._available and self._dpy and self._x11:
            try:
                self._x11.XCloseDisplay(self._dpy)
            except Exception:
                pass
            self._dpy = None
            self._available = False

    def __del__(self) -> None:
        self.close()


class WaylandCursorProbe:
    """
    Lightweight global pointer position reader for Wayland compositors
    (Hyprland UNIX IPC socket, throttled Sway IPC, optional GNOME companion DBus).
    Returns None if unsupported.
    """

    def __init__(self, compositor: str) -> None:
        self.compositor = compositor
        self._hypr_sock: Optional[Path] = _find_hyprland_socket() if compositor == "hyprland" else None
        self._last_query_ts: float = 0.0
        self._cached_pos: Optional[Tuple[int, int]] = None
        self._backoff_until: float = 0.0

    def query(self) -> Optional[Tuple[int, int]]:
        now = time.monotonic()
        if now < self._backoff_until:
            return self._cached_pos

        if self._hypr_sock is not None:
            try:
                obj = _query_hyprland_ipc(self._hypr_sock, b"j/cursorpos", timeout=0.05, max_bytes=4096)
                if isinstance(obj, dict) and "x" in obj and "y" in obj:
                    self._cached_pos = (int(obj["x"]), int(obj["y"]))
                    return self._cached_pos
            except Exception:
                self._backoff_until = now + 2.0
                return self._cached_pos

        if self.compositor == "sway":
            # Throttle swaymsg subprocess spawning to <= 12 Hz to keep CPU low
            if now - self._last_query_ts < 0.08:
                return self._cached_pos
            self._last_query_ts = now
            if not shutil.which("swaymsg"):
                self._backoff_until = now + 15.0
                return self._cached_pos
            out = _run_short_subprocess(["swaymsg", "-t", "get_seats", "-r"], timeout=0.08)
            if out is None:
                self._backoff_until = now + 2.0
                return self._cached_pos
            try:
                seats = json.loads(out)
                for seat in seats:
                    cur = seat.get("cursor")
                    if cur and "x" in cur and "y" in cur:
                        self._cached_pos = (int(cur["x"]), int(cur["y"]))
                        return self._cached_pos
            except Exception:
                self._backoff_until = now + 2.0
                return self._cached_pos

        if self.compositor == "gnome":
            gio_mod, bus = _get_gio_bus()
            min_interval = 0.04 if (gio_mod is not None and bus is not None) else 0.10
            if now - self._last_query_ts < min_interval:
                return self._cached_pos
            self._last_query_ts = now
            ok, val = _query_gnome_companion("GetCursorPos", timeout=0.04)
            if not ok:
                self._backoff_until = now + 10.0
                return self._cached_pos
            pos = _parse_gnome_cursor_result(val)
            if pos is not None:
                self._cached_pos = pos
            return self._cached_pos

        return None


def _find_focused_sway_node(node: object) -> Optional[dict]:
    if not isinstance(node, dict):
        return None
    for key in ("nodes", "floating_nodes"):
        children = node.get(key)
        if isinstance(children, list):
            for child in children:
                found = _find_focused_sway_node(child)
                if found is not None:
                    return found
    if node.get("focused") is True and node.get("type") in ("con", "floating_con"):
        if node.get("pid") is not None or node.get("app_id") is not None or node.get("window") is not None:
            return node
    return None


class ActiveWindowProbe:
    """
    Throttled active-window geometry reader supporting:
    - X11 (EWMH _NET_ACTIVE_WINDOW + _NET_FRAME_EXTENTS + XGetGeometry/XTranslateCoordinates)
    - Hyprland (UNIX IPC socket j/activewindow)
    - Sway (throttled swaymsg -t get_tree <= 2 Hz)
    - GNOME Wayland (optional org.miku.DesktopCompanion DBus with 10s absent backoff)
    """

    def __init__(self, session: Optional[SessionInfo] = None, self_win_id: int = 0) -> None:
        self.session = session or detect_linux_session()
        self._self_win_id = int(self_win_id or 0)
        self._cached: Optional[WindowRect] = None
        self._last_query_ts: float = -10.0
        self._backoff_until: float = 0.0
        self._mode: str = ""

        # X11 state
        self._x11: Optional[ctypes.CDLL] = None
        self._dpy: object = None
        self._root: int = 0
        self._atoms: Dict[str, int] = {}
        self._x11_err: bool = False
        self._x11_err_cb = _X11_ERR_CALLBACK_TYPE(self._on_x11_error)
        self._x11_err_ptr = ctypes.cast(self._x11_err_cb, ctypes.c_void_p)

        # Hyprland & Windows state
        self._hypr_sock: Optional[Path] = None
        self._win_probe: Optional[Any] = None

        if self.session.os_name == "windows":
            try:
                from .platform_win import WindowsActiveWindowProbe

                self._win_probe = WindowsActiveWindowProbe(self._self_win_id)
                if self._win_probe.available:
                    self._mode = "windows"
            except Exception:
                self._win_probe = None
            return

        if self.session.os_name != "linux":
            return

        if self.session.compositor == "hyprland":
            self._hypr_sock = _find_hyprland_socket()
            if self._hypr_sock is not None:
                self._mode = "hyprland"
        elif self.session.compositor == "sway" or (
            self.session.session_type == "wayland" and os.environ.get("SWAYSOCK")
        ):
            self._mode = "sway"
        elif self.session.session_type == "wayland" and self.session.compositor == "gnome":
            self._mode = "gnome"
        elif self.session.session_type == "x11" or (
            not self.session.session_type and os.environ.get("DISPLAY")
        ):
            self._init_x11()

    @property
    def available(self) -> bool:
        return bool(self._mode)

    def set_self_window_id(self, win_id: int) -> None:
        self._self_win_id = int(win_id or 0)
        if self._win_probe is not None:
            self._win_probe.set_self_window_id(self._self_win_id)

    def _on_x11_error(self, _dpy: object, _err_ev: object) -> int:
        self._x11_err = True
        return 0

    def _init_x11(self) -> None:
        x11, _ = _load_x11_lib(with_xext=False)
        if x11 is None:
            return
        try:
            dpy = x11.XOpenDisplay(None)
            if not dpy:
                return
            self._x11 = x11
            self._dpy = dpy
            self._root = int(x11.XDefaultRootWindow(dpy))
            self._mode = "x11"
        except Exception:
            self._x11 = None
            self._dpy = None

    def _atom(self, name: str) -> int:
        if name not in self._atoms and self._x11 is not None and self._dpy:
            self._atoms[name] = int(self._x11.XInternAtom(self._dpy, name.encode("ascii"), 0))
        return self._atoms.get(name, 0)

    def _read_x11_prop(
        self,
        win_id: int,
        atom: int,
        long_len: int,
        expected_format: int,
    ) -> object:
        if not self._x11 or not self._dpy or not atom:
            return [] if expected_format == 32 else ""
        actual_type = ctypes.c_ulong(0)
        actual_format = ctypes.c_int(0)
        nitems = ctypes.c_ulong(0)
        bytes_after = ctypes.c_ulong(0)
        prop = ctypes.c_void_p(None)
        status = self._x11.XGetWindowProperty(
            self._dpy,
            ctypes.c_ulong(win_id),
            ctypes.c_ulong(atom),
            0,
            long_len,
            0,
            0,  # AnyPropertyType
            ctypes.byref(actual_type),
            ctypes.byref(actual_format),
            ctypes.byref(nitems),
            ctypes.byref(bytes_after),
            ctypes.byref(prop),
        )
        try:
            if status != 0 or not prop.value or actual_format.value != expected_format or nitems.value == 0:
                return [] if expected_format == 32 else ""
            if expected_format == 32:
                count = min(long_len, int(nitems.value))
                arr = ctypes.cast(prop, ctypes.POINTER(ctypes.c_ulong))
                return [int(arr[i]) for i in range(count)]
            raw = ctypes.string_at(prop.value, min(256, int(nitems.value)))
            return raw.decode("utf-8", errors="replace").strip("\x00 \t\r\n")[:120]
        finally:
            if prop.value:
                self._x11.XFree(prop)

    def _read_x11_ulongs(self, win_id: int, atom: int, max_items: int = 8) -> List[int]:
        res = self._read_x11_prop(win_id, atom, max_items, 32)
        return res if isinstance(res, list) else []

    def _read_x11_string(self, win_id: int, atom: int) -> str:
        res = self._read_x11_prop(win_id, atom, 64, 8)
        return res if isinstance(res, str) else ""

    def _query_x11(self, self_id: int) -> Optional[WindowRect]:
        if not self._x11 or not self._dpy or not self._root:
            return None
        self._x11_err = False
        old_handler = self._x11.XSetErrorHandler(self._x11_err_ptr)
        try:
            active_vals = self._read_x11_ulongs(self._root, self._atom("_NET_ACTIVE_WINDOW"), max_items=1)
            if not active_vals or self._x11_err:
                return None
            win_id = active_vals[0]
            if not win_id or win_id == self._root or (self_id and win_id == self_id):
                return None

            hidden_atom = self._atom("_NET_WM_STATE_HIDDEN")
            if hidden_atom:
                states = self._read_x11_ulongs(win_id, self._atom("_NET_WM_STATE"), max_items=16)
                if hidden_atom in states:
                    return None

            wtype_atom = self._atom("_NET_WM_WINDOW_TYPE")
            if wtype_atom:
                types = self._read_x11_ulongs(win_id, wtype_atom, max_items=8)
                skip_types = {
                    self._atom("_NET_WM_WINDOW_TYPE_DESKTOP"),
                    self._atom("_NET_WM_WINDOW_TYPE_DOCK"),
                }
                if any(t in skip_types for t in types if t):
                    return None

            root_ret = ctypes.c_ulong(0)
            gx = ctypes.c_int(0)
            gy = ctypes.c_int(0)
            gw = ctypes.c_uint(0)
            gh = ctypes.c_uint(0)
            bw = ctypes.c_uint(0)
            depth = ctypes.c_uint(0)
            ok_geom = self._x11.XGetGeometry(
                self._dpy,
                ctypes.c_ulong(win_id),
                ctypes.byref(root_ret),
                ctypes.byref(gx),
                ctypes.byref(gy),
                ctypes.byref(gw),
                ctypes.byref(gh),
                ctypes.byref(bw),
                ctypes.byref(depth),
            )
            if not ok_geom or self._x11_err or gw.value == 0 or gh.value == 0:
                return None

            abs_x = ctypes.c_int(0)
            abs_y = ctypes.c_int(0)
            child = ctypes.c_ulong(0)
            ok_trans = self._x11.XTranslateCoordinates(
                self._dpy,
                ctypes.c_ulong(win_id),
                ctypes.c_ulong(self._root),
                0,
                0,
                ctypes.byref(abs_x),
                ctypes.byref(abs_y),
                ctypes.byref(child),
            )
            if not ok_trans or self._x11_err:
                return None

            x = int(abs_x.value)
            y = int(abs_y.value)
            w = int(gw.value)
            h = int(gh.value)

            ext = self._read_x11_ulongs(win_id, self._atom("_NET_FRAME_EXTENTS"), max_items=4)
            if len(ext) == 4 and any(0 < v <= 240 for v in ext):
                el, er, et, eb = (v if 0 <= v <= 240 else 0 for v in ext)
                x -= el
                y -= et
                w += el + er
                h += et + eb
            else:
                g_ext = self._read_x11_ulongs(win_id, self._atom("_GTK_FRAME_EXTENTS"), max_items=4)
                if len(g_ext) == 4:
                    gl, gr, gt, gb = (v if 0 <= v <= 240 else 0 for v in g_ext)
                    if (gl + gr + gt + gb) > 0 and w > (gl + gr + 40) and h > (gt + gb + 40):
                        x += gl
                        y += gt
                        w -= gl + gr
                        h -= gt + gb

            if self._x11_err or w <= 0 or h <= 0:
                return None

            title = self._read_x11_string(win_id, self._atom("_NET_WM_NAME"))
            if not title:
                title = self._read_x11_string(win_id, self._atom("WM_NAME"))

            return WindowRect(x=x, y=y, width=w, height=h, window_id=win_id, title=title)
        finally:
            self._x11.XSetErrorHandler(old_handler)

    def _query_hyprland(self) -> Tuple[bool, Optional[WindowRect]]:
        if self._hypr_sock is None:
            return False, None
        try:
            obj = _query_hyprland_ipc(self._hypr_sock, b"j/activewindow", timeout=0.05)
        except Exception:
            return False, None
        if not isinstance(obj, dict) or not obj:
            return True, None
        if obj.get("hidden") is True or obj.get("mapped") is False:
            return True, None
        at = obj.get("at")
        size = obj.get("size")
        if not (isinstance(at, (list, tuple)) and isinstance(size, (list, tuple)) and len(at) >= 2 and len(size) >= 2):
            return True, None
        try:
            x, y = int(at[0]), int(at[1])
            w, h = int(size[0]), int(size[1])
        except (TypeError, ValueError):
            return True, None
        if w <= 0 or h <= 0:
            return True, None
        addr = str(obj.get("address", "")).strip()
        win_id = 0
        if addr:
            try:
                win_id = int(addr, 16)
            except ValueError:
                win_id = 0
        title = str(obj.get("title") or obj.get("initialTitle") or "")[:120]
        return True, WindowRect(x=x, y=y, width=w, height=h, window_id=win_id, title=title)

    def _query_sway(self) -> Tuple[bool, Optional[WindowRect]]:
        if not shutil.which("swaymsg"):
            return False, None
        out = _run_short_subprocess(["swaymsg", "-t", "get_tree", "-r"], timeout=0.15)
        if out is None:
            return False, None
        try:
            tree = json.loads(out)
        except Exception:
            return False, None
        node = _find_focused_sway_node(tree)
        if node is None:
            return True, None
        rect = node.get("rect")
        if not isinstance(rect, dict):
            return True, None
        try:
            x = int(rect.get("x", 0))
            y = int(rect.get("y", 0))
            w = int(rect.get("width", 0))
            h = int(rect.get("height", 0))
        except (TypeError, ValueError):
            return True, None
        if w <= 0 or h <= 0:
            return True, None
        win_id = int(node.get("id") or 0)
        title = str(node.get("name") or "")[:120]
        return True, WindowRect(x=x, y=y, width=w, height=h, window_id=win_id, title=title)

    def query(self, self_win_id: Optional[int] = None) -> Optional[WindowRect]:
        if not self._mode:
            return None

        now = time.monotonic()
        if now < self._backoff_until:
            return self._cached

        min_interval = {
            "x11": 0.25,
            "hyprland": 0.25,
            "sway": 0.50,
            "gnome": 0.35,
        }.get(self._mode, 0.25)

        if now - self._last_query_ts < min_interval:
            return self._cached
        self._last_query_ts = now

        if self._mode == "windows" and self._win_probe is not None:
            try:
                win_w = self._win_probe.query(self_win_id=self_win_id)
                self._cached = (
                    WindowRect(
                        x=win_w.x,
                        y=win_w.y,
                        width=win_w.width,
                        height=win_w.height,
                        window_id=win_w.window_id,
                        title=win_w.title,
                    )
                    if win_w is not None
                    else None
                )
            except Exception:
                self._cached = None
            return self._cached

        if self._mode == "x11":
            effective_self = self._self_win_id if self_win_id is None else int(self_win_id or 0)
            try:
                self._cached = self._query_x11(effective_self)
            except Exception:
                self._cached = None
                self._backoff_until = now + 2.0
            return self._cached

        if self._mode == "hyprland":
            ok, win = self._query_hyprland()
            if not ok:
                self._cached = None
                self._backoff_until = now + 2.0
            else:
                self._cached = win
            return self._cached

        if self._mode == "sway":
            ok, win = self._query_sway()
            if not ok:
                self._cached = None
                self._backoff_until = now + (15.0 if not shutil.which("swaymsg") else 2.0)
            else:
                self._cached = win
            return self._cached

        if self._mode == "gnome":
            ok, raw = _query_gnome_companion("GetActiveWindow", timeout=0.05)
            if not ok:
                self._cached = None
                self._backoff_until = now + 10.0
            else:
                self._cached = _parse_gnome_window_result(raw)
            return self._cached

        return None

    def close(self) -> None:
        if self._win_probe is not None:
            try:
                self._win_probe.close()
            except Exception:
                pass
            self._win_probe = None
        if self._dpy and self._x11 is not None:
            try:
                self._x11.XCloseDisplay(self._dpy)
            except Exception:
                pass
            self._dpy = None
        if self._mode in ("x11", "windows"):
            self._mode = ""

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# MPRIS media player probe
# ---------------------------------------------------------------------------


_MPRIS_BUS_RE = re.compile(r"org\.mpris\.MediaPlayer2\.[A-Za-z0-9_.-]+")
_GDBUS_TITLE_RE = re.compile(r"""['"]xesam:title['"]\s*:\s*<(?:@s\s+)?(['"])((?:\\.|(?!\1).)*)\1>""")
_GDBUS_ARTIST_RE = re.compile(r"""['"]xesam:artist['"]\s*:\s*<\[(?:@as\s+)?(['"])((?:\\.|(?!\1).)*)\1""")
_DBUS_SEND_TITLE_RE = re.compile(r'string\s+"xesam:title"\s+variant\s+string\s+"((?:\\.|[^"\\])*)"')
_DBUS_SEND_ARTIST_RE = re.compile(
    r'string\s+"xesam:artist"\s+variant\s+array\s*\[\s*string\s+"((?:\\.|[^"\\])*)"'
)


def _unescape_dbus_str(raw: str) -> str:
    return raw.replace(r"\\", "\\").replace(r"\'", "'").replace(r'\"', '"').strip()


def _format_track_hint(player_bus: str, title: str, artist: str) -> str:
    if artist and title:
        return f"{artist} - {title}"[:80]
    if title:
        return title[:80]
    suffix = player_bus.split("org.mpris.MediaPlayer2.", 1)[-1]
    return suffix.split(".", 1)[0][:40]


class MprisMusicProbe:
    """
    Non-blocking throttled MPRIS music detector via gdbus / dbus-send.
    `query()` never blocks the render loop; DBus calls execute on a single
    reusable daemon worker thread with clean process reaping and shutdown.
    """

    def __init__(self, poll_interval: float = 2.5) -> None:
        self._is_linux = platform.system().lower() == "linux"
        self._poll_interval = max(1.0, float(poll_interval))
        self._lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._active_proc: Optional[subprocess.Popen[bytes]] = None

        self._cached: Tuple[bool, str] = (False, "")
        self._last_trigger_ts: float = -100.0
        self._backoff_until: float = 0.0
        self._in_flight: bool = False
        self._closed: bool = False

    @property
    def available(self) -> bool:
        return self._is_linux and not self._closed and bool(shutil.which("gdbus") or shutil.which("dbus-send"))

    def _set_active_proc(self, proc: Optional[subprocess.Popen[bytes]]) -> None:
        with self._proc_lock:
            self._active_proc = proc
            if proc is not None and self._closed:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _call_dbus(
        self,
        tool_kind: str,
        tool_bin: str,
        dest: str,
        path: str,
        method: str,
        *str_args: str,
    ) -> Optional[str]:
        if self._stop_event.is_set():
            return None
        if tool_kind == "gdbus":
            args = [
                tool_bin, "call", "--session",
                "--dest", dest, "--object-path", path, "--method", method,
                *str_args,
            ]
        else:
            args = [
                tool_bin, "--session",
                f"--dest={dest}", "--type=method_call", "--print-reply",
                path, method, *(f"string:{arg}" for arg in str_args),
            ]
        return _run_short_subprocess(args, timeout=0.25, on_proc=self._set_active_proc)

    def _probe_mpris_once(self) -> Tuple[bool, Optional[Tuple[bool, str]]]:
        """Returns (dbus_ok, (is_playing, track_hint))."""
        gdbus = shutil.which("gdbus")
        dbus_send = None if gdbus else shutil.which("dbus-send")
        if gdbus:
            tool_kind, tool_bin = "gdbus", gdbus
            title_re, artist_re, grp = _GDBUS_TITLE_RE, _GDBUS_ARTIST_RE, 2
        elif dbus_send:
            tool_kind, tool_bin = "dbus-send", dbus_send
            title_re, artist_re, grp = _DBUS_SEND_TITLE_RE, _DBUS_SEND_ARTIST_RE, 1
        else:
            return False, None

        names_out = self._call_dbus(
            tool_kind, tool_bin,
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames",
        )
        if names_out is None:
            return False, None

        players = list(dict.fromkeys(_MPRIS_BUS_RE.findall(names_out)))[:6]
        for player in players:
            if self._stop_event.is_set():
                return True, (False, "")
            st_out = self._call_dbus(
                tool_kind, tool_bin,
                player, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties.Get",
                "org.mpris.MediaPlayer2.Player", "PlaybackStatus",
            )
            if not st_out or ("'Playing'" not in st_out and '"Playing"' not in st_out):
                continue

            title = ""
            artist = ""
            meta_out = self._call_dbus(
                tool_kind, tool_bin,
                player, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties.Get",
                "org.mpris.MediaPlayer2.Player", "Metadata",
            )
            if meta_out:
                tm = title_re.search(meta_out)
                am = artist_re.search(meta_out)
                if tm:
                    title = _unescape_dbus_str(tm.group(grp))
                if am:
                    artist = _unescape_dbus_str(am.group(grp))
            return True, (True, _format_track_hint(player, title, artist))

        return True, (False, "")

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.wait()
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            try:
                ok, result = self._probe_mpris_once()
                with self._lock:
                    if not ok:
                        self._cached = (False, "")
                        self._backoff_until = time.monotonic() + 15.0
                    elif result is not None:
                        self._cached = result
            except Exception:
                with self._lock:
                    self._cached = (False, "")
                    self._backoff_until = time.monotonic() + 15.0
            finally:
                with self._lock:
                    self._in_flight = False

    def query(self) -> Tuple[bool, str]:
        if not self._is_linux or self._closed:
            return (False, "")

        now = time.monotonic()
        with self._lock:
            cached = self._cached
            if now < self._backoff_until or (now - self._last_trigger_ts < self._poll_interval) or self._in_flight:
                return cached
            if not (shutil.which("gdbus") or shutil.which("dbus-send")):
                self._cached = (False, "")
                self._backoff_until = now + 15.0
                return (False, "")
            self._in_flight = True
            self._last_trigger_ts = now
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._worker_loop,
                    name="miku-mpris-probe",
                    daemon=True,
                )
                self._worker.start()

        self._wake_event.set()
        return cached

    def poll(self) -> Tuple[bool, str]:
        return self.query()

    def close(self) -> None:
        self._closed = True
        self._stop_event.set()
        self._wake_event.set()
        with self._proc_lock:
            proc = self._active_proc
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=0.25)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Single-instance / hotkey UNIX socket IPC
# ---------------------------------------------------------------------------


def get_ipc_socket_path() -> Path:
    xdg_rt = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg_rt:
        return Path(xdg_rt) / "linux-cat-pet.sock"
    uid = getattr(os, "getuid", lambda: 0)()
    base = Path("/tmp") if os.name == "posix" else Path(tempfile.gettempdir())
    return base / f"linux-cat-pet-{uid}.sock"


class IpcServer:
    """Non-blocking AF_UNIX command listener for global shortcuts / CLI triggers."""

    def __init__(self, socket_path: Optional[Path] = None) -> None:
        self.socket_path = socket_path or get_ipc_socket_path()
        self._sock: Optional[socket.socket] = None
        self._win_ipc: Optional[Any] = None
        self._closed = False

        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
            if socket_path is None and os.name == "nt":
                try:
                    from .platform_win import WindowsIpcServer

                    self._win_ipc = WindowsIpcServer()
                except Exception:
                    self._win_ipc = None
            return

        if self.socket_path.exists() or os.path.lexists(self.socket_path):
            probe: Optional[socket.socket] = None
            live = False
            try:
                probe = socket.socket(af_unix, socket.SOCK_STREAM)
                probe.settimeout(0.15)
                probe.connect(str(self.socket_path))
                live = True
            except OSError:
                live = False
            finally:
                if probe is not None:
                    try:
                        probe.close()
                    except Exception:
                        pass
            if live:
                # Another instance owns the socket cleanly; do not steal or delete it.
                return
            try:
                self.socket_path.unlink(missing_ok=True)
            except OSError:
                return

        try:
            self.socket_path.parent.mkdir(parents=True, exist_ok=True)
            srv = socket.socket(af_unix, socket.SOCK_STREAM)
            srv.bind(str(self.socket_path))
            if os.name == "posix":
                try:
                    os.chmod(self.socket_path, 0o600)
                except OSError:
                    pass
            srv.listen(8)
            srv.setblocking(False)
            self._sock = srv
        except OSError:
            self._sock = None

    @property
    def available(self) -> bool:
        if self._win_ipc is not None:
            return bool(self._win_ipc.available) and not self._closed
        return self._sock is not None and not self._closed

    def poll_commands(self) -> List[str]:
        if self._win_ipc is not None and not self._closed:
            return self._win_ipc.poll_commands()
        if self._sock is None or self._closed:
            return []
        commands: List[str] = []
        for _ in range(16):
            try:
                conn, _ = self._sock.accept()
            except (BlockingIOError, InterruptedError, OSError):
                break
            try:
                conn.settimeout(0.02)
                buf = bytearray()
                while len(buf) < 256:
                    try:
                        chunk = conn.recv(256 - len(buf))
                    except (socket.timeout, BlockingIOError, OSError):
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if b"\n" in chunk:
                        break
                text = buf.decode("utf-8", errors="ignore")
                for line in text.splitlines():
                    cmd = line.strip()
                    if cmd:
                        commands.append(cmd)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        return commands

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._win_ipc is not None:
            try:
                self._win_ipc.close()
            except Exception:
                pass
            self._win_ipc = None
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
            try:
                self.socket_path.unlink(missing_ok=True)
            except OSError:
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def send_ipc_command(cmd: str, socket_path: Optional[Path] = None, timeout: float = 0.5) -> bool:
    """Send a command (e.g. 'call', 'jam', 'toss', 'stretch') to a running instance."""
    af_unix = getattr(socket, "AF_UNIX", None)
    clean_cmd = cmd.strip()
    if not clean_cmd:
        return False
    if af_unix is None:
        if socket_path is None and os.name == "nt":
            try:
                from .platform_win import send_windows_ipc_command

                return send_windows_ipc_command(clean_cmd, timeout=timeout)
            except Exception:
                return False
        return False

    path = socket_path or get_ipc_socket_path()
    if not path.exists():
        return False

    payload = (clean_cmd + "\n").encode("utf-8")[:256]
    try:
        with socket.socket(af_unix, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(path))
            s.sendall(payload)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# XDG Autostart helper (zero-CLI tray toggle)
# ---------------------------------------------------------------------------


def get_autostart_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "autostart" / "miku.desktop"


def _use_windows_autostart(path: Optional[Path]) -> bool:
    return path is None and os.name == "nt" and not os.environ.get("XDG_CONFIG_HOME", "").strip()


def is_autostart_enabled(path: Optional[Path] = None) -> bool:
    if _use_windows_autostart(path):
        from .platform_win import is_windows_autostart_enabled

        return is_windows_autostart_enabled()
    desktop_path = path or get_autostart_path()
    if not desktop_path.is_file():
        return False
    try:
        content = desktop_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        k = key.strip()
        v = val.strip().lower()
        if k == "Hidden" and v == "true":
            return False
        if k == "X-GNOME-Autostart-enabled" and v == "false":
            return False
    return True


def _quote_desktop_exec(arg: str) -> str:
    if any(ch in arg for ch in (' ', '\t', '"', "'", '\\', '$', '`', ';', '&', '|', '(', ')')):
        escaped = (
            arg.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("$", "\\$")
            .replace("`", "\\`")
        )
        return f'"{escaped}"'
    return arg


def _build_base_miku_exec() -> str:
    appimage = os.environ.get("APPIMAGE", "").strip()
    if appimage:
        return _quote_desktop_exec(appimage)
    if getattr(sys, "frozen", False):
        return _quote_desktop_exec(sys.executable)
    run_sh = Path(__file__).resolve().parent.parent / "run.sh"
    if run_sh.is_file():
        return _quote_desktop_exec(str(run_sh))
    py_exe = sys.executable or shutil.which("python3") or "python3"
    return f"{_quote_desktop_exec(py_exe)} -m cat_pet.main"


def _get_legacy_autostart_path(desktop_path: Path) -> Path:
    return desktop_path.parent / "linux-cat-pet.desktop"


_GNOME_MK_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
_GNOME_MK_ENTRY_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/miku-toggle/"


def find_tray_icon_path(assets_dir: Optional[Path] = None) -> Optional[Path]:
    """Locate Miku's tray/avatar icon PNG across source and frozen bundle layouts."""
    candidates: List[Path] = []
    if assets_dir is not None:
        candidates.append(Path(assets_dir) / "tray_icon.png")
    candidates.append(Path(__file__).resolve().parent.parent / "assets" / "tray_icon.png")
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "tray_icon.png")
    candidates.append(Path(sys.executable).resolve().parent / "miku.png")
    return next((cand for cand in candidates if cand.is_file()), None)


def _build_autostart_entry(assets_dir: Optional[Path] = None) -> str:
    exec_line = _build_base_miku_exec()
    icon_path = find_tray_icon_path(assets_dir)

    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        "Name=Miku — Desktop Cat",
        "Comment=Interactive tabby cat Miku living on your Linux desktop",
        f"Exec={exec_line}",
    ]
    if icon_path is not None:
        lines.append(f"Icon={icon_path}")
    lines.extend(
        [
            "Terminal=false",
            "Categories=Utility;Amusement;",
            "StartupNotify=false",
            "X-GNOME-Autostart-enabled=true",
        ]
    )
    return "\n".join(lines) + "\n"


def set_autostart(
    enabled: bool,
    assets_dir: Optional[Path] = None,
    path: Optional[Path] = None,
) -> bool:
    """Create or remove login autostart (XDG `.desktop` on Linux, Startup Registry on Windows)."""
    if _use_windows_autostart(path):
        from .platform_win import set_windows_autostart

        return set_windows_autostart(bool(enabled))
    desktop_path = path or get_autostart_path()
    legacy_path = _get_legacy_autostart_path(desktop_path)
    if not enabled:
        try:
            desktop_path.unlink(missing_ok=True)
            if legacy_path != desktop_path:
                legacy_path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    entry_text = _build_autostart_entry(assets_dir=assets_dir)
    try:
        desktop_path.parent.mkdir(parents=True, exist_ok=True)
        desktop_path.write_text(entry_text, encoding="utf-8")
        if legacy_path != desktop_path:
            try:
                legacy_path.unlink(missing_ok=True)
            except OSError:
                pass
        return True
    except OSError:
        return False


def refresh_autostart_if_enabled(
    assets_dir: Optional[Path] = None,
    path: Optional[Path] = None,
) -> bool:
    """
    If login autostart is enabled, update its launch command so moved/updated
    executables stay current (and remove legacy Linux duplicate desktop entries).
    """
    if _use_windows_autostart(path):
        from .platform_win import refresh_windows_autostart_if_enabled

        return refresh_windows_autostart_if_enabled()
    desktop_path = path or get_autostart_path()
    if not is_autostart_enabled(desktop_path):
        return False

    legacy_path = _get_legacy_autostart_path(desktop_path)
    new_text = _build_autostart_entry(assets_dir=assets_dir)
    try:
        current = desktop_path.read_text(encoding="utf-8", errors="ignore")
        if current != new_text:
            desktop_path.write_text(new_text, encoding="utf-8")
        if legacy_path != desktop_path:
            try:
                legacy_path.unlink(missing_ok=True)
            except OSError:
                pass
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# X11 global hotkey & Wayland shortcut helpers
# ---------------------------------------------------------------------------


_MODIFIER_ORDER = ("Ctrl", "Alt", "Shift", "Super")
_MODIFIER_ALIASES = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "ctl": "Ctrl",
    "alt": "Alt",
    "mod1": "Alt",
    "shift": "Shift",
    "super": "Super",
    "meta": "Super",
    "mod4": "Super",
    "win": "Super",
    "logo": "Super",
}
_KEY_NAME_ALIASES = {
    "space": "Space",
    "return": "Return",
    "enter": "Return",
    "escape": "Escape",
    "esc": "Escape",
    "tab": "Tab",
    "backspace": "BackSpace",
    "bksp": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "ins": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Page_Up",
    "page_up": "Page_Up",
    "pgup": "Page_Up",
    "prior": "Page_Up",
    "pagedown": "Page_Down",
    "page_down": "Page_Down",
    "pgdn": "Page_Down",
    "next": "Page_Down",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "comma": "comma",
    ",": "comma",
    "period": "period",
    ".": "period",
    "slash": "slash",
    "/": "slash",
    "backslash": "backslash",
    "\\": "backslash",
    "minus": "minus",
    "-": "minus",
    "equal": "equal",
    "=": "equal",
    "plus": "plus",
    "grave": "grave",
    "`": "grave",
    "semicolon": "semicolon",
    ";": "semicolon",
    "apostrophe": "apostrophe",
    "'": "apostrophe",
    "bracketleft": "bracketleft",
    "[": "bracketleft",
    "bracketright": "bracketright",
    "]": "bracketright",
}
_X11_MOD_MASKS = {
    "Ctrl": _X11_CONTROL_MASK,
    "Alt": _X11_MOD1_MASK,
    "Shift": _X11_SHIFT_MASK,
    "Super": _X11_MOD4_MASK,
}


def _normalize_key_token(raw: str) -> str:
    tok = raw.strip()
    if not tok:
        raise ValueError("Missing key name in hotkey specification")
    low = tok.lower()
    if low in _KEY_NAME_ALIASES:
        return _KEY_NAME_ALIASES[low]
    if len(tok) == 1 and tok.isalpha() and tok.isascii():
        return tok.upper()
    if len(tok) == 1 and tok.isdigit():
        return tok
    if re.fullmatch(r"[fF]([1-9]|1\d|2[0-4])", tok):
        return f"F{tok[1:]}"
    if re.fullmatch(r"[A-Za-z0-9_]+", tok):
        return tok
    raise ValueError(f"Unsupported key token in hotkey specification: {raw!r}")


def parse_hotkey_spec(spec: str) -> Tuple[Tuple[str, ...], str]:
    """
    Parse a hotkey string such as `"Ctrl+Alt+M"` or `"<Control><Alt>m"` into
    `(canonical_modifiers_tuple, canonical_key_name)`.
    """
    if not isinstance(spec, str):
        raise ValueError("Hotkey specification must be a string")
    raw = spec.strip()
    if not raw:
        raise ValueError("Hotkey specification cannot be empty")

    tokens: List[str] = []
    if "<" in raw and ">" in raw and "+" not in raw:
        pos = 0
        for m in re.finditer(r"<([^>]+)>", raw):
            if raw[pos : m.start()].strip():
                raise ValueError(f"Invalid hotkey syntax: {spec!r}")
            tokens.append(m.group(1).strip())
            pos = m.end()
        tail = raw[pos:].strip()
        if not tail:
            raise ValueError(f"Missing key name in hotkey specification: {spec!r}")
        tokens.append(tail)
    else:
        parts = raw.split("+")
        if any(not p.strip() for p in parts):
            raise ValueError(f"Invalid '+' separator in hotkey specification: {spec!r}")
        tokens = [p.strip() for p in parts]

    mods_found: set[str] = set()
    key_token: Optional[str] = None
    for tok in tokens:
        mod = _MODIFIER_ALIASES.get(tok.lower())
        if mod is not None:
            mods_found.add(mod)
        else:
            if key_token is not None:
                raise ValueError(f"Multiple keys or unknown modifier in hotkey: {spec!r}")
            key_token = tok

    if key_token is None:
        raise ValueError(f"Missing key name in hotkey specification: {spec!r}")

    ordered_mods = tuple(m for m in _MODIFIER_ORDER if m in mods_found)
    return ordered_mods, _normalize_key_token(key_token)


def _format_canonical_hotkey(mods: Tuple[str, ...], key: str) -> str:
    return "+".join((*mods, key)) if mods else key


def _resolve_x11_keysym(x11: object, key: str) -> int:
    candidates: List[str]
    if len(key) == 1 and key.isalpha():
        candidates = [key.lower(), key.upper()]
    elif key == "Space":
        candidates = ["space", "Space"]
    else:
        candidates = [key, key.lower()]
    for name in candidates:
        sym = int(x11.XStringToKeysym(name.encode("ascii")) or 0)  # type: ignore[attr-defined]
        if sym:
            return sym
    return 0


class X11GlobalHotkey:
    """
    Non-blocking global X11 hotkey listener using libX11 ctypes (`XGrabKey`).
    Uses a safe `XSetErrorHandler` + `XSync` guard so `BadAccess` hotkey
    conflicts are caught cleanly without crashing Qt, and grabs across
    CapsLock (`0x02`) and NumLock (`0x10`) modifier combinations.
    """

    def __init__(self, spec: Optional[str] = "Ctrl+Alt+M") -> None:
        self._available = False
        self._bound = False
        self._closed = False
        self._x11: Any = None
        self._dpy: object = None
        self._root: int = 0
        self._grabbed_keycode: int = 0
        self._grabbed_mask: int = 0
        self._spec: str = ""
        self._last_error: str = ""
        self._last_x11_error: int = 0
        self._x11_err_cb = _X11_ERR_CALLBACK_TYPE(self._on_x11_error)
        self._x11_err_ptr = ctypes.cast(self._x11_err_cb, ctypes.c_void_p)

        x11, _ = _load_x11_lib(with_xext=False)
        if x11 is None:
            self._last_error = "X11 global hotkeys are unavailable in this session."
            return

        try:
            dpy = x11.XOpenDisplay(None)
            if not dpy:
                self._last_error = "Could not open X11 display."
                return
            self._x11 = x11
            self._dpy = dpy
            self._root = int(x11.XDefaultRootWindow(dpy))
            self._available = True
        except Exception as exc:
            self._last_error = f"X11 initialization failed: {exc}"
            self._x11 = None
            self._dpy = None
            self._available = False
            return

        if spec:
            self.rebind(spec)

    @property
    def available(self) -> bool:
        return self._available and not self._closed

    @property
    def bound(self) -> bool:
        return self._bound and not self._closed

    @property
    def spec(self) -> str:
        return self._spec

    @property
    def last_error(self) -> str:
        return self._last_error

    def _on_x11_error(self, _dpy: object, err_ptr: object) -> int:
        code = 1
        if err_ptr:
            try:
                ev = ctypes.cast(err_ptr, ctypes.POINTER(_XErrorEvent)).contents
                code = int(ev.error_code) or 1
            except Exception:
                code = 1
        self._last_x11_error = code
        return 0

    def _ungrab_current(self) -> None:
        if not self._grabbed_keycode or not self._dpy or self._x11 is None:
            self._grabbed_keycode = 0
            self._grabbed_mask = 0
            self._bound = False
            return

        self._last_x11_error = 0
        old_handler = self._x11.XSetErrorHandler(self._x11_err_ptr)
        try:
            for lock_mask in _X11_LOCK_VARIANTS:
                self._x11.XUngrabKey(
                    self._dpy,
                    self._grabbed_keycode,
                    self._grabbed_mask | lock_mask,
                    self._root,
                )
            self._x11.XSync(self._dpy, 0)
        except Exception:
            pass
        finally:
            try:
                self._x11.XSetErrorHandler(old_handler)
            except Exception:
                pass
            self._grabbed_keycode = 0
            self._grabbed_mask = 0
            self._bound = False

    def rebind(self, spec: str) -> Tuple[bool, str]:
        if self._closed or not self._available or not self._dpy or self._x11 is None:
            msg = self._last_error or "X11 global hotkeys are unavailable."
            return False, msg

        try:
            mods, key = parse_hotkey_spec(spec)
        except ValueError as exc:
            self._last_error = str(exc)
            return False, self._last_error

        if not mods and not re.fullmatch(r"F([1-9]|1\d|2[0-4])", key):
            self._last_error = "Global hotkey must include at least one modifier (Ctrl, Alt, Shift, or Super)."
            return False, self._last_error

        canonical = _format_canonical_hotkey(mods, key)
        base_mask = 0
        for m in mods:
            base_mask |= _X11_MOD_MASKS[m]

        keysym = _resolve_x11_keysym(self._x11, key)
        if not keysym:
            self._last_error = f"Unknown X11 keysym for key {key!r}."
            return False, self._last_error

        keycode = int(self._x11.XKeysymToKeycode(self._dpy, keysym) or 0)
        if not keycode:
            self._last_error = f"No X11 keycode mapped for {canonical}."
            return False, self._last_error

        if self._bound and self._grabbed_keycode == keycode and self._grabbed_mask == base_mask:
            self._spec = canonical
            self._last_error = ""
            return True, f"Global hotkey active: {canonical}"

        self._ungrab_current()
        self._last_x11_error = 0
        old_handler = self._x11.XSetErrorHandler(self._x11_err_ptr)
        grabbed_any = False
        try:
            for lock_mask in _X11_LOCK_VARIANTS:
                self._x11.XGrabKey(
                    self._dpy,
                    keycode,
                    base_mask | lock_mask,
                    self._root,
                    0,  # owner_events = False
                    1,  # GrabModeAsync
                    1,  # GrabModeAsync
                )
                grabbed_any = True
            self._x11.XSync(self._dpy, 0)
        except Exception as exc:
            self._last_x11_error = 1
            self._last_error = f"Failed to grab hotkey {canonical}: {exc}"
        finally:
            try:
                self._x11.XSetErrorHandler(old_handler)
            except Exception:
                pass

        if self._last_x11_error != 0:
            if grabbed_any:
                rollback_handler = self._x11.XSetErrorHandler(self._x11_err_ptr)
                try:
                    for lock_mask in _X11_LOCK_VARIANTS:
                        self._x11.XUngrabKey(self._dpy, keycode, base_mask | lock_mask, self._root)
                    self._x11.XSync(self._dpy, 0)
                except Exception:
                    pass
                finally:
                    try:
                        self._x11.XSetErrorHandler(rollback_handler)
                    except Exception:
                        pass
            if self._last_x11_error == _X11_BAD_ACCESS:
                self._last_error = f"Hotkey {canonical} is already in use by another application (BadAccess)."
            elif not self._last_error:
                self._last_error = f"X11 error {self._last_x11_error} binding hotkey {canonical}."
            self._bound = False
            return False, self._last_error

        self._grabbed_keycode = keycode
        self._grabbed_mask = base_mask
        self._spec = canonical
        self._bound = True
        self._last_error = ""
        return True, f"Global hotkey bound to {canonical}"

    def poll_triggered(self) -> bool:
        if self._closed or not self._available or not self._dpy or self._x11 is None:
            return False
        triggered = False
        ev = _XEvent()
        try:
            for _ in range(64):
                if not self._x11.XPending(self._dpy):
                    break
                self._x11.XNextEvent(self._dpy, ctypes.byref(ev))
                if (
                    self._bound
                    and self._grabbed_keycode
                    and ev.type == _X11_KEY_PRESS
                    and int(ev.xkey.keycode) == self._grabbed_keycode
                ):
                    raw_state = int(ev.xkey.state)
                    ev_mods = raw_state & (
                        _X11_SHIFT_MASK | _X11_CONTROL_MASK | _X11_MOD1_MASK | _X11_MOD4_MASK
                    )
                    if ev_mods == self._grabbed_mask or raw_state == 0:
                        triggered = True
        except Exception:
            return False
        return triggered

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._ungrab_current()
        if self._dpy and self._x11 is not None:
            try:
                self._x11.XCloseDisplay(self._dpy)
            except Exception:
                pass
        self._dpy = None
        self._x11 = None
        self._available = False

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def create_windows_hotkey(spec: Optional[str] = "Ctrl+Alt+M") -> Any:
    """Create a Win32 global hotkey listener (`RegisterHotKey`) on Windows."""
    from .platform_win import WindowsGlobalHotkey

    return WindowsGlobalHotkey(spec, parse_fn=parse_hotkey_spec)


def assert_windows_topmost(win_id: int) -> None:
    """Keep a Qt window perched above the Windows taskbar without stealing focus."""
    if os.name == "nt" and win_id:
        from .platform_win import assert_window_topmost

        assert_window_topmost(win_id)


def get_miku_exec_command(extra_args: Sequence[str] = ()) -> str:
    """Build exact command line for launching/controlling Miku across AppImage, frozen, run.sh, or Python."""
    extras_raw = [str(a) for a in extra_args if str(a).strip()]
    if os.name == "nt":
        if getattr(sys, "frozen", False):
            cmd_parts = [str(Path(sys.executable).resolve()), *extras_raw]
        else:
            py_exe = sys.executable or shutil.which("python") or "python"
            launcher = Path(__file__).resolve().parent.parent / "launcher.py"
            if launcher.is_file():
                cmd_parts = [py_exe, str(launcher), *extras_raw]
            else:
                cmd_parts = [py_exe, "-m", "cat_pet.main", *extras_raw]
        return subprocess.list2cmdline(cmd_parts)
    base = _build_base_miku_exec()
    extras = [_quote_desktop_exec(a) for a in extras_raw]
    if not extras:
        return base
    return f"{base} {' '.join(extras)}"


def _has_global_shortcuts_portal(timeout: float = 0.25) -> bool:
    if platform.system().lower() != "linux":
        return False
    try:
        gio_mod, bus = _get_gio_bus()
        if gio_mod is not None and bus is not None:
            res = bus.call_sync(
                "org.freedesktop.portal.Desktop",
                "/org/freedesktop/portal/desktop",
                "org.freedesktop.DBus.Introspectable",
                "Introspect",
                None,
                None,
                gio_mod.DBusCallFlags.NO_AUTO_START,
                max(20, int(timeout * 1000)),
                None,
            )
            unpacked = res.unpack()
            xml = unpacked[0] if isinstance(unpacked, tuple) and unpacked else str(unpacked)
            return "org.freedesktop.portal.GlobalShortcuts" in str(xml)

        gdbus = shutil.which("gdbus")
        if not gdbus:
            return False
        out = _run_short_subprocess(
            [
                gdbus,
                "introspect",
                "--session",
                "--dest",
                "org.freedesktop.portal.Desktop",
                "--object-path",
                "/org/freedesktop/portal/desktop",
            ],
            timeout=max(0.08, float(timeout)),
        )
        return bool(out and "org.freedesktop.portal.GlobalShortcuts" in out)
    except Exception:
        return False


def _format_hyprland_hotkey(mods: Tuple[str, ...], key: str, cmd: str) -> str:
    mod_map = {"Ctrl": "CTRL", "Alt": "ALT", "Shift": "SHIFT", "Super": "SUPER"}
    mod_str = " ".join(mod_map[m] for m in mods)
    hypr_key = "space" if key == "Space" else key
    return f"bind = {mod_str}, {hypr_key}, exec, {cmd}"


def _format_sway_hotkey(mods: Tuple[str, ...], key: str, cmd: str) -> str:
    mod_map = {"Ctrl": "Ctrl", "Alt": "Mod1", "Shift": "Shift", "Super": "Mod4"}
    mod_str = "+".join(mod_map[m] for m in mods)
    if key == "Space":
        sway_key = "space"
    elif len(key) == 1 and key.isalpha():
        sway_key = key.lower()
    else:
        sway_key = key
    combo = f"{mod_str}+{sway_key}" if mod_str else sway_key
    return f"bindsym {combo} exec {cmd}"


def _format_gnome_accel(mods: Tuple[str, ...], key: str) -> str:
    mod_map = {"Ctrl": "<Control>", "Alt": "<Alt>", "Shift": "<Shift>", "Super": "<Super>"}
    prefix = "".join(mod_map[m] for m in mods)
    if key == "Space":
        gkey = "space"
    elif len(key) == 1 and key.isalpha():
        gkey = key.lower()
    else:
        gkey = key
    return f"{prefix}{gkey}"


def _format_gnome_hotkey_snippet(mods: Tuple[str, ...], key: str, cmd: str) -> str:
    accel = _format_gnome_accel(mods, key)
    path = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/miku-toggle/"
    return (
        f"gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:{path} "
        f"binding '{accel}'  # command: {cmd}"
    )


def get_hotkey_setup_info(hotkey_spec: str) -> Dict[str, Any]:
    """
    Detect session/compositor and return the toggle command, compositor-specific
    shortcut snippet, and portal availability.
    """
    session = detect_linux_session()
    valid = True
    error = ""
    try:
        mods, key = parse_hotkey_spec(hotkey_spec)
    except ValueError as exc:
        valid = False
        error = str(exc)
        mods, key = parse_hotkey_spec("Ctrl+Alt+M")

    canonical = _format_canonical_hotkey(mods, key)
    cmd = get_miku_exec_command(("--toggle-hide",))
    hypr_snippet = _format_hyprland_hotkey(mods, key, cmd)
    sway_snippet = _format_sway_hotkey(mods, key, cmd)
    gnome_snippet = _format_gnome_hotkey_snippet(mods, key, cmd)
    kde_snippet = f"System Settings -> Keyboard -> Shortcuts -> Add New -> Command or Script: {cmd} (Shortcut: {canonical})"

    snippets = {
        "hyprland": hypr_snippet,
        "sway": sway_snippet,
        "gnome": gnome_snippet,
        "kde": kde_snippet,
    }
    if session.compositor in snippets:
        snippet = snippets[session.compositor]
    else:
        snippet = cmd

    native_x11 = bool(
        session.os_name == "linux"
        and session.session_type != "wayland"
        and os.environ.get("DISPLAY")
    )
    native_windows = bool(session.os_name == "windows")
    if native_x11:
        instructions = f"X11 native global hotkey ({canonical}) is supported directly."
    elif native_windows:
        instructions = f"Windows native global hotkey ({canonical}) is supported directly."
    elif session.compositor == "gnome":
        instructions = "Click 'Register GNOME Shortcut' to bind via gsettings, or add a Custom Shortcut."
    elif session.compositor == "hyprland":
        instructions = "Add the bind line to ~/.config/hypr/hyprland.conf."
    elif session.compositor == "sway":
        instructions = "Add the bindsym line to ~/.config/sway/config and reload Sway."
    elif session.compositor == "kde":
        instructions = "Add a custom Command shortcut in KDE System Settings -> Keyboard -> Shortcuts."
    else:
        instructions = f"Bind your desktop/WM shortcut to run: {cmd}"

    return {
        "valid": valid,
        "error": error,
        "hotkey": canonical,
        "command": cmd,
        "session_type": session.session_type,
        "compositor": session.compositor,
        "native_x11_supported": native_x11,
        "native_windows_supported": native_windows,
        "supports_one_click": session.compositor == "gnome",
        "portal_global_shortcuts": _has_global_shortcuts_portal(),
        "snippet": snippet,
        "snippets": snippets,
        "instructions": instructions,
    }


def _read_gnome_custom_keybindings(gsettings: str) -> Optional[List[str]]:
    """Read GNOME `custom-keybindings` path list via `gsettings`, or None on failure."""
    current_out = _run_short_subprocess(
        [gsettings, "get", _GNOME_MK_SCHEMA, "custom-keybindings"], timeout=1.5
    )
    if current_out is None:
        return None
    cleaned = re.sub(r"^@[a-zA-Z0-9_()\[\]{}]+\s+", "", current_out.strip())
    if not cleaned or cleaned == "[]":
        return []
    try:
        parsed = ast.literal_eval(cleaned)
        if isinstance(parsed, (list, tuple)):
            return [str(p) for p in parsed if isinstance(p, str)]
    except Exception:
        pass
    return []


def _format_gsettings_str_list(items: Sequence[str]) -> str:
    return "[" + ", ".join("'" + p.replace("\\", "\\\\").replace("'", "\\'") + "'" for p in items) + "]"


def _remove_gnome_custom_keybinding() -> bool:
    """Remove Miku's GNOME custom-keybinding entry if registered; return True if removed."""
    session = detect_linux_session()
    if session.os_name != "linux" or session.compositor != "gnome":
        return False
    gsettings = shutil.which("gsettings")
    if not gsettings:
        return False
    bindings = _read_gnome_custom_keybindings(gsettings)
    if not bindings or _GNOME_MK_ENTRY_PATH not in bindings:
        return False
    remaining = [b for b in bindings if b != _GNOME_MK_ENTRY_PATH]
    if _run_short_subprocess(
        [gsettings, "set", _GNOME_MK_SCHEMA, "custom-keybindings", _format_gsettings_str_list(remaining)],
        timeout=1.5,
    ) is None:
        return False
    reloc_schema = f"{_GNOME_MK_SCHEMA}.custom-keybinding:{_GNOME_MK_ENTRY_PATH}"
    _run_short_subprocess([gsettings, "reset-recursively", reloc_schema], timeout=1.5)
    return True


@dataclass(frozen=True)
class CleanupReport:
    removed_paths: Tuple[str, ...]
    removed_gnome_shortcut: bool
    errors: Tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors


def cleanup_user_data(
    config_path: Optional[Path] = None,
    autostart_path: Optional[Path] = None,
    data_home: Optional[Path] = None,
    remove_gnome_shortcut: Optional[bool] = None,
) -> CleanupReport:
    """
    Remove user config, XDG autostart entries, optional app launcher `.desktop`,
    and GNOME custom hotkey registration so users do not need to hunt in `~/.config`.
    """
    from .config import get_config_path

    default_scope = config_path is None and autostart_path is None and data_home is None
    if default_scope and os.name == "nt" and not os.environ.get("XDG_CONFIG_HOME", "").strip():
        from .platform_win import cleanup_windows_user_data

        w_removed, w_errors = cleanup_windows_user_data()
        return CleanupReport(
            removed_paths=tuple(w_removed),
            removed_gnome_shortcut=False,
            errors=tuple(w_errors),
        )

    removed: List[str] = []
    errors: List[str] = []

    def _try_unlink(target: Path, label: str) -> None:
        if not (target.exists() or os.path.lexists(target)):
            return
        try:
            target.unlink(missing_ok=True)
            removed.append(label)
        except OSError as exc:
            errors.append(f"{label}: {exc}")

    # 1. Remove XDG autostart entries (current miku.desktop + legacy linux-cat-pet.desktop)
    auto_main = autostart_path or get_autostart_path()
    auto_legacy = _get_legacy_autostart_path(auto_main)
    _try_unlink(auto_main, str(auto_main))
    if auto_legacy != auto_main:
        _try_unlink(auto_legacy, str(auto_legacy))

    # 2. Remove config.json and its parent directory if empty
    cfg = config_path or get_config_path()
    _try_unlink(cfg, str(cfg))
    cfg_dir = cfg.parent
    if cfg_dir.is_dir() and (cfg_dir.name == "linux-cat-pet" or config_path is not None):
        try:
            if not any(cfg_dir.iterdir()):
                cfg_dir.rmdir()
                removed.append(f"{cfg_dir}/")
        except OSError as exc:
            errors.append(f"{cfg_dir}: {exc}")

    # 3. Remove optional application launcher desktop entries created by install.sh
    if data_home is not None:
        xdg_data = Path(data_home)
    else:
        xdg_env = os.environ.get("XDG_DATA_HOME", "").strip()
        xdg_data = Path(xdg_env) if xdg_env else (Path.home() / ".local" / "share")
    apps_dir = xdg_data / "applications"
    _try_unlink(apps_dir / "linux-cat-pet.desktop", str(apps_dir / "linux-cat-pet.desktop"))
    miku_app_desktop = apps_dir / "miku.desktop"
    if miku_app_desktop.is_file():
        try:
            text = miku_app_desktop.read_text(encoding="utf-8", errors="ignore")
            if "cat_pet" in text or "Miku — Desktop Cat" in text or "linux-cat-pet" in text:
                _try_unlink(miku_app_desktop, str(miku_app_desktop))
        except OSError:
            pass

    # 4. Clean GNOME custom hotkey if running on user desktop (or requested explicitly)
    should_clean_gnome = default_scope if remove_gnome_shortcut is None else bool(remove_gnome_shortcut)
    removed_gnome = _remove_gnome_custom_keybinding() if should_clean_gnome else False

    return CleanupReport(
        removed_paths=tuple(removed),
        removed_gnome_shortcut=removed_gnome,
        errors=tuple(errors),
    )


def format_cleanup_summary(report: CleanupReport) -> str:
    """Format a concise human-readable summary for a `CleanupReport`."""
    items: List[str] = [
        Path(p.rstrip("/\\")).name + ("/" if p.endswith(("/", "\\")) else "")
        for p in report.removed_paths
    ]
    if report.removed_gnome_shortcut:
        items.append("GNOME hotkey")
    if report.errors:
        prefix = f"Cleaned: {', '.join(items)}. " if items else ""
        return f"{prefix}Errors: {'; '.join(report.errors)}"
    if not items:
        loc_hint = "APPDATA or Startup Registry" if os.name == "nt" else "~/.config"
        return f"Already clean — no config or autostart entries remained in {loc_hint}."
    return f"Removed {', '.join(items)}. No Miku config or autostart entries remain."


def setup_wayland_hotkey(hotkey_spec: str) -> Tuple[bool, str]:
    """
    Register the toggle-hide shortcut on GNOME via `gsettings`, or return clear
    manual paste instructions for Hyprland / Sway / KDE.
    """
    try:
        mods, key = parse_hotkey_spec(hotkey_spec)
    except ValueError as exc:
        return False, f"Invalid hotkey specification: {exc}"

    canonical = _format_canonical_hotkey(mods, key)
    session = detect_linux_session()
    if session.os_name != "linux":
        return False, "Wayland shortcut registration is only available on Linux."

    cmd = get_miku_exec_command(("--toggle-hide",))
    if session.compositor == "gnome":
        gsettings = shutil.which("gsettings")
        if not gsettings:
            return (
                False,
                f"gsettings not found. Add manually in GNOME Settings -> Keyboard -> Custom Shortcuts: {cmd}",
            )
        reloc_schema = f"{_GNOME_MK_SCHEMA}.custom-keybinding:{_GNOME_MK_ENTRY_PATH}"
        accel = _format_gnome_accel(mods, key)

        bindings = _read_gnome_custom_keybindings(gsettings)
        if bindings is None:
            return (
                False,
                f"Could not read GNOME gsettings. Add a Custom Shortcut manually for: {cmd}",
            )
        if _GNOME_MK_ENTRY_PATH not in bindings:
            bindings.append(_GNOME_MK_ENTRY_PATH)

        gv_list = _format_gsettings_str_list(bindings)
        calls = (
            [gsettings, "set", reloc_schema, "name", "Miku Toggle Hide"],
            [gsettings, "set", reloc_schema, "command", cmd],
            [gsettings, "set", reloc_schema, "binding", accel],
            [gsettings, "set", _GNOME_MK_SCHEMA, "custom-keybindings", gv_list],
        )
        for call_args in calls:
            if _run_short_subprocess(call_args, timeout=1.5) is None:
                return (
                    False,
                    f"gsettings update failed. Add a Custom Shortcut manually for: {cmd}",
                )
        return True, f"Registered GNOME shortcut {canonical} ({accel}) -> {cmd}"

    if session.compositor == "hyprland":
        snippet = _format_hyprland_hotkey(mods, key, cmd)
        return False, f"Manual paste preferred on Hyprland (~/.config/hypr/hyprland.conf):\n{snippet}"
    if session.compositor == "sway":
        snippet = _format_sway_hotkey(mods, key, cmd)
        return False, f"Manual paste preferred on Sway (~/.config/sway/config):\n{snippet}"
    if session.compositor == "kde":
        return (
            False,
            f"Configure in KDE System Settings -> Keyboard -> Shortcuts -> Add New -> Command or Script:\n{cmd} (Shortcut: {canonical})",
        )
    if session.session_type == "x11":
        return False, f"Session uses X11; native X11GlobalHotkey binds {canonical} directly."
    return False, f"Bind a custom shortcut in your compositor to run:\n{cmd}"


# ---------------------------------------------------------------------------
# In-device auto-updater (with mandatory SHA-256 verification)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstallInfo:
    mode: str           # "appimage" | "tarball" | "source" | "readonly"
    arch: str           # normalized "x86_64" / "aarch64" / etc.
    install_path: Path
    writable: bool
    reason: str = ""


@dataclass(frozen=True)
class ReleaseUpdateInfo:
    tag: str
    version: str
    html_url: str
    asset_name: str
    asset_url: str
    checksums_url: str
    has_update: bool


def _normalize_arch(raw: Optional[str] = None) -> str:
    machine = (raw if raw is not None else platform.machine()).strip().lower()
    if machine in ("x86_64", "amd64", "x64"):
        return "x86_64"
    if machine in ("aarch64", "arm64", "armv8l", "armv8b"):
        return "aarch64"
    return machine or "unknown"


def _is_dir_writable(dir_path: Path) -> bool:
    if not dir_path.exists() or not dir_path.is_dir():
        return False
    mode = os.W_OK | (os.X_OK if os.name == "posix" else 0)
    return os.access(dir_path, mode)


def detect_install_mode() -> InstallInfo:
    arch = _normalize_arch()
    if os.environ.get("FLATPAK_ID") or Path("/.flatpak-info").exists():
        return InstallInfo(
            mode="readonly",
            arch=arch,
            install_path=Path(sys.executable).resolve(),
            writable=False,
            reason="Installed via Flatpak; update with flatpak update.",
        )
    if os.environ.get("SNAP"):
        return InstallInfo(
            mode="readonly",
            arch=arch,
            install_path=Path(sys.executable).resolve(),
            writable=False,
            reason="Installed via Snap; update with snap refresh.",
        )

    appimage = os.environ.get("APPIMAGE", "").strip()
    if appimage:
        app_path = Path(appimage).expanduser()
        writable = _is_dir_writable(app_path.parent)
        if not writable:
            return InstallInfo(
                mode="readonly",
                arch=arch,
                install_path=app_path,
                writable=False,
                reason=f"AppImage directory is read-only: {app_path.parent}",
            )
        return InstallInfo(
            mode="appimage",
            arch=arch,
            install_path=app_path,
            writable=True,
            reason="",
        )

    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        install_dir = exe_path.parent
        ro_prefixes = ("/usr/", "/bin/", "/lib/", "/nix/store/")
        is_system = os.name == "posix" and str(install_dir).startswith(ro_prefixes)
        writable = (not is_system) and _is_dir_writable(install_dir) and _is_dir_writable(install_dir.parent)
        if not writable:
            return InstallInfo(
                mode="readonly",
                arch=arch,
                install_path=install_dir,
                writable=False,
                reason=f"Install directory is read-only: {install_dir}",
            )
        is_win_exe = exe_path.suffix.lower() == ".exe"
        mode_name = "winzip" if is_win_exe else "tarball"
        return InstallInfo(
            mode=mode_name,
            arch=arch,
            install_path=install_dir,
            writable=True,
            reason="",
        )

    src_root = Path(__file__).resolve().parent.parent
    return InstallInfo(
        mode="source",
        arch=arch,
        install_path=src_root,
        writable=_is_dir_writable(src_root),
        reason="Running from Python source; update via git pull or release package.",
    )


def parse_sha256sums(text: str) -> Dict[str, str]:
    """Parse `SHA256SUMS.txt` into `{basename: lowercase_64_hex_digest}`."""
    result: Dict[str, str] = {}
    if not text:
        return result
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+[*]?(.+)$", line)
        if m:
            digest = m.group(1).lower()
            fname = m.group(2).strip().replace("\\", "/")
            base = fname.rsplit("/", 1)[-1].strip()
            if base:
                result[base] = digest
            continue
        m_bsd = re.match(r"^SHA256\s*\((.+)\)\s*=\s*([0-9a-fA-F]{64})$", line)
        if m_bsd:
            fname = m_bsd.group(1).strip().replace("\\", "/")
            digest = m_bsd.group(2).lower()
            base = fname.rsplit("/", 1)[-1].strip()
            if base:
                result[base] = digest
    return result


def _select_release_asset(
    assets_by_name: Dict[str, str],
    arch: str,
    mode: str,
) -> Tuple[str, str]:
    arch_aliases = {
        "x86_64": ("x86_64", "amd64"),
        "aarch64": ("aarch64", "arm64"),
    }.get(arch, (arch,))

    def _find_appimage() -> Tuple[str, str]:
        for a in arch_aliases:
            exact = f"Miku-{a}.AppImage"
            if exact in assets_by_name:
                return exact, assets_by_name[exact]
        for name, url in assets_by_name.items():
            low = name.lower()
            if low.endswith(".appimage") and any(a in low for a in arch_aliases):
                return name, url
        return "", ""

    def _find_tarball() -> Tuple[str, str]:
        for a in arch_aliases:
            exact = f"miku-linux-{a}.tar.gz"
            if exact in assets_by_name:
                return exact, assets_by_name[exact]
        for name, url in assets_by_name.items():
            low = name.lower()
            if low.endswith((".tar.gz", ".tgz")) and any(a in low for a in arch_aliases):
                return name, url
        return "", ""

    def _find_winzip() -> Tuple[str, str]:
        for a in arch_aliases:
            exact = f"miku-windows-{a}.zip"
            if exact in assets_by_name:
                return exact, assets_by_name[exact]
        for name, url in assets_by_name.items():
            low = name.lower()
            if low.endswith(".zip") and "windows" in low and any(a in low for a in arch_aliases):
                return name, url
        return "", ""

    if mode == "winzip":
        return _find_winzip()
    if mode == "tarball":
        return _find_tarball()
    if mode == "appimage":
        return _find_appimage()
    if platform.system().lower() == "windows":
        name, url = _find_winzip()
        if name:
            return name, url
    name, url = _find_appimage()
    if name:
        return name, url
    return _find_tarball()


def fetch_release_update_info(
    current_version: str,
    arch: Optional[str] = None,
    mode: Optional[str] = None,
    timeout: float = 8.0,
    api_url: str = _DEFAULT_RELEASE_API_URL,
) -> Optional[ReleaseUpdateInfo]:
    """Query GitHub Releases API synchronously and match asset + SHA256SUMS.txt."""
    if not str(api_url).startswith(("https://", "http://")):
        return None
    detected = detect_install_mode() if (arch is None or mode is None) else None
    target_arch = _normalize_arch(arch) if arch is not None else detected.arch  # type: ignore[union-attr]
    target_mode = mode if mode is not None else detected.mode  # type: ignore[union-attr]

    try:
        req = urllib.request.Request(
            api_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"miku-desktop-cat/{current_version}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(262144).decode("utf-8", errors="ignore")
        obj = json.loads(raw)
    except Exception:
        return None

    if not isinstance(obj, dict):
        return None
    tag = str(obj.get("tag_name") or "").strip()
    if not tag or _parse_version_key(tag) is None:
        return None

    html_url = str(obj.get("html_url") or "").strip()
    if not html_url.startswith(("https://", "http://")):
        html_url = _DEFAULT_RELEASE_PAGE_URL

    assets_by_name: Dict[str, str] = {}
    raw_assets = obj.get("assets")
    if isinstance(raw_assets, list):
        for item in raw_assets:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            dl_url = str(item.get("browser_download_url") or "").strip()
            if name and dl_url.startswith(("https://", "http://")):
                assets_by_name[name] = dl_url

    checksums_url = assets_by_name.get("SHA256SUMS.txt", "")
    if not checksums_url:
        for name, dl_url in assets_by_name.items():
            if name.lower() in ("sha256sums.txt", "sha256sums"):
                checksums_url = dl_url
                break

    asset_name, asset_url = _select_release_asset(assets_by_name, target_arch, target_mode)
    return ReleaseUpdateInfo(
        tag=tag,
        version=tag.lstrip("vV"),
        html_url=html_url,
        asset_name=asset_name,
        asset_url=asset_url,
        checksums_url=checksums_url,
        has_update=_is_newer_version(tag, current_version),
    )


def download_and_verify_update(
    info: ReleaseUpdateInfo,
    dest_dir: Path,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_flag: Optional[threading.Event] = None,
    timeout: float = 30.0,
) -> Tuple[bool, Optional[Path], str]:
    """
    Download `SHA256SUMS.txt` and the release artifact into `dest_dir`, verify its
    SHA-256 hex digest strictly, and delete any partial files on mismatch/error/cancel.
    """
    if cancel_flag is not None and cancel_flag.is_set():
        return False, None, "Update download cancelled."
    if not info.asset_url or not info.asset_name:
        return False, None, "No compatible release asset found for this system."
    if "/" in info.asset_name or "\\" in info.asset_name or info.asset_name in (".", ".."):
        return False, None, f"Unsafe release asset filename: {info.asset_name!r}"
    if not info.checksums_url:
        return False, None, "Release is missing SHA256SUMS.txt; refusing unverified update."
    if not info.asset_url.startswith(("https://", "http://")) or not info.checksums_url.startswith(
        ("https://", "http://")
    ):
        return False, None, "Refusing non-HTTP(S) update URL."

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, None, f"Cannot create download directory: {exc}"

    try:
        csum_req = urllib.request.Request(
            info.checksums_url,
            headers={"User-Agent": f"miku-desktop-cat/{info.version}"},
        )
        with urllib.request.urlopen(csum_req, timeout=timeout) as csum_resp:
            sums_raw = csum_resp.read(_MAX_CHECKSUM_BYTES).decode("utf-8", errors="ignore")
    except Exception as exc:
        return False, None, f"Failed to fetch SHA256SUMS.txt: {exc}"

    if cancel_flag is not None and cancel_flag.is_set():
        return False, None, "Update download cancelled."

    sums = parse_sha256sums(sums_raw)
    expected_sha = sums.get(info.asset_name, "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        return False, None, f"Missing SHA-256 entry for {info.asset_name} in SHA256SUMS.txt."

    final_path = dest_dir / info.asset_name
    part_path: Optional[Path] = None
    try:
        fd, raw_part = tempfile.mkstemp(prefix=f".{info.asset_name}.", suffix=".part", dir=str(dest_dir))
        os.close(fd)
        part_path = Path(raw_part)

        dl_req = urllib.request.Request(
            info.asset_url,
            headers={"User-Agent": f"miku-desktop-cat/{info.version}"},
        )
        hasher = hashlib.sha256()
        downloaded = 0
        with urllib.request.urlopen(dl_req, timeout=timeout) as resp:
            headers = getattr(resp, "headers", None)
            total_bytes = 0
            if headers is not None:
                try:
                    total_bytes = max(0, int(headers.get("Content-Length") or 0))
                except (TypeError, ValueError):
                    total_bytes = 0

            with open(part_path, "wb") as fh:
                while True:
                    if cancel_flag is not None and cancel_flag.is_set():
                        return False, None, "Update download cancelled."
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > _MAX_UPDATE_DOWNLOAD_BYTES:
                        return False, None, "Downloaded update exceeds maximum allowed size."
                    fh.write(chunk)
                    hasher.update(chunk)
                    if progress_cb is not None:
                        try:
                            progress_cb(downloaded, total_bytes)
                        except Exception:
                            pass

        if cancel_flag is not None and cancel_flag.is_set():
            return False, None, "Update download cancelled."

        actual_sha = hasher.hexdigest().lower()
        if not hmac.compare_digest(actual_sha, expected_sha):
            return (
                False,
                None,
                f"SHA-256 verification failed for {info.asset_name} "
                f"(expected {expected_sha[:12]}..., got {actual_sha[:12]}...).",
            )

        os.replace(part_path, final_path)
        part_path = None
        return True, final_path, f"Verified {info.asset_name} (SHA-256 OK)."
    except Exception as exc:
        return False, None, f"Download failed: {exc}"
    finally:
        if part_path is not None:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass


def _safe_extract_tar(archive_path: Path, extract_root: Path) -> Tuple[bool, str]:
    extract_root_resolved = extract_root.resolve()
    try:
        with tarfile.open(archive_path, "r:*") as tf:
            members = tf.getmembers()
            if not members:
                return False, "Update tar archive is empty."

            symlink_paths: set[PurePosixPath] = set()
            for member in members:
                if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                    return False, f"Rejected unsafe device/FIFO entry in archive: {member.name}"

                raw_name = member.name.replace("\\", "/")
                if (
                    not raw_name
                    or raw_name.startswith("/")
                    or (len(raw_name) >= 2 and raw_name[1] == ":")
                ):
                    return False, f"Rejected absolute path in archive: {member.name}"

                posix_name = PurePosixPath(raw_name)
                if ".." in posix_name.parts:
                    return False, f"Rejected path traversal in archive: {member.name}"

                target_path = (extract_root / raw_name).resolve()
                if not target_path.is_relative_to(extract_root_resolved):
                    return False, f"Rejected archive entry escaping root: {member.name}"

                if member.issym():
                    link_raw = member.linkname.replace("\\", "/")
                    if (
                        not link_raw
                        or link_raw.startswith("/")
                        or (len(link_raw) >= 2 and link_raw[1] == ":")
                    ):
                        return False, f"Rejected absolute symlink in archive: {member.name} -> {member.linkname}"
                    link_base = (extract_root / raw_name).parent
                    norm_target = os.path.normpath(os.path.join(str(link_base), link_raw))
                    if not Path(norm_target).resolve().is_relative_to(extract_root_resolved):
                        return False, f"Rejected symlink escaping root: {member.name} -> {member.linkname}"
                    symlink_paths.add(posix_name)
                elif member.islnk():
                    link_raw = member.linkname.replace("\\", "/")
                    if (
                        not link_raw
                        or link_raw.startswith("/")
                        or (len(link_raw) >= 2 and link_raw[1] == ":")
                        or ".." in PurePosixPath(link_raw).parts
                    ):
                        return False, f"Rejected unsafe hardlink in archive: {member.name} -> {member.linkname}"
                    hard_target = (extract_root / link_raw).resolve()
                    if not hard_target.is_relative_to(extract_root_resolved):
                        return False, f"Rejected hardlink escaping root: {member.name} -> {member.linkname}"

            for member in members:
                posix_name = PurePosixPath(member.name.replace("\\", "/"))
                if any(parent in symlink_paths for parent in posix_name.parents):
                    return False, f"Rejected archive entry traversing symlink directory: {member.name}"

            use_data_filter = "filter" in inspect.signature(tf.extract).parameters
            for member in members:
                if use_data_filter:
                    tf.extract(member, path=extract_root, filter="data")
                else:
                    tf.extract(member, path=extract_root)
        return True, ""
    except (tarfile.TarError, OSError, ValueError) as exc:
        return False, f"Archive extraction failed: {exc}"


def apply_update_and_prepare_relaunch(
    downloaded_path: Path,
    install_info: InstallInfo,
    argv: Optional[Sequence[str]] = None,
) -> Tuple[bool, List[str], str]:
    """
    Apply a verified update artifact (`appimage` atomic `os.replace`, or `tarball`
    safe extraction + `.bak` directory swap) and return `(ok, relaunch_argv, msg)`.
    Preserves user config and autostart paths.
    """
    extra_argv = [str(a) for a in argv] if argv is not None else []
    if not downloaded_path.is_file():
        return False, [], f"Downloaded update file not found: {downloaded_path}"
    if not install_info.writable or install_info.mode in ("source", "readonly"):
        return False, [], install_info.reason or f"Install mode {install_info.mode!r} is not auto-updatable."

    if install_info.mode == "appimage":
        if downloaded_path.name.lower().endswith((".tar.gz", ".tgz", ".tar")):
            return False, [], "Expected an AppImage file for AppImage update."
        target = install_info.install_path
        if not _is_dir_writable(target.parent):
            return False, [], f"AppImage directory is not writable: {target.parent}"

        staged_path: Optional[Path] = None
        try:
            fd, raw_staged = tempfile.mkstemp(
                prefix=f".{target.name}.", suffix=".new", dir=str(target.parent)
            )
            os.close(fd)
            staged_path = Path(raw_staged)
            shutil.copyfile(downloaded_path, staged_path)
            os.chmod(staged_path, 0o755)
            os.replace(staged_path, target)
            staged_path = None
            return True, [str(target), *extra_argv], f"Updated AppImage at {target}"
        except OSError as exc:
            return False, [], f"Failed to replace AppImage: {exc}"
        finally:
            if staged_path is not None:
                try:
                    staged_path.unlink(missing_ok=True)
                except OSError:
                    pass

    if install_info.mode == "tarball":
        install_dir = install_info.install_path
        if install_dir.exists() and not install_dir.is_dir():
            return False, [], f"Expected directory for tarball install path: {install_dir}"
        parent_dir = install_dir.parent
        if not _is_dir_writable(parent_dir):
            return False, [], f"Install parent directory is not writable: {parent_dir}"

        staging_dir = Path(tempfile.mkdtemp(prefix=f".{install_dir.name}.upd_", dir=str(parent_dir)))
        extract_dir = staging_dir / "extract"
        bak_dir = parent_dir / f".{install_dir.name}.bak"
        try:
            extract_dir.mkdir(parents=True, exist_ok=True)
            ok, err = _safe_extract_tar(downloaded_path, extract_dir)
            if not ok:
                return False, [], err

            entries = list(extract_dir.iterdir())
            if not entries:
                return False, [], "Extracted update archive contains no files."
            new_root = entries[0] if (len(entries) == 1 and entries[0].is_dir()) else extract_dir

            for exe_name in ("miku", "start-miku.sh"):
                exe_cand = new_root / exe_name
                if exe_cand.is_file():
                    try:
                        os.chmod(exe_cand, 0o755)
                    except OSError:
                        pass

            if bak_dir.exists():
                shutil.rmtree(bak_dir)

            moved_old = False
            try:
                if install_dir.exists():
                    os.rename(install_dir, bak_dir)
                    moved_old = True
                os.rename(new_root, install_dir)
            except OSError as exc:
                if moved_old and bak_dir.exists() and not install_dir.exists():
                    try:
                        os.rename(bak_dir, install_dir)
                    except OSError:
                        pass
                return False, [], f"Failed to swap install directory: {exc}"

            if bak_dir.exists():
                shutil.rmtree(bak_dir, ignore_errors=True)

            exe_candidates: List[Path] = []
            if getattr(sys, "frozen", False):
                exe_candidates.append(install_dir / Path(sys.executable).name)
            exe_candidates.extend([install_dir / "miku", install_dir / "start-miku.sh"])
            relaunch_exe = next((c for c in exe_candidates if c.is_file()), install_dir / "miku")
            if relaunch_exe.is_file():
                try:
                    os.chmod(relaunch_exe, 0o755)
                except OSError:
                    pass
            return True, [str(relaunch_exe), *extra_argv], f"Updated installation at {install_dir}"
        except OSError as exc:
            return False, [], f"Failed to update tarball installation: {exc}"
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

    if install_info.mode == "winzip":
        from .platform_win import apply_winzip_update_and_prepare_relaunch

        return apply_winzip_update_and_prepare_relaunch(
            downloaded_path,
            install_info.install_path,
            argv=extra_argv,
        )

    return False, [], f"Unsupported install mode: {install_info.mode!r}"


# ---------------------------------------------------------------------------
# Non-blocking GitHub Release update checker
# ---------------------------------------------------------------------------


def _parse_version_key(version_str: str) -> Optional[Tuple[Tuple[int, ...], int]]:
    cleaned = version_str.strip().lstrip("vV")
    if not cleaned:
        return None
    core_part = cleaned.split("+", 1)[0]
    if "-" in core_part:
        main_part, _pre = core_part.split("-", 1)
        stability = 0
    else:
        main_part = core_part
        stability = 1
    nums = [int(n) for n in re.findall(r"\d+", main_part)]
    if not nums:
        return None
    return (tuple(nums), stability)


def _is_newer_version(latest: str, current: str) -> bool:
    l_key = _parse_version_key(latest)
    c_key = _parse_version_key(current)
    if l_key is None or c_key is None:
        return False
    l_nums, l_stab = l_key
    c_nums, c_stab = c_key
    max_len = max(len(l_nums), len(c_nums))
    l_pad = l_nums + (0,) * (max_len - len(l_nums))
    c_pad = c_nums + (0,) * (max_len - len(c_nums))
    return (l_pad, l_stab) > (c_pad, c_stab)


def check_latest_release_async(
    current_version: str,
    callback: Callable[[Optional[Tuple[str, str]]], None],
    timeout: float = 6.0,
    api_url: str = _DEFAULT_RELEASE_API_URL,
) -> None:
    """
    Check GitHub Releases API on a daemon thread without blocking UI.
    Invokes `callback((latest_tag, html_url))` if a newer version exists,
    `callback((current_version, ""))` if already up-to-date, or `callback(None)` on error.
    """

    def _worker() -> None:
        result: Optional[Tuple[str, str]] = None
        try:
            req = urllib.request.Request(
                api_url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"miku-desktop-cat/{current_version}",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(65536).decode("utf-8", errors="ignore")
            obj = json.loads(raw)
            if isinstance(obj, dict):
                tag = str(obj.get("tag_name") or "").strip()
                url = str(obj.get("html_url") or "").strip()
                if tag and _parse_version_key(tag) is not None:
                    if _is_newer_version(tag, current_version):
                        if not url.startswith(("https://", "http://")):
                            url = _DEFAULT_RELEASE_PAGE_URL
                        result = (tag, url)
                    else:
                        result = (current_version, "")
        except Exception:
            result = None

        try:
            callback(result)
        except Exception:
            pass

    threading.Thread(target=_worker, name="miku-update-check", daemon=True).start()
