"""Native Windows desktop integration: Win32 foreground window/fullscreen probe, RegisterHotKey, Startup Registry, loopback IPC, ZIP updater, and cleanup."""

from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .brain import ScreenBounds

if os.name == "nt":
    import ctypes.wintypes as _wintypes
    import winreg
else:  # pragma: no cover - imported safely on non-Windows systems
    _wintypes = None
    winreg = None  # type: ignore[assignment]


_WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_WINDOWS_RUN_VALUE = "MikuDesktopCat"
_WINDOWS_SHELL_CLASSES = frozenset({
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "notifyiconoverflowwindow",
    "windows.ui.core.corewindow",
    "tasklistthumbnailwnd",
})

_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_HWND_TOPMOST = -1
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010

_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000

_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012
_WM_APP_REBIND = 0x8001

_WIN_MOD_MAP = {
    "Alt": _MOD_ALT,
    "Ctrl": _MOD_CONTROL,
    "Shift": _MOD_SHIFT,
    "Super": _MOD_WIN,
}

_WIN_VK_MAP: Dict[str, int] = {
    "Space": 0x20,
    "Return": 0x0D,
    "Escape": 0x1B,
    "Tab": 0x09,
    "BackSpace": 0x08,
    "Delete": 0x2E,
    "Insert": 0x2D,
    "Home": 0x24,
    "End": 0x23,
    "Page_Up": 0x21,
    "Page_Down": 0x22,
    "Left": 0x25,
    "Up": 0x26,
    "Right": 0x27,
    "Down": 0x28,
    "comma": 0xBC,
    "period": 0xBE,
    "slash": 0xBF,
    "backslash": 0xDC,
    "minus": 0xBD,
    "equal": 0xBB,
    "plus": 0xBB,
    "grave": 0xC0,
    "semicolon": 0xBA,
    "apostrophe": 0xDE,
    "bracketleft": 0xDB,
    "bracketright": 0xDD,
}


@dataclass(frozen=True)
class WinWindowRect:
    """Windows foreground window rect matching `platform_linux.WindowRect` fields."""

    x: int
    y: int
    width: int
    height: int
    window_id: int = 0
    title: str = ""


def _resolve_win_vk(key: str) -> int:
    if key in _WIN_VK_MAP:
        return _WIN_VK_MAP[key]
    if len(key) == 1 and key.isascii():
        ch = key.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
    if len(key) >= 2 and key[0] == "F" and key[1:].isdigit():
        fn = int(key[1:])
        if 1 <= fn <= 24:
            return 0x6F + fn  # VK_F1..VK_F24 (0x70..0x87)
    return 0


def parse_windows_hotkey(
    spec: str,
    parse_fn: Callable[[str], Tuple[Tuple[str, ...], str]],
) -> Tuple[str, int, int]:
    """Validate and convert *spec* into `(canonical_spec, fsModifiers, vk)`."""
    mods, key = parse_fn(spec)
    if not mods and not (len(key) >= 2 and key[0] == "F" and key[1:].isdigit()):
        raise ValueError("Global hotkey must include at least one modifier (Ctrl, Alt, Shift, or Super).")

    vk = _resolve_win_vk(key)
    if not vk:
        raise ValueError(f"Unsupported Windows virtual key for {key!r}.")

    fs_mods = 0
    for m in mods:
        fs_mods |= _WIN_MOD_MAP[m]
    canonical = "+".join((*mods, key)) if mods else key
    return canonical, fs_mods, vk


def _win32_libs() -> Tuple[Optional[object], Optional[object], Optional[object]]:
    if os.name != "nt":
        return None, None, None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        try:
            dwmapi = ctypes.windll.dwmapi
        except Exception:
            dwmapi = None
        return user32, kernel32, dwmapi
    except Exception:
        return None, None, None


def get_windows_appdata_dir() -> Path:
    appdata = os.environ.get("APPDATA", "").strip()
    base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    return base / "linux-cat-pet"


def get_windows_local_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "linux-cat-pet"
    if os.name == "nt":
        return Path.home() / "AppData" / "Local" / "linux-cat-pet"
    return Path(tempfile.gettempdir()) / "linux-cat-pet"


def get_windows_ipc_state_path() -> Path:
    return get_windows_local_dir() / "ipc.json"


