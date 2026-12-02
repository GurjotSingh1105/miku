"""Deterministic unit and integration tests for Miku v1.1 features."""

from __future__ import annotations

import ctypes
import json
import math
import os
import random
import socket
import sys
import threading
import time
import urllib.error
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from cat_pet import main as cat_main
from cat_pet import platform_linux, sound
from cat_pet.brain import (
    ActiveWindowInfo,
    CatBrain,
    CatState,
    MonitorRect,
    ScreenBounds,
)
from cat_pet.config import PetConfig, load_config, save_config
from cat_pet.platform_linux import (
    ActiveWindowProbe,
    IpcServer,
    MprisMusicProbe,
    SessionInfo,
    WindowRect,
    _clean_subprocess_env,
    build_virtual_screen_bounds,
    check_latest_release_async,
    is_autostart_enabled,
    send_ipc_command,
    set_autostart,
)
from cat_pet.sound import EVENT_COOLDOWN_SEC, MAX_CONCURRENT_PROCS, SAMPLE_RATE, SOUND_EVENTS, SoundEngine


def _sim(brain: CatBrain, seconds: float, fps: int = 30):
    dt = 1.0 / fps
    snaps = []
    for _ in range(int(round(seconds * fps))):
        snaps.append(brain.step(dt))
    return snaps


# ---------------------------------------------------------------------------
# PetConfig v1.1 fields, clamping, and JSON persistence
# ---------------------------------------------------------------------------


