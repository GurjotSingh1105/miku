"""Lightweight procedural sound effects engine for the desktop cat pet."""

from __future__ import annotations

import math
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

try:
    import winsound as _winsound  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - non-Windows
    _winsound = None  # type: ignore[assignment]


SOUND_EVENTS: Tuple[str, ...] = (
    "purr",
    "meow",
    "chirp",
    "miku39",
    "boing",
    "portal_in",
    "portal_out",
)
SAMPLE_RATE: int = 22050
EVENT_COOLDOWN_SEC: float = 0.18
MAX_CONCURRENT_PROCS: int = 2


def _clean_subprocess_env() -> Dict[str, str]:
    """
    Return an environment dict safe for system audio helpers (`pw-play`,
    `paplay`, `aplay`), restoring `LD_LIBRARY_PATH` from `LD_LIBRARY_PATH_ORIG`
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
            norm_cand = os.path.normpath(str(cand))
            if norm_cand and norm_cand != os.sep:
                bad_prefixes.append(norm_cand)
    if getattr(sys, "frozen", False):
        exe_dir = os.path.normpath(os.path.dirname(sys.executable))
        if exe_dir and exe_dir != os.sep:
            bad_prefixes.append(exe_dir)
    if not bad_prefixes:
        return env

    if os.pathsep in cur:
        sep = os.pathsep
    elif os.name == "nt" and not cur.startswith("/") and (
        ":" not in cur or (len(cur) >= 2 and cur[1] == ":" and cur[0].isalpha())
    ):
        sep = os.pathsep
    else:
        sep = ":"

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


def _find_audio_player() -> Optional[Tuple[str, Tuple[str, ...]]]:
    """Return the first available Linux CLI audio player and its flags."""
    for binary, extra_args in (
        ("pw-play", ()),
        ("paplay", ()),
        ("aplay", ("-q",)),
    ):
        resolved = shutil.which(binary)
        if resolved:
            return (resolved, extra_args)
    return None


def _clamp_volume(volume: object, default: float = 0.35) -> float:
    """Clamp a volume value into [0.0, 1.0], falling back safely on invalid input."""
    if isinstance(volume, bool):
        return default
    try:
        vol = float(volume)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if not math.isfinite(vol):
        return default
    return max(0.0, min(1.0, vol))


def _fade_env(t: float, duration: float, attack: float, release: float) -> float:
    """Compute a smooth raised-cosine fade-in / fade-out envelope in [0.0, 1.0]."""
    env = 1.0
    if attack > 0.0 and t < attack:
        env *= 0.5 * (1.0 - math.cos(math.pi * t / attack))
    if release > 0.0 and t > duration - release:
        rem = max(0.0, duration - t)
        env *= 0.5 * (1.0 - math.cos(math.pi * rem / release))
    return env


def _synthesize_samples(event: str, volume: float) -> List[int]:
    """Generate 16-bit mono PCM samples for a named cat sound event."""
    vol = _clamp_volume(volume)
    master_scale = 0.78 * 32767.0 * vol
    samples: List[int] = []

    if event == "purr":
        duration = 0.38
        n_frames = int(SAMPLE_RATE * duration)
        for i in range(n_frames):
            t = i / SAMPLE_RATE
            flutter = 0.55 + 0.45 * math.sin(2.0 * math.pi * 26.0 * t)
            carrier = (
                0.65 * math.sin(2.0 * math.pi * 92.0 * t)
                + 0.25 * math.sin(2.0 * math.pi * 138.0 * t)
                + 0.10 * math.sin(2.0 * math.pi * 184.0 * t)
            )
            val = carrier * flutter * _fade_env(t, duration, 0.06, 0.11)
            samples.append(max(-32767, min(32767, int(round(val * master_scale)))))
        return samples

    if event == "meow":
        duration = 0.28
        n_frames = int(SAMPLE_RATE * duration)
        phase = 0.0
        for i in range(n_frames):
            t = i / SAMPLE_RATE
            u = t / duration
            if u < 0.35:
                s = 0.5 * (1.0 - math.cos(math.pi * (u / 0.35)))
                freq = 460.0 + 210.0 * s
            else:
                s = 0.5 * (1.0 - math.cos(math.pi * ((u - 0.35) / 0.65)))
                freq = 670.0 - 260.0 * s
            phase += 2.0 * math.pi * freq / SAMPLE_RATE
            wave_val = (
                0.78 * math.sin(phase)
                + 0.17 * math.sin(2.0 * phase)
                + 0.05 * math.sin(3.0 * phase)
            )
            val = wave_val * _fade_env(t, duration, 0.025, 0.085)
            samples.append(max(-32767, min(32767, int(round(val * master_scale)))))
        return samples

    if event == "chirp":
        duration = 0.16
        n_frames = int(SAMPLE_RATE * duration)
        phase = 0.0
        for i in range(n_frames):
            t = i / SAMPLE_RATE
            u = t / duration
            freq = 540.0 + 380.0 * (u ** 0.75) + 28.0 * math.sin(2.0 * math.pi * 38.0 * t)
            phase += 2.0 * math.pi * freq / SAMPLE_RATE
            wave_val = 0.84 * math.sin(phase) + 0.16 * math.sin(2.0 * phase)
            val = wave_val * _fade_env(t, duration, 0.015, 0.045)
            samples.append(max(-32767, min(32767, int(round(val * master_scale)))))
        return samples

    if event == "miku39":
        duration = 0.42
        n_frames = int(SAMPLE_RATE * duration)
        notes = ((0.00, 523.25), (0.11, 659.25), (0.22, 783.99))
        for i in range(n_frames):
            t = i / SAMPLE_RATE
            val = 0.0
            for start, freq in notes:
                if t >= start:
                    lt = t - start
                    n_dur = duration - start
                    n_env = _fade_env(lt, n_dur, 0.012, 0.06) * math.exp(-8.5 * lt)
                    note = (
                        0.86 * math.sin(2.0 * math.pi * freq * lt)
                        + 0.14 * math.sin(2.0 * math.pi * (2.0 * freq) * lt)
                    )
                    val += 0.55 * note * n_env
            samples.append(max(-32767, min(32767, int(round(val * master_scale)))))
        return samples

    if event == "boing":
        duration = 0.22
        n_frames = int(SAMPLE_RATE * duration)
        phase = 0.0
        for i in range(n_frames):
            t = i / SAMPLE_RATE
            u = t / duration
            freq = 250.0 + 310.0 * (1.0 - math.exp(-6.5 * u)) + 18.0 * math.sin(2.0 * math.pi * 24.0 * t)
            phase += 2.0 * math.pi * freq / SAMPLE_RATE
            wave_val = 0.88 * math.sin(phase) + 0.12 * math.sin(2.0 * phase)
            val = wave_val * _fade_env(t, duration, 0.012, 0.05) * math.exp(-3.2 * u)
            samples.append(max(-32767, min(32767, int(round(val * master_scale)))))
        return samples

    if event == "portal_in":
        duration = 0.32
        n_frames = int(SAMPLE_RATE * duration)
        phase = 0.0
        shimmer_phase = 0.0
        for i in range(n_frames):
            t = i / SAMPLE_RATE
            u = t / duration
            freq = 920.0 * (0.40 ** (u ** 0.85)) + 20.0 * math.sin(2.0 * math.pi * 24.0 * t)
            shimmer_freq = freq * 1.498
            phase += 2.0 * math.pi * freq / SAMPLE_RATE
            shimmer_phase += 2.0 * math.pi * shimmer_freq / SAMPLE_RATE
            shimmer_lfo = 0.72 + 0.28 * math.sin(2.0 * math.pi * 18.0 * t)
            wave_val = (
                0.62 * math.sin(phase)
                + 0.24 * shimmer_lfo * math.sin(shimmer_phase)
                + 0.14 * math.sin(2.0 * phase)
            )
            env = _fade_env(t, duration, 0.02, 0.09) * (0.55 + 0.45 * math.exp(-2.2 * u))
            val = wave_val * env
            samples.append(max(-32767, min(32767, int(round(val * master_scale)))))
        return samples

    if event == "portal_out":
        duration = 0.30
        n_frames = int(SAMPLE_RATE * duration)
        phase = 0.0
        pop_phase = 0.0
        for i in range(n_frames):
            t = i / SAMPLE_RATE
            u = t / duration
            freq = 400.0 + 620.0 * (1.0 - math.exp(-4.8 * u)) + 14.0 * math.sin(2.0 * math.pi * 26.0 * t)
            pop_freq = freq * 1.5
            phase += 2.0 * math.pi * freq / SAMPLE_RATE
            pop_phase += 2.0 * math.pi * pop_freq / SAMPLE_RATE
            wave_val = (
                0.58 * math.sin(phase)
                + 0.24 * math.sin(2.0 * phase)
                + 0.18 * math.sin(pop_phase)
            )
            env = (
                _fade_env(t, duration, 0.012, 0.085)
                * (0.65 + 0.35 * math.sin(math.pi * min(1.0, u * 0.9)))
                * math.exp(-1.8 * max(0.0, u - 0.35))
            )
            val = wave_val * env
            samples.append(max(-32767, min(32767, int(round(val * master_scale)))))
        return samples

    return samples


class SoundEngine:
    """Lazy procedural WAV synthesizer and non-blocking PipeWire/PulseAudio/ALSA player."""

    def __init__(self, enabled: bool = False, volume: float = 0.35) -> None:
        self.enabled: bool = bool(enabled)
        self.volume: float = _clamp_volume(volume)
        self._procs: List[subprocess.Popen[bytes]] = []
        self._last_played: Dict[str, float] = {}
        self._created_files: Set[Path] = set()
        self._runtime_dir: Optional[Path] = None
        self._cached_player_key: Optional[Tuple[int, str]] = None
        self._cached_player: Optional[Tuple[str, Tuple[str, ...]]] = None
        self._windows_active: bool = False
        self._lock = threading.Lock()

    def _resolve_player_locked(self) -> Optional[Tuple[str, Tuple[str, ...]]]:
        """Resolve and cache the active audio CLI player while honoring PATH/test mocks."""
        key = (id(shutil.which), os.environ.get("PATH", ""))
        if self._cached_player_key != key:
            self._cached_player = _find_audio_player()
            self._cached_player_key = key
        return self._cached_player

    def set_enabled(self, enabled: bool) -> None:
        """Enable or disable sound playback."""
        with self._lock:
            self.enabled = bool(enabled)
            self._reap_finished_locked()

    def set_volume(self, volume: float) -> None:
        """Set playback volume clamped to [0.0, 1.0]."""
        with self._lock:
            self.volume = _clamp_volume(volume, default=self.volume)

    def play(self, event: str) -> None:
        """Play a synthesized sound event asynchronously if enabled and allowed."""
        try:
            with self._lock:
                self._reap_finished_locked()
                if not self.enabled or self.volume <= 0.0:
                    return
                if event not in SOUND_EVENTS:
                    return
                sys_os = platform.system().lower()
                if sys_os not in ("linux", "windows"):
                    return

                now = time.monotonic()
                last = self._last_played.get(event)
                if last is not None and (now - last) < EVENT_COOLDOWN_SEC:
                    return

                if sys_os == "windows":
                    if _winsound is None:
                        return
                    wav_path = self._ensure_clip_locked(event, self.volume)
                    if wav_path is None:
                        return
                    flags = (
                        _winsound.SND_FILENAME
                        | _winsound.SND_ASYNC
                        | getattr(_winsound, "SND_NODEFAULT", 0)
                    )
                    _winsound.PlaySound(str(wav_path), flags)
                    self._windows_active = True
                    self._last_played[event] = now
                    return

                player_info = self._resolve_player_locked()
                if player_info is None:
                    return
                if len(self._procs) >= MAX_CONCURRENT_PROCS:
                    return

                wav_path = self._ensure_clip_locked(event, self.volume)
                if wav_path is None:
                    return

                player_bin, extra_args = player_info
                cmd = [player_bin, *extra_args, str(wav_path)]
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        env=_clean_subprocess_env(),
                    )
                except OSError:
                    self._cached_player_key = None
                    return
                self._procs.append(proc)
                self._last_played[event] = now
        except Exception:
            return

    def cleanup(self) -> None:
        """Terminate running audio players and delete generated temporary WAV files."""
        with self._lock:
            if self._windows_active and _winsound is not None:
                try:
                    _winsound.PlaySound(None, getattr(_winsound, "SND_PURGE", 0))
                except Exception:
                    pass
                self._windows_active = False
            for proc in self._procs:
                try:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=0.3)
                        except Exception:
                            proc.kill()
                            proc.wait(timeout=0.2)
                except Exception:
                    pass
            self._procs.clear()

            for path in list(self._created_files):
                try:
                    path.unlink(missing_ok=True)
                except Exception:
                    pass
            self._created_files.clear()

            if self._runtime_dir is not None:
                try:
                    self._runtime_dir.rmdir()
                except Exception:
                    pass
                self._runtime_dir = None

    def _reap_finished_locked(self) -> None:
        """Reap completed child processes via poll() to avoid zombie processes."""
        alive: List[subprocess.Popen[bytes]] = []
        for proc in self._procs:
            try:
                if proc.poll() is None:
                    alive.append(proc)
            except Exception:
                pass
        self._procs = alive

    def _get_runtime_dir_locked(self) -> Optional[Path]:
        """Resolve and create the runtime SFX directory, falling back to tempfile."""
        if self._runtime_dir is not None and self._runtime_dir.is_dir():
            return self._runtime_dir

        candidates: List[Path] = []
        xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
        if xdg_runtime:
            candidates.append(Path(xdg_runtime) / "miku-sfx")
        candidates.append(Path(tempfile.gettempdir()) / "miku-sfx")

        for candidate in candidates:
            try:
                candidate.mkdir(parents=True, exist_ok=True)
                self._runtime_dir = candidate
                return candidate
            except Exception:
                continue
        return None

    def _ensure_clip_locked(self, event: str, volume: float) -> Optional[Path]:
        """Lazily synthesize and cache a volume-scaled WAV clip for the given event."""
        runtime_dir = self._get_runtime_dir_locked()
        if runtime_dir is None:
            return None

        bucket = max(1, min(100, int(round(volume * 100))))
        target = runtime_dir / f"{event}_v{bucket}.wav"
        if target.is_file():
            self._created_files.add(target)
            return target

        samples = _synthesize_samples(event, bucket / 100.0)
        if not samples:
            return None

        tmp_path = runtime_dir / f".{event}_v{bucket}.{os.getpid()}.tmp.wav"
        try:
            with wave.open(str(tmp_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
            os.replace(tmp_path, target)
            self._created_files.add(target)
            return target
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            return None