def _win_rect_to_logical(
    left: int,
    top: int,
    right: int,
    bottom: int,
    dpi: int,
) -> Tuple[int, int, int, int]:
    """Scale physical Win32 coordinates to logical Qt DIP coordinates cleanly."""
    scale = max(1.0, float(dpi) / 96.0) if dpi > 0 else 1.0
    if abs(scale - 1.0) < 1e-4:
        return left, top, max(0, right - left), max(0, bottom - top)
    lx = int(round(left / scale))
    ly = int(round(top / scale))
    lw = max(0, int(round((right - left) / scale)))
    lh = max(0, int(round((bottom - top) / scale)))
    return lx, ly, lw, lh


def get_foreground_window_rect(self_win_id: int = 0) -> Optional[WinWindowRect]:
    """Return active foreground Win32 window rect in logical DIPs, ignoring shells/self/minimized."""
    user32, _k32, dwmapi = _win32_libs()
    if user32 is None or _wintypes is None:
        return None
    try:
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd or (self_win_id and hwnd == int(self_win_id)):
            return None
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return None

        if dwmapi is not None:
            cloaked = _wintypes.DWORD(0)
            hr_cloak = dwmapi.DwmGetWindowAttribute(
                hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
            )
            if hr_cloak == 0 and cloaked.value != 0:
                return None

        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls_buf, len(cls_buf))
        if cls_buf.value.strip().lower() in _WINDOWS_SHELL_CLASSES:
            return None

        rect = _wintypes.RECT()
        got_rect = False
        if dwmapi is not None:
            hr_ext = dwmapi.DwmGetWindowAttribute(
                hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
            )
            got_rect = (hr_ext == 0)
        if not got_rect:
            got_rect = bool(user32.GetWindowRect(hwnd, ctypes.byref(rect)))
        if not got_rect or rect.right <= rect.left or rect.bottom <= rect.top:
            return None

        dpi = 96
        if hasattr(user32, "GetDpiForWindow"):
            try:
                dpi = int(user32.GetDpiForWindow(hwnd) or 96)
            except Exception:
                dpi = 96

        title_buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title_buf, len(title_buf))
        x, y, w, h = _win_rect_to_logical(rect.left, rect.top, rect.right, rect.bottom, dpi)
        if w <= 0 or h <= 0:
            return None
        return WinWindowRect(x=x, y=y, width=w, height=h, window_id=hwnd, title=title_buf.value)
    except Exception:
        return None


def assert_window_topmost(win_id: int) -> None:
    """Keep a Qt window perched above the Windows taskbar without stealing focus."""
    if not win_id or os.name != "nt":
        return
    user32, _k32, _dwm = _win32_libs()
    if user32 is None:
        return
    try:
        user32.SetWindowPos(
            int(win_id),
            _HWND_TOPMOST,
            0,
            0,
            0,
            0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
        )
    except Exception:
        pass


class WindowsActiveWindowProbe:
    """Throttled active-window reader for Windows desktops."""

    def __init__(self, self_win_id: int = 0) -> None:
        self._self_win_id = int(self_win_id or 0)
        self._cached: Optional[WinWindowRect] = None
        self._last_query_ts: float = -10.0
        self._available = os.name == "nt" and _wintypes is not None

    @property
    def available(self) -> bool:
        return self._available

    def set_self_window_id(self, win_id: int) -> None:
        self._self_win_id = int(win_id or 0)

    def query(self, self_win_id: Optional[int] = None) -> Optional[WinWindowRect]:
        if not self._available:
            return None
        now = time.monotonic()
        if now - self._last_query_ts < 0.25:
            return self._cached
        self._last_query_ts = now
        effective_self = self._self_win_id if self_win_id is None else int(self_win_id or 0)
        self._cached = get_foreground_window_rect(effective_self)
        return self._cached

    def close(self) -> None:
        self._available = False
        self._cached = None