def test_pet_config_new_fields_clamping_and_round_trip(tmp_path: Path) -> None:
    defaults = PetConfig()
    assert defaults.perch_on_windows is True
    assert defaults.mpris_reactive is True
    assert defaults.sound_enabled is True
    assert defaults.sound_volume == 0.35
    assert defaults.pomodoro_minutes == 0
    assert defaults.head_tracking is True

    # Sound volume clamping & invalid fallback
    for raw_vol, expected in (
        (-0.5, 0.0),
        (2.4, 1.0),
        (0.0, 0.0),
        (1.0, 1.0),
        (0.6, 0.6),
        (float("nan"), 0.35),
        (float("inf"), 0.35),
        ("bad", 0.35),
    ):
        c = PetConfig(sound_volume=raw_vol)  # type: ignore[arg-type]
        c.clamp()
        assert c.sound_volume == expected

    # Pomodoro interval validation (only 0, 25, 45 allowed)
    for raw_pomo, expected_pomo in (
        (0, 0),
        (25, 25),
        (45, 45),
        (25.0, 25),
        (15, 0),
        (-25, 0),
        (25.5, 0),
        (True, 0),
        ("nope", 0),
    ):
        c = PetConfig(pomodoro_minutes=raw_pomo)  # type: ignore[arg-type]
        c.clamp()
        assert c.pomodoro_minutes == expected_pomo

    # JSON save/load round-trip
    cfg_path = tmp_path / "nested" / "config.json"
    saved = PetConfig(
        pet_name="Miku",
        total_pets=39,
        perch_on_windows=False,
        mpris_reactive=False,
        sound_enabled=False,
        sound_volume=0.65,
        pomodoro_minutes=45,
        head_tracking=False,
    )
    save_config(saved, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded == saved

    # Corrupted/out-of-range JSON falls back and clamps cleanly
    cfg_path.write_text(
        json.dumps(
            {
                "sound_volume": 9.9,
                "pomodoro_minutes": 99,
                "perch_on_windows": 0,
                "mpris_reactive": 1,
                "head_tracking": 0,
                "sound_enabled": 1,
            }
        ),
        encoding="utf-8",
    )
    clamped = load_config(cfg_path)
    assert clamped.sound_volume == 1.0
    assert clamped.pomodoro_minutes == 0
    assert clamped.perch_on_windows is False
    assert clamped.mpris_reactive is True
    assert clamped.head_tracking is False
    assert clamped.sound_enabled is True


# ---------------------------------------------------------------------------
# SoundEngine lazy WAV generation, fallbacks, cooldown, concurrency & cleanup
# ---------------------------------------------------------------------------


def test_sound_engine_wav_fallbacks_cooldown_concurrency_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(sound.platform, "system", lambda: "Linux")

    now = {"t": 100.0}
    monkeypatch.setattr(sound.time, "monotonic", lambda: now["t"])

    spawned: List[Tuple[List[str], Dict[str, str]]] = []

    class FakeProc:
        def __init__(self, cmd: List[str], returncode: Optional[int] = None) -> None:
            self.cmd = cmd
            self._rc = returncode
            self.terminated = False

        def poll(self) -> Optional[int]:
            return self._rc

        def terminate(self) -> None:
            self.terminated = True
            self._rc = 0

        def kill(self) -> None:
            self._rc = -9

        def wait(self, timeout: Optional[float] = None) -> int:
            return 0 if self._rc is None else self._rc

    fake_procs: List[FakeProc] = []

    def fake_popen(cmd, stdin=None, stdout=None, stderr=None, env=None):
        spawned.append((list(cmd), dict(env or {})))
        p = FakeProc(list(cmd), returncode=None)
        fake_procs.append(p)
        return p

    monkeypatch.setattr(sound.subprocess, "Popen", fake_popen)

    # Graceful no-op when no audio player is installed
    monkeypatch.setattr(sound.shutil, "which", lambda _name: None)
    engine = SoundEngine(enabled=True, volume=0.35)
    engine.play("meow")
    assert spawned == []
    assert not (tmp_path / "miku-sfx").exists()

    # Player fallback order: pw-play -> paplay -> aplay -q, plus _clean_subprocess_env
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI777/lib")
    monkeypatch.setattr(sound.shutil, "which", lambda name: "/usr/bin/aplay" if name == "aplay" else None)

    engine.play("meow")
    assert len(spawned) == 1
    cmd0, env0 = spawned[0]
    assert cmd0[0] == "/usr/bin/aplay" and cmd0[1] == "-q"
    assert "LD_LIBRARY_PATH" not in env0
    wav_file = Path(cmd0[-1])
    assert wav_file.is_file()

    # Valid RIFF/WAV header and PCM framing
    raw_bytes = wav_file.read_bytes()
    assert raw_bytes[:4] == b"RIFF"
    assert raw_bytes[8:12] == b"WAVE"
    with wave.open(str(wav_file), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == SAMPLE_RATE
        assert wf.getnframes() > 0

    # Cooldown prevents rapid replay of same event within EVENT_COOLDOWN_SEC
    now["t"] += EVENT_COOLDOWN_SEC * 0.5
    engine.play("meow")
    assert len(spawned) == 1

    # Max concurrent proc cap (MAX_CONCURRENT_PROCS = 2)
    monkeypatch.setattr(sound.shutil, "which", lambda name: "/usr/bin/pw-play" if name == "pw-play" else None)
    now["t"] += 1.0
    engine.play("purr")
    assert len(spawned) == 2
    assert spawned[-1][0][0] == "/usr/bin/pw-play"

    # 2 procs still running -> 3rd play dropped
    engine.play("chirp")
    assert len(spawned) == 2

    # Reap one finished proc via poll() -> slot opens up
    fake_procs[0]._rc = 0
    for ev in ("chirp", "miku39", "boing", "portal_in", "portal_out"):
        now["t"] += 1.0
        fake_procs[-1]._rc = 0
        engine.play(ev)
    assert len(spawned) == 7

    # paplay fallback (no -q flag) and new volume bucket
    now["t"] += 1.0
    fake_procs[-1]._rc = 0
    engine.set_volume(0.8)
    monkeypatch.setattr(sound.shutil, "which", lambda name: "/usr/bin/paplay" if name == "paplay" else None)
    engine.play("meow")
    assert len(spawned) == 8
    assert spawned[-1][0][0] == "/usr/bin/paplay" and "-q" not in spawned[-1][0]

    # Disabled / zero volume / non-Linux / unknown event are clean no-ops
    now["t"] += 1.0
    fake_procs[-1]._rc = 0
    engine.play("not-an-event")
    engine.set_enabled(False)
    engine.play("purr")
    engine.set_enabled(True)
    engine.set_volume(0.0)
    engine.play("purr")
    engine.set_volume(0.5)
    monkeypatch.setattr(sound.platform, "system", lambda: "Windows")
    engine.play("purr")
    assert len(spawned) == 8

    # Start one still-running proc on Linux so cleanup() exercises termination
    monkeypatch.setattr(sound.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sound.shutil, "which", lambda name: "/usr/bin/pw-play" if name == "pw-play" else None)
    now["t"] += 1.0
    engine.play("purr")
    assert len(spawned) == 9

    # All 7 events synthesized valid WAVs in runtime dir (plus v80 meow & v50 purr)
    sfx_dir = tmp_path / "miku-sfx"
    created = list(sfx_dir.glob("*.wav"))
    assert len(created) == len(SOUND_EVENTS) + 2
    for ev in SOUND_EVENTS:
        ev_wav = sfx_dir / f"{ev}_v35.wav"
        assert ev_wav.is_file()
        with wave.open(str(ev_wav), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == SAMPLE_RATE
            assert wf.getnframes() > 0

    # Test _clean_subprocess_env stripping _MEIPASS directly in sound.py too
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/tmp/_MEI555", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI555/qt:/usr/lib")
    assert sound._clean_subprocess_env()["LD_LIBRARY_PATH"] == "/usr/lib"

    # cleanup() terminates active procs and removes generated temp WAVs + empty dir
    engine.cleanup()
    assert fake_procs[-1].terminated is True
    assert not sfx_dir.exists()


# ---------------------------------------------------------------------------
# Brain v1.1 features: multi-monitor, perching, head tracking, yarn ball,
# MPRIS vibing, time-of-day, Pomodoro, and IPC commands
# ---------------------------------------------------------------------------


def test_brain_multimonitor_taskbar_y_at_and_floor_following() -> None:
    mon_left = MonitorRect(left=0, top=0, right=1920, bottom=1080, taskbar_y=1038)
    mon_right = MonitorRect(left=1920, top=0, right=3840, bottom=1080, taskbar_y=1076)
    bounds = ScreenBounds(
        left=0,
        top=0,
        right=3840,
        bottom=1080,
        taskbar_y=1038,
        monitors=(mon_left, mon_right),
    )
    assert bounds.taskbar_y_at(400.0) == 1038
    assert bounds.taskbar_y_at(1920.0) == 1076
    assert bounds.taskbar_y_at(3000.0) == 1076
    assert bounds.taskbar_y_at(-20.0) == 1038
    assert bounds.taskbar_y_at(4000.0) == 1038

    # Also verify modest difference (e.g. 1038 vs 1040) follows smoothly without falling
    bounds_close = ScreenBounds(
        left=0,
        top=0,
        right=3840,
        bottom=1080,
        taskbar_y=1038,
        monitors=(
            MonitorRect(0, 0, 1920, 1080, taskbar_y=1038),
            MonitorRect(1920, 0, 3840, 1080, taskbar_y=1040),
        ),
    )
    cfg = PetConfig(cursor_mode="ignore", roam_mode="taskbar")
    brain = CatBrain(bounds_close, cfg, rng=random.Random(1))
    brain.x, brain.y = 1880.0, 1038.0
    brain.target_x, brain.target_y = 2050.0, 1040.0
    brain.facing_right = True
    brain._enter_state(CatState.WALK, duration=5.0)
    _sim(brain, 2.5)
    assert brain.x >= 1920.0
    assert abs(brain.y - 1040.0) < 0.5

    # Stepping onto a much lower taskbar (>18px drop) triggers FALLING and lands cleanly
    brain_drop = CatBrain(bounds, cfg, rng=random.Random(2))
    brain_drop.x, brain_drop.y = 1895.0, 1038.0
    brain_drop.target_x, brain_drop.target_y = 2050.0, 1076.0
    brain_drop.facing_right = True
    brain_drop._enter_state(CatState.WALK, duration=5.0)
    snaps = _sim(brain_drop, 2.5)
    assert any(s.state_name == "FALLING" for s in snaps)
    assert abs(brain_drop.y - 1076.0) < 0.5


def test_brain_active_window_perch_and_fall_on_minimize_or_disappear() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore", roam_mode="fullscreen", perch_on_windows=True)
    brain = CatBrain(bounds, cfg, rng=random.Random(5))

    win = ActiveWindowInfo(x=400, y=320, width=700, height=500, window_id=101, title="Terminal")
    brain.set_active_window(win)

    # Jump onto the window ledge
    brain._jump_to_window(win)
    snaps = _sim(brain, 2.0)
    assert any(s.state_name == "PERCH_WINDOW" for s in snaps)
    assert brain.state == CatState.PERCH_WINDOW
    assert abs(brain.y - 320.0) < 0.5

    # Small window shift keeps Miku perched and updates Y
    moved_win = ActiveWindowInfo(x=410, y=328, width=700, height=500, window_id=101, title="Terminal")
    brain.set_active_window(moved_win)
    assert brain.state == CatState.PERCH_WINDOW
    assert abs(brain.y - 328.0) < 0.5

    # Window disappears -> smooth transition to FALLING -> lands on taskbar
    brain.set_active_window(None)
    assert brain.state == CatState.FALLING
    _sim(brain, 2.0)
    assert abs(brain.y - 1038.0) < 0.5
    assert brain.state != CatState.PERCH_WINDOW

    # Re-perch via drag drop onto ledge, then minimize (height=0) -> falls cleanly
    brain.set_active_window(win)
    brain.start_drag(brain.x, brain.y - 40.0)
    brain.move_drag(700.0, 320.0 - 42.0, 0.033)
    brain.end_drag()
    _sim(brain, 0.4)
    assert brain.state == CatState.PERCH_WINDOW
    assert abs(brain.y - 320.0) < 0.5

    minimized = ActiveWindowInfo(x=400, y=320, width=700, height=0, window_id=101, title="Terminal")
    brain.set_active_window(minimized)
    assert brain.state == CatState.FALLING
    _sim(brain, 2.0)
    assert abs(brain.y - 1038.0) < 0.5


def test_brain_head_tracking_in_sit_idle_and_blink_preserved() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="playful", head_tracking=True, scale=1.0)
    brain = CatBrain(bounds, cfg, rng=random.Random(8))
    brain.x, brain.y = 960.0, 1038.0
    brain._enter_state(CatState.SIT_IDLE, duration=10.0)
    brain.next_blink_in = 10.0

    # Cursor to the left -> turn frame with facing_right=False, progressive turn_01..turn_03
    brain.set_cursor_pos(960.0 - 70.0, 1020.0, 0.033)
    snap_near_left = brain.step(0.033)
    assert snap_near_left.group == "turn"
    assert snap_near_left.frame_index == 1
    assert snap_near_left.facing_right is False

    brain.set_cursor_pos(960.0 - 380.0, 1020.0, 0.033)
    snap_far_left = brain.step(0.033)
    assert snap_far_left.group == "turn"
    assert snap_far_left.frame_index == 3
    assert snap_far_left.facing_right is False

    # Cursor to the right -> turn frame with facing_right=True
    brain.set_cursor_pos(960.0 + 220.0, 1020.0, 0.033)
    snap_right = brain.step(0.033)
    assert snap_right.group == "turn"
    assert snap_right.frame_index == 2
    assert snap_right.facing_right is True

    # Centered or out-of-range cursor returns to normal idle/blink frames
    brain.set_cursor_pos(960.0 + 10.0, 1020.0, 0.033)
    snap_center = brain.step(0.033)
    assert snap_center.group in ("idle", "blink")

    # Disabling head_tracking disables turn tracking
    cfg.head_tracking = False
    brain.set_cursor_pos(960.0 + 220.0, 1020.0, 0.033)
    snap_disabled = brain.step(0.033)
    assert snap_disabled.group in ("idle", "blink")

    # Blink cycle remains intact while head tracking is enabled
    cfg.head_tracking = True
    brain.next_blink_in = 0.02
    snap_blink = brain.step(0.05)
    assert brain.state == CatState.BLINK
    assert snap_blink.group == "blink"


def test_brain_yarn_ball_physics_bat_boing_and_ttl_expiration() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore", roam_mode="fullscreen", scale=1.0)
    brain = CatBrain(bounds, cfg, rng=random.Random(12))
    brain.x, brain.y = 300.0, 1038.0

    # Toss ball straight toward left wall & floor to verify wall + floor bounces
    brain.toss_ball(start_x=40.0, start_y=900.0, vx=-500.0, vy=120.0)
    assert brain.ball.active is True
    saw_wall_bounce = False
    saw_floor_bounce = False
    for _ in range(45):
        s = brain.step(1.0 / 30.0)
        assert s.ball_pos is not None
        if brain.ball.vx > 0:
            saw_wall_bounce = True
        if brain.ball.vy < 0 and brain.ball.y >= 1015.0:
            saw_floor_bounce = True
    assert saw_wall_bounce
    assert saw_floor_bounce

    # Place Miku right beside active ball with bat cooldown cleared -> bats ball + emits "boing" once
    brain.x, brain.y = 500.0, 1038.0
    brain.toss_ball(start_x=515.0, start_y=1020.0, vx=20.0, vy=0.0)
    brain._ball_bat_cooldown = 0.0
    snap_bat = brain.step(1.0 / 30.0)
    assert "boing" in snap_bat.sound_events
    assert any(p.kind == "sparkle" for p in snap_bat.particles)
    # Sound events are emitted once per step() frame and cleared on the next step()
    snap_next = brain.step(1.0 / 30.0)
    assert "boing" not in snap_next.sound_events

    # Clean TTL expiration deactivates ball and stops chasing
    brain.ball.ttl = 0.05
    _sim(brain, 0.2)
    assert brain.ball.active is False
    snap_expired = brain.step(1.0 / 30.0)
    assert snap_expired.ball_pos is None
    assert brain.state != CatState.CHASE


def test_brain_mpris_music_vibing_calm_vs_active_states() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore", mpris_reactive=True)
    brain = CatBrain(bounds, cfg, rng=random.Random(15))
    brain._enter_state(CatState.SIT_IDLE, duration=15.0)
    brain.next_blink_in = 30.0

    brain.set_music_playing(True, "Hatsune Miku - Tell Your World")
    snaps = _sim(brain, 3.0)
    assert any(p.kind == "note" for s in snaps for p in s.particles)

    # Does NOT interrupt RUN or JUMP_AIR
    brain.particles.clear()
    brain._music_note_timer = 0.01
    brain._music_vibe_cooldown = 0.01
    brain.target_x = 1800.0
    brain._enter_state(CatState.RUN, duration=5.0)
    brain.step(0.05)
    assert brain.state == CatState.RUN
    assert not any(p.kind == "note" for p in brain.particles)

    brain._music_note_timer = 0.01
    brain._music_vibe_cooldown = 0.01
    brain.vy = -200.0
    brain._enter_state(CatState.JUMP_AIR, duration=1.0)
    brain.step(0.05)
    assert brain.state == CatState.JUMP_AIR
    assert not any(p.kind == "note" for p in brain.particles)

    # Disabled mpris_reactive emits no notes
    cfg.mpris_reactive = False
    brain._enter_state(CatState.SIT_IDLE, duration=10.0)
    brain.next_blink_in = 30.0
    brain._music_note_timer = 0.01
    brain.step(0.05)
    assert not any(p.kind == "note" for p in brain.particles)


def test_brain_time_of_day_and_pomodoro_break() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore", allow_sleep_on_taskbar=True, pomodoro_minutes=25)

    # Late night (2 AM) increases nap tendency vs midday (2 PM)
    naps_night = 0
    naps_day = 0
    for seed in range(60):
        b_night = CatBrain(bounds, cfg, rng=random.Random(seed))
        b_night.energy = 0.42  # between 0.34 daytime threshold and 0.48 late-night threshold
        b_night.set_local_hour(2)
        b_night._pick_next_idle_or_roam()
        if b_night.state == CatState.SLEEP_SETTLE:
            naps_night += 1

        b_day = CatBrain(bounds, cfg, rng=random.Random(seed))
        b_day.energy = 0.42
        b_day.set_local_hour(14)
        b_day._pick_next_idle_or_roam()
        if b_day.state == CatState.SLEEP_SETTLE:
            naps_day += 1

    assert naps_night > naps_day
    assert naps_night == 60

    # Pomodoro timer fast-forwarded to 25 minutes triggers STRETCH + speech + "chirp"
    brain = CatBrain(bounds, cfg, rng=random.Random(30))
    brain.x, brain.y = 960.0, 1038.0
    brain.set_cursor_pos(980.0, 1020.0, 0.033)
    brain._pomodoro_elapsed = 25 * 60 - 0.02
    snap = brain.step(0.05)
    assert brain.state == CatState.STRETCH
    assert snap.speech_text == "stretch break~ ♪"
    assert "chirp" in snap.sound_events
    assert brain._pomodoro_elapsed < 1.0

    # reset_pomodoro resets elapsed counter
    brain._pomodoro_elapsed = 900.0
    brain.reset_pomodoro()
    assert brain._pomodoro_elapsed == 0.0


def test_brain_handle_ipc_commands() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore")
    brain = CatBrain(bounds, cfg, rng=random.Random(4))
    brain.x, brain.y = 900.0, 1038.0
    brain.set_cursor_pos(920.0, 1020.0, 0.033)

    brain.handle_ipc_command("call")
    snap_call = brain.step(0.033)
    assert brain.state == CatState.REACT_MIKU
    assert "chirp" in snap_call.sound_events

    brain.handle_ipc_command("jam")
    snap_jam = brain.step(0.033)
    assert brain.state == CatState.REACT_MIKU
    assert "miku39" in snap_jam.sound_events
    assert snap_jam.speech_text == "Miku! 39 ♪"

    brain.handle_ipc_command("toss")
    assert brain.ball.active is True
    brain.ball.active = False

    brain.handle_ipc_command("stretch")
    assert brain.state == CatState.STRETCH

    brain.handle_ipc_command("sleep")
    assert brain.state == CatState.SLEEP_SETTLE

    brain.handle_ipc_command("play")
    assert brain.state == CatState.PLAY


# ---------------------------------------------------------------------------
# platform_linux.py v1.1 features
# ---------------------------------------------------------------------------


def test_build_virtual_screen_bounds_multimonitor() -> None:
    monitors = [
        ((0, 0, 1920, 1080), (0, 0, 1920, 1036)),
        ((1920, 0, 2560, 1440), (1920, 32, 2560, 1408)),
    ]
    v_rect, primary_ty, per_mon = build_virtual_screen_bounds(
        monitors, taskbar_offset_px=3, primary_index=0
    )
    assert v_rect == (0, 0, 4480, 1440)
    assert primary_ty == 1039
    assert per_mon == [
        (0, 0, 1920, 1080, 1039, None),
        (1920, 0, 4480, 1440, 1438, 35),
    ]

    # Secondary primary index
    _, sec_ty, _ = build_virtual_screen_bounds(monitors, taskbar_offset_px=3, primary_index=1)
    assert sec_ty == 1438

    # Empty fallback
    assert build_virtual_screen_bounds([]) == ((0, 0, 1920, 1080), 1036, [])


def test_platform_clean_subprocess_env_strips_meipass_and_restores_orig(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/lib:/usr/lib64")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123:/usr/lib")
    env1 = _clean_subprocess_env()
    assert env1["LD_LIBRARY_PATH"] == "/usr/lib:/usr/lib64"

    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123")
    env2 = _clean_subprocess_env()
    assert "LD_LIBRARY_PATH" not in env2

    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/tmp/_MEI999", raising=False)
    monkeypatch.setenv("APPDIR", "/tmp/Miku.AppDir")
    monkeypatch.setenv(
        "LD_LIBRARY_PATH",
        "/tmp/_MEI999/PySide6/Qt/lib:/tmp/Miku.AppDir/usr/lib:/usr/local/lib",
    )
    env3 = _clean_subprocess_env()
    assert env3["LD_LIBRARY_PATH"] == "/usr/local/lib"


def test_ipc_server_and_send_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if hasattr(socket, "AF_UNIX"):
        import tempfile

        # Keep path short (< 108 bytes) for AF_UNIX sun_path portability
        with tempfile.TemporaryDirectory(prefix="mikuipc_") as short_dir:
            sock_path = Path(short_dir) / "cat.sock"
            srv = IpcServer(sock_path)
            assert srv.available is True
            assert send_ipc_command("call", socket_path=sock_path) is True
            assert send_ipc_command("toss", socket_path=sock_path) is True
            assert srv.poll_commands() == ["call", "toss"]

            # Live socket must not be clobbered by a second IpcServer
            srv2 = IpcServer(sock_path)
            assert srv2.available is False
            assert sock_path.exists()

            srv.close()
            assert not sock_path.exists()

            # Stale socket file is cleaned up and rebound
            sock_path.write_text("stale", encoding="utf-8")
            srv3 = IpcServer(sock_path)
            assert srv3.available is True
            srv3.close()
        return

    # Windows Python without AF_UNIX: verify graceful False AND mocked AF_UNIX round-trip
    sock_path = tmp_path / "cat.sock"
    no_af_srv = IpcServer(sock_path)
    assert no_af_srv.available is False
    assert send_ipc_command("call", socket_path=sock_path) is False

    listeners: Dict[str, Any] = {}

    class FakeConn:
        def __init__(self, srv_ref: "FakeUnixSocket") -> None:
            self._srv = srv_ref
            self._buf = bytearray()

        def settimeout(self, _t: float) -> None:
            pass

        def connect(self, addr: str) -> None:
            target = listeners.get(addr)
            if target is None or not target.listening:
                raise OSError("connection refused")
            self._srv = target

        def sendall(self, data: bytes) -> None:
            self._srv.pending.append(bytes(data))

        def recv(self, n: int) -> bytes:
            if not self._buf:
                return b""
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out

        def close(self) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    class FakeUnixSocket:
        def __init__(self, family: int, stype: int) -> None:
            self.family = family
            self.stype = stype
            self.addr: Optional[str] = None
            self.listening = False
            self.pending: List[bytes] = []
            self._incoming: List[bytes] = []

        def settimeout(self, _t: float) -> None:
            pass

        def setblocking(self, _b: bool) -> None:
            pass

        def bind(self, addr: str) -> None:
            Path(addr).write_text("sock", encoding="utf-8")
            self.addr = addr
            listeners[addr] = self

        def listen(self, _backlog: int) -> None:
            self.listening = True

        def connect(self, addr: str) -> None:
            target = listeners.get(addr)
            if target is None or not target.listening:
                raise OSError("connection refused")
            self._target = target

        def sendall(self, data: bytes) -> None:
            self._target.pending.append(bytes(data))

        def accept(self):
            if not self.pending:
                raise BlockingIOError()
            data = self.pending.pop(0)
            conn = FakeConn(self)
            conn._buf.extend(data)
            return conn, None

        def close(self) -> None:
            if self.addr and listeners.get(self.addr) is self:
                listeners.pop(self.addr, None)
            self.listening = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(socket, "AF_UNIX", 999, raising=False)
    monkeypatch.setattr(socket, "socket", lambda fam, st: FakeUnixSocket(fam, st))

    # Stale socket file is replaced cleanly
    sock_path.write_text("stale", encoding="utf-8")
    srv = IpcServer(sock_path)
    assert srv.available is True
    assert send_ipc_command("call", socket_path=sock_path) is True
    assert send_ipc_command("jam", socket_path=sock_path) is True
    assert srv.poll_commands() == ["call", "jam"]

    # Live socket preserved
    srv2 = IpcServer(sock_path)
    assert srv2.available is False
    assert sock_path.exists()

    srv.close()
    assert not sock_path.exists()


def test_autostart_set_and_is_enabled_with_appimage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desktop_path = tmp_path / "autostart" / "miku.desktop"
    monkeypatch.setenv("APPIMAGE", "/opt/Miku Cat.AppImage")

    assert is_autostart_enabled(desktop_path) is False
    assert set_autostart(True, assets_dir=PROJECT_ROOT / "assets", path=desktop_path) is True
    assert is_autostart_enabled(desktop_path) is True

    text = desktop_path.read_text(encoding="utf-8")
    assert 'Exec="/opt/Miku Cat.AppImage"' in text
    assert f"Icon={PROJECT_ROOT / 'assets' / 'tray_icon.png'}" in text
    assert "X-GNOME-Autostart-enabled=true" in text

    # Disabled flag inside desktop file respected
    desktop_path.write_text(text + "Hidden=true\n", encoding="utf-8")
    assert is_autostart_enabled(desktop_path) is False

    # Disable removes file cleanly
    assert set_autostart(False, path=desktop_path) is True
    assert not desktop_path.exists()
    assert is_autostart_enabled(desktop_path) is False


def test_active_window_probe_hyprland_sway_gnome_x11_and_backoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 1. Hyprland JSON + error backoff
    sock_file = tmp_path / ".socket.sock"
    sock_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(platform_linux, "_find_hyprland_socket", lambda: sock_file)
    hypr_calls = {"n": 0}

    def fake_hypr_ipc(sock: Path, cmd: bytes, timeout: float = 0.05, max_bytes: int = 65536):
        hypr_calls["n"] += 1
        if hypr_calls["n"] == 1:
            return {"at": [120, 80], "size": [900, 600], "address": "0x2a", "title": "Code"}
        if hypr_calls["n"] == 2:
            return {"hidden": True, "at": [0, 0], "size": [100, 100]}
        raise OSError("ipc error")

    monkeypatch.setattr(platform_linux, "_query_hyprland_ipc", fake_hypr_ipc)
    t_now = {"v": 100.0}
    monkeypatch.setattr(platform_linux.time, "monotonic", lambda: t_now["v"])

    hypr_probe = ActiveWindowProbe(SessionInfo("linux", "wayland", "hyprland", "hyprland"))
    assert hypr_probe.available is True
    rect = hypr_probe.query()
    assert rect == WindowRect(x=120, y=80, width=900, height=600, window_id=0x2A, title="Code")
    # Throttled within 0.25s returns cached without extra IPC call
    t_now["v"] = 100.1
    assert hypr_probe.query() == rect
    assert hypr_calls["n"] == 1
    # Hidden window returns None
    t_now["v"] = 100.5
    assert hypr_probe.query() is None
    # Error triggers 2.0s backoff
    t_now["v"] = 101.0
    assert hypr_probe.query() is None
    t_now["v"] = 102.0
    assert hypr_probe.query() is None
    assert hypr_calls["n"] == 3

    # 2. Sway tree JSON parsing
    sway_tree = {
        "type": "root",
        "nodes": [
            {
                "type": "con",
                "id": 77,
                "name": "Firefox",
                "pid": 1234,
                "focused": True,
                "rect": {"x": 50, "y": 40, "width": 1200, "height": 800},
            }
        ],
    }
    monkeypatch.setattr(platform_linux.shutil, "which", lambda name: "/usr/bin/swaymsg" if name == "swaymsg" else None)
    monkeypatch.setattr(platform_linux, "_run_short_subprocess", lambda args, timeout=0.15, on_proc=None: json.dumps(sway_tree))
    t_now["v"] = 200.0
    sway_probe = ActiveWindowProbe(SessionInfo("linux", "wayland", "sway", "sway"))
    assert sway_probe.query() == WindowRect(x=50, y=40, width=1200, height=800, window_id=77, title="Firefox")

    # 3. GNOME companion DBus + 10s absent backoff
    gnome_calls = {"n": 0}

    def fake_gnome(method: str, timeout: float = 0.05):
        gnome_calls["n"] += 1
        if gnome_calls["n"] == 1:
            return True, (200, 120, 800, 500, True, "Files")
        return False, None

    monkeypatch.setattr(platform_linux, "_query_gnome_companion", fake_gnome)
    t_now["v"] = 300.0
    gnome_probe = ActiveWindowProbe(SessionInfo("linux", "wayland", "gnome", "gnome"))
    assert gnome_probe.query() == WindowRect(x=200, y=120, width=800, height=500, window_id=0, title="Files")
    t_now["v"] = 301.0
    assert gnome_probe.query() is None
    # Still within 10s backoff -> does not invoke DBus again
    t_now["v"] = 305.0
    assert gnome_probe.query() is None
    assert gnome_calls["n"] == 2

    # 4. X11 ctypes parsing, _NET_FRAME_EXTENTS, self_win_id exclusion, and XFree cleanup
    class FakeX11:
        def __init__(self) -> None:
            self.freed = 0
            self.allocs = 0
            self._keepalive: Dict[int, Any] = {}
            self.active_win = 9001
            self.state_vals: List[int] = []
            self.type_vals: List[int] = []
            self.ext_vals: List[int] = [4, 4, 28, 4]
            self.title = b"Kitty"
            self.atoms = {
                b"_NET_ACTIVE_WINDOW": 1,
                b"_NET_WM_STATE_HIDDEN": 2,
                b"_NET_WM_STATE": 3,
                b"_NET_WM_WINDOW_TYPE": 4,
                b"_NET_WM_WINDOW_TYPE_DESKTOP": 5,
                b"_NET_WM_WINDOW_TYPE_DOCK": 6,
                b"_NET_FRAME_EXTENTS": 7,
                b"_GTK_FRAME_EXTENTS": 8,
                b"_NET_WM_NAME": 9,
                b"WM_NAME": 10,
            }

        def XOpenDisplay(self, _d):
            return 12345

        def XDefaultRootWindow(self, _d):
            return 100

        def XInternAtom(self, _d, name: bytes, _only_if_exists: int) -> int:
            return self.atoms.get(name, 0)

        def XSetErrorHandler(self, _cb):
            return 0

        def XGetWindowProperty(self, _d, _w, atom, _lo, _ll, _del, _req, atype, afmt, nitems, _ba, prop_ptr) -> int:
            atom_id = int(getattr(atom, "value", atom))
            if atom_id == 1:
                vals, fmt = [self.active_win], 32
            elif atom_id == 3:
                vals, fmt = self.state_vals, 32
            elif atom_id == 4:
                vals, fmt = self.type_vals, 32
            elif atom_id == 7:
                vals, fmt = self.ext_vals, 32
            elif atom_id == 8:
                vals, fmt = getattr(self, "gtk_ext_vals", []), 32
            elif atom_id == 9:
                vals, fmt = self.title, 8
            else:
                vals, fmt = [], 32

            if not vals:
                atype._obj.value = 0
                afmt._obj.value = 0
                nitems._obj.value = 0
                prop_ptr._obj.value = None
                return 0

            if fmt == 32:
                buf = (ctypes.c_ulong * len(vals))(*vals)
                nitems._obj.value = len(vals)
            else:
                buf = ctypes.create_string_buffer(vals)
                nitems._obj.value = len(vals)
            ptr = ctypes.cast(buf, ctypes.c_void_p).value
            self._keepalive[ptr] = buf
            self.allocs += 1
            afmt._obj.value = fmt
            prop_ptr._obj.value = ptr
            return 0

        def XFree(self, prop) -> int:
            self.freed += 1
            addr = getattr(prop, "value", prop)
            self._keepalive.pop(addr, None)
            return 0

        def XGetGeometry(self, _d, _w, _root, _gx, _gy, gw, gh, _bw, _depth) -> int:
            gw._obj.value = 800
            gh._obj.value = 600
            return 1

        def XTranslateCoordinates(self, _d, _w, _root, _sx, _sy, ax, ay, _child) -> int:
            ax._obj.value = 100
            ay._obj.value = 200
            return 1

        def XCloseDisplay(self, _d) -> int:
            return 0

    fake_x11 = FakeX11()
    monkeypatch.setattr(platform_linux, "_load_x11_lib", lambda with_xext=False: (fake_x11, None))
    t_now["v"] = 400.0
    x11_probe = ActiveWindowProbe(SessionInfo("linux", "x11", "xfce", "xfce"), self_win_id=5555)
    assert x11_probe.available is True
    w_x11 = x11_probe.query()
    # Frame extents (4, 4, 28, 4) expand (100, 200, 800, 600) -> (96, 172, 808, 632)
    assert w_x11 == WindowRect(x=96, y=172, width=808, height=632, window_id=9001, title="Kitty")
    assert fake_x11.freed == fake_x11.allocs and fake_x11.freed > 0

    # Self window is skipped
    t_now["v"] = 401.0
    fake_x11.active_win = 5555
    assert x11_probe.query() is None
    # Hidden window is skipped
    t_now["v"] = 402.0
    fake_x11.active_win = 9001
    fake_x11.state_vals = [2]
    assert x11_probe.query() is None
    # Dock window is skipped
    t_now["v"] = 403.0
    fake_x11.state_vals = []
    fake_x11.type_vals = [6]
    assert x11_probe.query() is None
    # _GTK_FRAME_EXTENTS trims CSD shadow inward when _NET_FRAME_EXTENTS is absent
    t_now["v"] = 404.0
    fake_x11.type_vals = []
    fake_x11.ext_vals = []
    fake_x11.gtk_ext_vals = [10, 10, 12, 10]
    assert x11_probe.query() == WindowRect(x=110, y=212, width=780, height=578, window_id=9001, title="Kitty")
    x11_probe.close()


def test_mpris_music_probe_parsing_and_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_linux.platform, "system", lambda: "Linux")

    # Missing tools -> backoff 15s and (False, "")
    monkeypatch.setattr(platform_linux.shutil, "which", lambda _name: None)
    probe_missing = MprisMusicProbe(poll_interval=2.5)
    assert probe_missing.available is False
    assert probe_missing.query() == (False, "")
    probe_missing.close()

    # gdbus parsing
    monkeypatch.setattr(platform_linux.shutil, "which", lambda name: "/usr/bin/gdbus" if name == "gdbus" else None)

    def fake_gdbus(args, timeout=0.25, on_proc=None):
        joined = " ".join(args)
        if "ListNames" in joined:
            return "(['org.freedesktop.DBus', 'org.mpris.MediaPlayer2.spotify'],)"
        if "PlaybackStatus" in joined:
            return "(<'Playing'>,)"
        if "Metadata" in joined:
            return "(<{'xesam:title': <'Tell Your World'>, 'xesam:artist': <['kzlivetune']>}>,)"
        return None

    monkeypatch.setattr(platform_linux, "_run_short_subprocess", fake_gdbus)
    probe = MprisMusicProbe(poll_interval=1.0)
    assert probe.available is True
    # Initial query wakes worker thread; wait briefly for background completion
    probe.query()
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        with probe._lock:
            done = not probe._in_flight and probe._last_trigger_ts > 0
        if done:
            break
        time.sleep(0.01)
    assert probe.poll() == (True, "kzlivetune - Tell Your World")
    probe.close()

    # dbus-send fallback parsing
    monkeypatch.setattr(platform_linux.shutil, "which", lambda name: "/usr/bin/dbus-send" if name == "dbus-send" else None)

    def fake_dbus_send(args, timeout=0.25, on_proc=None):
        joined = " ".join(args)
        if "ListNames" in joined:
            return 'array [\n  string "org.mpris.MediaPlayer2.vlc"\n]'
        if "PlaybackStatus" in joined:
            return '   variant       string "Playing"'
        if "Metadata" in joined:
            return (
                '   dict entry( string "xesam:title" variant string "Melt" )\n'
                '   dict entry( string "xesam:artist" variant array [ string "ryo" ] )'
            )
        return None

    monkeypatch.setattr(platform_linux, "_run_short_subprocess", fake_dbus_send)
    probe2 = MprisMusicProbe(poll_interval=1.0)
    assert probe2.available is True
    probe2.query()
    deadline2 = time.monotonic() + 1.5
    while time.monotonic() < deadline2:
        with probe2._lock:
            done2 = not probe2._in_flight and probe2._last_trigger_ts > 0
        if done2:
            break
        time.sleep(0.01)
    assert probe2.poll() == (True, "ryo - Melt")
    probe2.close()


