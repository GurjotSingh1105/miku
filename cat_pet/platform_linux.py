"""Linux desktop integration: X11 EWMH hints, ShapeInput click-through, window/music probing, IPC, autostart, and Wayland helpers."""

from __future__ import annotations

import ast
import ctypes
import ctypes.util
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .brain import ScreenBounds


_DEFAULT_RELEASE_API_URL = "https://api.github.com/repos/GurjotSingh1105/miku/releases/latest"
_DEFAULT_RELEASE_PAGE_URL = "https://github.com/GurjotSingh1105/miku/releases/latest"
_GNOME_COMPANION_DEST = "org.miku.DesktopCompanion"
_GNOME_COMPANION_PATH = "/org/miku/DesktopCompanion"
_GNOME_COMPANION_IFACE = "org.miku.DesktopCompanion"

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


# ---------------------------------------------------------------------------
# Shared subprocess, IPC, and GNOME companion DBus helpers
# ---------------------------------------------------------------------------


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
    meipass = getattr(sys, "_MEIPASS", None)
    appdir = env.get("APPDIR", "").strip()
    if not cur or (not meipass and not appdir and not getattr(sys, "frozen", False)):
        return env

    bad_prefixes: List[str] = []
    for cand in (meipass, appdir):
        if cand:
            bad_prefixes.append(os.path.normpath(str(cand)))
    if getattr(sys, "frozen", False):
        bad_prefixes.append(os.path.normpath(os.path.dirname(sys.executable)))
    if not bad_prefixes:
        return env

    sep = os.pathsep if (os.pathsep in cur or (os.name == "nt" and not cur.startswith("/"))) else ":"
    kept: List[str] = []
    for entry in cur.split(sep):
        if not entry:
            continue
        norm = os.path.normpath(entry)
        if any(norm == p or norm.startswith(p + os.sep) for p in bad_prefixes):
            continue
        kept.append(entry)

    if kept:
        env["LD_LIBRARY_PATH"] = sep.join(kept)
    else:
        env.pop("LD_LIBRARY_PATH", None)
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

        # Hyprland state
        self._hypr_sock: Optional[Path] = None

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
        if self._dpy and self._x11 is not None:
            try:
                self._x11.XCloseDisplay(self._dpy)
            except Exception:
                pass
            self._dpy = None
        if self._mode == "x11":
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
        self._closed = False

        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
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
        return self._sock is not None and not self._closed

    def poll_commands(self) -> List[str]:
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
    if af_unix is None or not clean_cmd:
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


def is_autostart_enabled(path: Optional[Path] = None) -> bool:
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


def set_autostart(
    enabled: bool,
    assets_dir: Optional[Path] = None,
    path: Optional[Path] = None,
) -> bool:
    """Create or remove `~/.config/autostart/miku.desktop` cleanly."""
    desktop_path = path or get_autostart_path()
    if not enabled:
        try:
            desktop_path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    appimage = os.environ.get("APPIMAGE", "").strip()
    if appimage:
        exec_line = _quote_desktop_exec(appimage)
    elif getattr(sys, "frozen", False):
        exec_line = _quote_desktop_exec(sys.executable)
    else:
        run_sh = Path(__file__).resolve().parent.parent / "run.sh"
        if run_sh.is_file():
            exec_line = _quote_desktop_exec(str(run_sh))
        else:
            exec_line = f"{_quote_desktop_exec(sys.executable)} -m cat_pet.main"

    icon_candidates: List[Path] = []
    if assets_dir is not None:
        icon_candidates.append(Path(assets_dir) / "tray_icon.png")
    icon_candidates.append(Path(__file__).resolve().parent.parent / "assets" / "tray_icon.png")
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        icon_candidates.append(Path(meipass) / "assets" / "tray_icon.png")
    icon_candidates.append(Path(sys.executable).resolve().parent / "miku.png")

    icon_path = next((cand for cand in icon_candidates if cand.is_file()), None)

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

    try:
        desktop_path.parent.mkdir(parents=True, exist_ok=True)
        desktop_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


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