class WindowsGlobalHotkey:
    """
    Thread-isolated Win32 `RegisterHotKey` global hotkey listener (`hwnd=None`).
    Survives overlay window hide/show transitions cleanly without losing focus.
    """

    def __init__(
        self,
        spec: Optional[str] = "Ctrl+Alt+M",
        *,
        parse_fn: Optional[Callable[[str], Tuple[Tuple[str, ...], str]]] = None,
    ) -> None:
        if parse_fn is None:
            from .platform_linux import parse_hotkey_spec as parse_fn

        self._parse_fn = parse_fn
        self._available = False
        self._bound = False
        self._closed = False
        self._spec = ""
        self._last_error = ""
        self._triggered = threading.Event()
        self._lock = threading.Lock()
        self._thread_id = 0
        self._ready = threading.Event()
        self._rebind_done = threading.Event()
        self._pending_rebind: Optional[Tuple[str, int, int]] = None
        self._rebind_result: Tuple[bool, str] = (False, "Windows global hotkeys unavailable.")
        self._thread: Optional[threading.Thread] = None

        user32, kernel32, _ = _win32_libs()
        if user32 is None or kernel32 is None or _wintypes is None:
            self._last_error = "Windows global hotkeys are unavailable on this platform."
            return

        self._user32 = user32
        self._kernel32 = kernel32
        self._available = True
        self._thread = threading.Thread(target=self._msg_loop, name="miku-win-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)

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

    def _msg_loop(self) -> None:
        assert _wintypes is not None
        self._thread_id = int(self._kernel32.GetCurrentThreadId())
        msg = _wintypes.MSG()
        # Force Windows to allocate this thread's message queue before signaling ready
        self._user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._ready.set()

        currently_registered = False
        try:
            while True:
                rc = int(self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if rc <= 0:
                    break
                if msg.message == _WM_HOTKEY:
                    self._triggered.set()
                elif msg.message == _WM_APP_REBIND:
                    req = self._pending_rebind
                    if req is None:
                        self._rebind_result = (False, "No hotkey payload.")
                    else:
                        canonical, fs_mods, vk = req
                        if currently_registered:
                            self._user32.UnregisterHotKey(None, 1)
                            currently_registered = False
                        ok = bool(self._user32.RegisterHotKey(None, 1, fs_mods | _MOD_NOREPEAT, vk))
                        if ok:
                            currently_registered = True
                            self._spec = canonical
                            self._bound = True
                            self._last_error = ""
                            self._rebind_result = (True, f"Global hotkey bound to {canonical}")
                        else:
                            err_code = int(self._kernel32.GetLastError() or 0)
                            if err_code == 1409:
                                err_msg = f"Hotkey {canonical} is already registered by another app."
                            else:
                                err_msg = f"Could not register {canonical} (Win32 error {err_code})."
                            self._bound = False
                            self._last_error = err_msg
                            self._rebind_result = (False, err_msg)
                    self._rebind_done.set()
        finally:
            if currently_registered:
                try:
                    self._user32.UnregisterHotKey(None, 1)
                except Exception:
                    pass
            self._bound = False

    def rebind(self, spec: str) -> Tuple[bool, str]:
        if self._closed or not self._available:
            msg = self._last_error or "Windows global hotkeys are unavailable."
            return False, msg
        try:
            canonical, fs_mods, vk = parse_windows_hotkey(spec, self._parse_fn)
        except ValueError as exc:
            self._last_error = str(exc)
            return False, self._last_error

        with self._lock:
            if self._closed or not self._thread_id:
                return False, "Windows hotkey thread is not active."
            self._rebind_done.clear()
            self._pending_rebind = (canonical, fs_mods, vk)
            if not self._user32.PostThreadMessageW(self._thread_id, _WM_APP_REBIND, 0, 0):
                self._last_error = "Failed to signal Windows hotkey thread."
                return False, self._last_error
            if not self._rebind_done.wait(timeout=1.5):
                self._last_error = "Timed out waiting for Windows hotkey registration."
                return False, self._last_error
            return self._rebind_result

    def poll_triggered(self) -> bool:
        if self._closed or not self._bound:
            return False
        if self._triggered.is_set():
            self._triggered.clear()
            return True
        return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._bound = False
        if self._available and self._thread_id:
            try:
                self._user32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None


# ---------------------------------------------------------------------------
# Windows Registry Startup (Autostart) helpers
# ---------------------------------------------------------------------------


def _build_windows_autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    py_path = Path(sys.executable or "python.exe")
    pyw = py_path.with_name("pythonw.exe")
    exe = str(pyw if pyw.is_file() else py_path)
    launcher = Path(__file__).resolve().parent.parent / "launcher.py"
    if launcher.is_file():
        return subprocess.list2cmdline([exe, str(launcher)])
    return subprocess.list2cmdline([exe, "-m", "cat_pet.main"])


def is_windows_autostart_enabled() -> bool:
    if os.name != "nt" or winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WINDOWS_RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _rtype = winreg.QueryValueEx(key, _WINDOWS_RUN_VALUE)
            return bool(str(val).strip())
    except OSError:
        return False


def set_windows_autostart(enabled: bool) -> bool:
    if os.name != "nt" or winreg is None:
        return False
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, _WINDOWS_RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if not enabled:
                try:
                    winreg.DeleteValue(key, _WINDOWS_RUN_VALUE)
                except FileNotFoundError:
                    pass
                return True
            cmd = _build_windows_autostart_command()
            winreg.SetValueEx(key, _WINDOWS_RUN_VALUE, 0, winreg.REG_SZ, cmd)
            return True
    except OSError:
        return False


def refresh_windows_autostart_if_enabled() -> bool:
    if not is_windows_autostart_enabled():
        return False
    return set_windows_autostart(True)


# ---------------------------------------------------------------------------
# Windows Loopback Single-Instance IPC
# ---------------------------------------------------------------------------


def _read_ipc_state(state_path: Path) -> Optional[Tuple[int, str]]:
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    port = data.get("port")
    token = data.get("token")
    if isinstance(port, int) and 1 <= port <= 65535 and isinstance(token, str) and token:
        return port, token
    return None


class WindowsIpcServer:
    """Non-blocking token-authenticated localhost TCP listener for CLI triggers on Windows."""

    def __init__(self, state_path: Optional[Path] = None) -> None:
        self.state_path = state_path or get_windows_ipc_state_path()
        self._sock: Optional[socket.socket] = None
        self._token: str = ""
        self._closed = False

        existing = _read_ipc_state(self.state_path)
        if existing is not None:
            port, _tok = existing
            live = False
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                    live = True
            except OSError:
                live = False
            if live:
                return
            try:
                self.state_path.unlink(missing_ok=True)
            except OSError:
                return

        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(8)
            srv.setblocking(False)
            port = int(srv.getsockname()[1])
            self._token = secrets.token_hex(16)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"port": port, "pid": os.getpid(), "token": self._token}),
                encoding="utf-8",
            )
            os.replace(tmp, self.state_path)
            self._sock = srv
        except OSError:
            if self._sock is not None:
                try:
                    self._sock.close()
                except Exception:
                    pass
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
                conn.settimeout(0.03)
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
                    parts = line.strip().split(None, 1)
                    if len(parts) == 2 and hmac.compare_digest(parts[0], self._token):
                        cmd = parts[1].strip()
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
                self.state_path.unlink(missing_ok=True)
            except OSError:
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def send_windows_ipc_command(
    cmd: str, state_path: Optional[Path] = None, timeout: float = 0.5
) -> bool:
    clean_cmd = cmd.strip()
    if not clean_cmd:
        return False
    path = state_path or get_windows_ipc_state_path()
    state = _read_ipc_state(path)
    if state is None:
        return False
    port, token = state
    payload = f"{token} {clean_cmd}\n".encode("utf-8")[:256]
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(payload)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Windows Safe ZIP Extraction, Detachable Self-Update & Uninstall Cleanup
# ---------------------------------------------------------------------------