def test_check_latest_release_async_version_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResp:
        def __init__(self, payload: dict) -> None:
            self._data = json.dumps(payload).encode("utf-8")

        def read(self, _n: int = -1) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def run_check(current: str, payload: Optional[dict], raise_err: bool = False):
        if raise_err:
            monkeypatch.setattr(
                platform_linux.urllib.request,
                "urlopen",
                lambda req, timeout=6.0: (_ for _ in ()).throw(urllib.error.URLError("offline")),
            )
        else:
            monkeypatch.setattr(
                platform_linux.urllib.request,
                "urlopen",
                lambda req, timeout=6.0: FakeResp(payload or {}),
            )
        ev = threading.Event()
        holder: Dict[str, Any] = {}

        def cb(res):
            holder["res"] = res
            ev.set()

        check_latest_release_async(current, cb, timeout=1.0)
        assert ev.wait(2.0)
        return holder["res"]

    assert run_check("1.1.0", {"tag_name": "v1.2.0", "html_url": "https://github.com/x/y"}) == (
        "v1.2.0",
        "https://github.com/x/y",
    )
    assert run_check("1.1.0", {"tag_name": "v1.1.0", "html_url": "https://github.com/x/y"}) == ("1.1.0", "")
    assert run_check("1.2.0", {"tag_name": "v1.2.0-rc1", "html_url": "https://github.com/x/y"}) == ("1.2.0", "")
    assert run_check("1.1.0", None, raise_err=True) is None


