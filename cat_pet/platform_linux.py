"""Linux desktop integration: X11 EWMH hints, ShapeInput click-through, taskbar bounds, and Wayland cursor helpers."""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import platform
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .brain import ScreenBounds


@dataclass(frozen=True)
class SessionInfo:
    os_name: str
    session_type: str      # "x11", "wayland", or ""
    desktop: str
    compositor: str        # "hyprland", "sway", "kde", "gnome", "xfce", "unknown"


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

        if platform.system().lower() != "linux" or not os.environ.get("DISPLAY"):
            return

        try:
            lib_x11_name = ctypes.util.find_library("X11") or "libX11.so.6"
            lib_xext_name = ctypes.util.find_library("Xext") or "libXext.so.6"
            x11 = ctypes.cdll.LoadLibrary(lib_x11_name)
            xext = ctypes.cdll.LoadLibrary(lib_xext_name)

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
            x11.XSendEvent.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                ctypes.c_long, ctypes.c_void_p,
            ]
            x11.XFlush.argtypes = [ctypes.c_void_p]
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]

            xext.XShapeCombineRectangles.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                ctypes.c_int, ctypes.c_int,
                ctypes.POINTER(_XRectangle), ctypes.c_int,
                ctypes.c_int, ctypes.c_int,
            ]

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
    (Hyprland UNIX IPC socket, throttled Sway IPC fallback). Returns None if unsupported.
    """

    def __init__(self, compositor: str) -> None:
        self.compositor = compositor
        self._hypr_sock: Optional[Path] = None
        self._last_query_ts: float = 0.0
        self._cached_pos: Optional[Tuple[int, int]] = None
        self._backoff_until: float = 0.0
        if compositor == "hyprland":
            sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
            xdg_rt = os.environ.get("XDG_RUNTIME_DIR", "")
            if sig and xdg_rt:
                cand = Path(xdg_rt) / "hypr" / sig / ".socket.sock"
                if cand.exists():
                    self._hypr_sock = cand

    def query(self) -> Optional[Tuple[int, int]]:
        import time

        now = time.monotonic()
        if now < self._backoff_until:
            return self._cached_pos

        if self._hypr_sock is not None:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(0.05)
                    s.connect(str(self._hypr_sock))
                    s.sendall(b"j/cursorpos")
                    data = s.recv(256).decode("utf-8", errors="ignore").strip()
                obj = json.loads(data)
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
            try:
                out = subprocess.check_output(
                    ["swaymsg", "-t", "get_seats", "-r"],
                    timeout=0.08,
                    stderr=subprocess.DEVNULL,
                )
                seats = json.loads(out.decode("utf-8", errors="ignore"))
                for seat in seats:
                    cur = seat.get("cursor")
                    if cur and "x" in cur and "y" in cur:
                        self._cached_pos = (int(cur["x"]), int(cur["y"]))
                        return self._cached_pos
            except Exception:
                self._backoff_until = now + 2.0
                return self._cached_pos

        return None