def safe_extract_zip(archive_path: Path, extract_root: Path) -> Tuple[bool, str]:
    """Safely extract a release `.zip` archive into *extract_root* blocking Zip Slip & symlinks."""
    extract_root_resolved = extract_root.resolve()
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = zf.infolist()
            if not infos:
                return False, "Update zip archive is empty."

            for info in infos:
                # Reject Unix symlinks encoded in external_attr
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    return False, f"Rejected symlink entry in zip archive: {info.filename}"

                raw_name = info.filename.replace("\\", "/")
                if (
                    not raw_name
                    or raw_name.startswith("/")
                    or (len(raw_name) >= 2 and raw_name[1] == ":")
                ):
                    return False, f"Rejected unsafe path in zip archive: {info.filename}"
                posix_name = PurePosixPath(raw_name)
                if ".." in posix_name.parts:
                    return False, f"Rejected path traversal in zip archive: {info.filename}"
                dest = (extract_root / raw_name).resolve()
                if not dest.is_relative_to(extract_root_resolved):
                    return False, f"Rejected zip entry escaping root: {info.filename}"

            zf.extractall(extract_root)
        return True, ""
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return False, f"Zip extraction failed: {exc}"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def apply_winzip_update_and_prepare_relaunch(
    downloaded_path: Path,
    install_dir: Path,
    argv: Optional[Sequence[str]] = None,
    *,
    pid: Optional[int] = None,
) -> Tuple[bool, List[str], str]:
    """
    Stage a verified Windows portable `.zip` update next to `install_dir` and build
    a detached PowerShell swap+relaunch script (Windows locks open `.exe`/`.dll` handles).
    """
    if not install_dir.exists() or not install_dir.is_dir():
        return False, [], f"Windows install directory does not exist: {install_dir}"
    parent_dir = install_dir.parent
    if not (os.access(install_dir, os.W_OK) and os.access(parent_dir, os.W_OK)):
        return False, [], f"Install directory is not writable: {install_dir}"

    staging_dir = Path(tempfile.mkdtemp(prefix=f".{install_dir.name}.upd_", dir=str(parent_dir)))
    extract_dir = staging_dir / "extract"
    try:
        extract_dir.mkdir(parents=True, exist_ok=True)
        ok, err = safe_extract_zip(downloaded_path, extract_dir)
        if not ok:
            shutil.rmtree(staging_dir, ignore_errors=True)
            return False, [], err

        entries = list(extract_dir.iterdir())
        if not entries:
            shutil.rmtree(staging_dir, ignore_errors=True)
            return False, [], "Extracted Windows update archive is empty."
        new_root = entries[0] if (len(entries) == 1 and entries[0].is_dir()) else extract_dir

        exe_candidates: List[Path] = []
        if getattr(sys, "frozen", False):
            exe_candidates.append(new_root / Path(sys.executable).name)
        exe_candidates.extend([new_root / "Miku.exe", new_root / "miku.exe"])
        staged_exe = next((c for c in exe_candidates if c.is_file()), None)
        if staged_exe is None:
            shutil.rmtree(staging_dir, ignore_errors=True)
            return False, [], "Windows update archive is missing Miku.exe."

        target_exe = install_dir / staged_exe.name
        bak_dir = parent_dir / f".{install_dir.name}.bak"
        extra_args = [str(a) for a in argv] if argv is not None else []
        wait_pid = int(pid if pid is not None else os.getpid())

        ps_fd, ps_raw = tempfile.mkstemp(prefix="miku-win-upd-", suffix=".ps1")
        os.close(ps_fd)
        ps_path = Path(ps_raw)
        ps_args_literal = (
            "@(" + ", ".join(_ps_quote(a) for a in extra_args) + ")" if extra_args else "@()"
        )
        script_lines = [
            f"$WaitPid = {wait_pid}",
            f"$InstallDir = {_ps_quote(str(install_dir))}",
            f"$NewRoot = {_ps_quote(str(new_root))}",
            f"$StagingDir = {_ps_quote(str(staging_dir))}",
            f"$BakDir = {_ps_quote(str(bak_dir))}",
            f"$TargetExe = {_ps_quote(str(target_exe))}",
            f"$ExtraArgs = {ps_args_literal}",
            "if (Test-Path -LiteralPath $StagingDir) { Set-Location -LiteralPath $StagingDir }",
            "$deadline = (Get-Date).AddSeconds(25)",
            "while ((Get-Date) -lt $deadline) {",
            "  if (-not (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue)) { break }",
            "  Start-Sleep -Milliseconds 120",
            "}",
            "Start-Sleep -Milliseconds 150",
            "if (Test-Path -LiteralPath $BakDir) { Remove-Item -LiteralPath $BakDir -Recurse -Force -ErrorAction SilentlyContinue }",
            "$swapped = $false",
            "for ($i = 0; $i -lt 10; $i++) {",
            "  $moved_old = $false",
            "  try {",
            "    if (Test-Path -LiteralPath $InstallDir) {",
            "      Move-Item -LiteralPath $InstallDir -Destination $BakDir -Force -ErrorAction Stop",
            "      $moved_old = $true",
            "    }",
            "    Move-Item -LiteralPath $NewRoot -Destination $InstallDir -Force -ErrorAction Stop",
            "    $swapped = $true",
            "    break",
            "  } catch {",
            "    if ($moved_old -and (Test-Path -LiteralPath $BakDir) -and -not (Test-Path -LiteralPath $InstallDir)) {",
            "      Move-Item -LiteralPath $BakDir -Destination $InstallDir -Force -ErrorAction SilentlyContinue",
            "    }",
            "    Start-Sleep -Milliseconds 250",
            "  }",
            "}",
            "if (-not $swapped -and (Test-Path -LiteralPath $NewRoot)) {",
            "  New-Item -ItemType Directory -Path $InstallDir -Force -ErrorAction SilentlyContinue | Out-Null",
            "  Get-ChildItem -LiteralPath $NewRoot -Force | ForEach-Object {",
            "    Copy-Item -LiteralPath $_.FullName -Destination $InstallDir -Recurse -Force -ErrorAction SilentlyContinue",
            "  }",
            "}",
            "if (Test-Path -LiteralPath $BakDir) { Remove-Item -LiteralPath $BakDir -Recurse -Force -ErrorAction SilentlyContinue }",
            "if (Test-Path -LiteralPath $StagingDir) { Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue }",
            "if (Test-Path -LiteralPath $TargetExe) {",
            "  if ($ExtraArgs.Count -gt 0) {",
            "    Start-Process -FilePath $TargetExe -WorkingDirectory $InstallDir -ArgumentList $ExtraArgs",
            "  } else {",
            "    Start-Process -FilePath $TargetExe -WorkingDirectory $InstallDir",
            "  }",
            "}",
            "Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue",
        ]
        ps_path.write_text("\n".join(script_lines) + "\n", encoding="utf-8")

        ps_exe = shutil.which("powershell") or shutil.which("pwsh") or "powershell.exe"
        relaunch_argv = [
            ps_exe,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(ps_path),
        ]
        return True, relaunch_argv, f"Staged Windows update for {install_dir}"
    except Exception as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        return False, [], f"Failed to stage Windows update: {exc}"