# ---------------------------------------------------------------------------
# main.py CLI flags & IPC dispatch
# ---------------------------------------------------------------------------


def test_main_cli_flags_ipc_forwarding_and_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    args = cat_main.parse_args(
        ["--call", "--jam", "--toss-ball", "--stretch", "--sound", "--pomodoro", "25"]
    )
    assert args.call is True
    assert args.jam is True
    assert args.toss_ball is True
    assert args.stretch is True
    assert args.sound is True
    assert args.pomodoro == 25
    assert cat_main._collect_ipc_commands(args) == ["call", "jam", "toss", "stretch"]

    args_45 = cat_main.parse_args(["--pomodoro", "45"])
    assert args_45.pomodoro == 45

    with pytest.raises(SystemExit):
        cat_main.parse_args(["--pomodoro", "15"])

    # When an existing instance is running, main() sends IPC commands and exits 0 immediately
    sent: List[str] = []
    monkeypatch.setattr(cat_main, "send_ipc_command", lambda cmd: sent.append(cmd) or True)
    monkeypatch.setattr(
        cat_main,
        "load_config",
        lambda: (_ for _ in ()).throw(AssertionError("should not launch GUI")),
    )
    assert cat_main.main(["--call", "--toss-ball"]) == 0
    assert sent == ["call", "toss"]

    # When no instance is running, main() applies --sound/--pomodoro and passes initial_commands
    monkeypatch.setattr(cat_main, "send_ipc_command", lambda cmd: False)
    monkeypatch.setattr(cat_main, "load_config", lambda: PetConfig(sound_enabled=False, pomodoro_minutes=0))
    monkeypatch.setattr(cat_main, "_can_use_wayland_gtk", lambda: True)

    captured: Dict[str, Any] = {}
    import types

    fake_wayland_mod = types.ModuleType("cat_pet.backend_wayland_gtk")

    def fake_run_wayland(library, config, initial_commands=None):
        captured["config"] = config
        captured["initial_commands"] = list(initial_commands or [])
        return 0

    fake_wayland_mod.run_wayland_app = fake_run_wayland  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "cat_pet.backend_wayland_gtk", fake_wayland_mod)

    rc = cat_main.main(["--backend", "wayland", "--sound", "--pomodoro", "25", "--stretch"])
    assert rc == 0
    assert captured["config"].sound_enabled is True
    assert captured["config"].pomodoro_minutes == 25
    assert captured["initial_commands"] == ["stretch"]

    # _run_with_initial_ipc also cleanly runs a backend without initial_commands param
    seen_qt: Dict[str, Any] = {}
    monkeypatch.setattr(cat_main, "_can_use_qt", lambda: True)
    fake_qt_mod = types.ModuleType("cat_pet.backend_qt")

    def fake_run_qt(library, config):
        seen_qt["ran"] = True
        return 0

    fake_qt_mod.run_qt_app = fake_run_qt  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "cat_pet.backend_qt", fake_qt_mod)
    assert cat_main.main(["--backend", "qt", "--jam"]) == 0
    assert seen_qt.get("ran") is True