def cleanup_windows_user_data(
    *,
    appdata_dir: Optional[Path] = None,
    local_dir: Optional[Path] = None,
    clean_registry: bool = True,
) -> Tuple[List[str], List[str]]:
    """Clean Windows Registry autostart, Start Menu shortcut, APPDATA config, and LOCALAPPDATA IPC."""
    removed: List[str] = []
    errors: List[str] = []

    if clean_registry and is_windows_autostart_enabled():
        if set_windows_autostart(False):
            removed.append(f"HKCU\\{_WINDOWS_RUN_KEY}\\{_WINDOWS_RUN_VALUE}")
        else:
            errors.append("Registry Startup entry")

    roam_dir = appdata_dir or get_windows_appdata_dir()
    cfg_file = roam_dir / "config.json"
    if cfg_file.exists():
        try:
            cfg_file.unlink(missing_ok=True)
            removed.append(str(cfg_file))
        except OSError as exc:
            errors.append(f"{cfg_file}: {exc}")
    if roam_dir.is_dir():
        try:
            if not any(roam_dir.iterdir()):
                roam_dir.rmdir()
                removed.append(f"{roam_dir}\\")
        except OSError as exc:
            errors.append(f"{roam_dir}: {exc}")

    loc_dir = local_dir or get_windows_local_dir()
    ipc_file = loc_dir / "ipc.json"
    if ipc_file.exists():
        try:
            ipc_file.unlink(missing_ok=True)
            removed.append(str(ipc_file))
        except OSError as exc:
            errors.append(f"{ipc_file}: {exc}")
    if loc_dir.is_dir():
        try:
            if not any(loc_dir.iterdir()):
                loc_dir.rmdir()
                removed.append(f"{loc_dir}\\")
        except OSError:
            pass

    if os.name == "nt" and appdata_dir is None:
        appdata_root = os.environ.get("APPDATA", "").strip()
        if appdata_root:
            shortcut = Path(appdata_root) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Miku Desktop Cat.lnk"
            if shortcut.is_file():
                try:
                    shortcut.unlink(missing_ok=True)
                    removed.append(str(shortcut))
                except OSError as exc:
                    errors.append(f"{shortcut}: {exc}")

    return removed, errors
