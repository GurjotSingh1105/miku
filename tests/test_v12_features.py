"""Comprehensive deterministic unit and mocked integration tests for Miku v1.2 features."""

from __future__ import annotations

import ast
import ctypes
import hashlib
import importlib
import io
import json
import math
import os
import queue
import random
import sys
import tarfile
import threading
import time
import types
import urllib.error
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from cat_pet import __version__
from cat_pet import main as cat_main
from cat_pet import platform_linux, sound
from cat_pet.brain import CatBrain, CatState, MonitorRect, RenderSnapshot, ScreenBounds
from cat_pet.config import PetConfig, load_config, save_config
from cat_pet.platform_linux import (
    InstallInfo,
    ReleaseUpdateInfo,
    SessionInfo,
    WindowRect,
    X11GlobalHotkey,
    apply_update_and_prepare_relaunch,
    clean_relaunch_env,
    cleanup_user_data,
    detect_install_mode,
    download_and_verify_update,
    fetch_release_update_info,
    format_cleanup_summary,
    get_hotkey_setup_info,
    is_autostart_enabled,
    is_gnome_extension_active,
    is_window_fullscreen,
    parse_hotkey_spec,
    parse_sha256sums,
    refresh_autostart_if_enabled,
    set_autostart,
    setup_wayland_hotkey,
)
from cat_pet.sound import EVENT_COOLDOWN_SEC, SAMPLE_RATE, SOUND_EVENTS, SoundEngine, _synthesize_samples
from cat_pet.sprites import SpriteLibrary


def _sim(brain: CatBrain, seconds: float, fps: int = 30) -> List[RenderSnapshot]:
    dt = 1.0 / fps
    return [brain.step(dt) for _ in range(int(round(seconds * fps)))]


def _dual_monitor_bounds(
    left_taskbar_y: int = 1038,
    right_taskbar_y: int = 1070,
) -> ScreenBounds:
    mon_left = MonitorRect(left=0, top=0, right=1920, bottom=1080, taskbar_y=left_taskbar_y)
    mon_right = MonitorRect(left=1920, top=0, right=3840, bottom=1080, taskbar_y=right_taskbar_y)
    return ScreenBounds(
        left=0,
        top=0,
        right=3840,
        bottom=1080,
        taskbar_y=left_taskbar_y,
        monitors=(mon_left, mon_right),
    )


# ---------------------------------------------------------------------------
# 1. PetConfig v1.2 fields, clamping, and v1.0.0 migration
# ---------------------------------------------------------------------------


def test_pet_config_v12_fields_clamping_and_v100_migration(tmp_path: Path) -> None:
    defaults = PetConfig()
    assert defaults.hide_hotkey == "Ctrl+Alt+M"
    assert defaults.portal_animation is True
    assert defaults.portal_monitor_hop is True
    assert defaults.spawn_near_cursor_on_unhide is True
    assert defaults.auto_hide_fullscreen is True
    assert defaults.auto_check_updates is True
    assert defaults.auto_install_updates is False
    assert defaults.last_update_check_ts == 0.0

    # hide_hotkey validation & truncation
    for raw_hk, expected_hk in (
        ("Ctrl+Alt+M", "Ctrl+Alt+M"),
        ("  Super+M  ", "Super+M"),
        ("", "Ctrl+Alt+M"),
        ("   ", "Ctrl+Alt+M"),
        (123, "Ctrl+Alt+M"),
        (None, "Ctrl+Alt+M"),
        ("Ctrl+Alt+Shift+" + ("X" * 40), ("Ctrl+Alt+Shift+" + ("X" * 40))[:40]),
    ):
        c = PetConfig(hide_hotkey=raw_hk)  # type: ignore[arg-type]
        c.clamp()
        assert c.hide_hotkey == expected_hk

    # last_update_check_ts validation
    for raw_ts, expected_ts in (
        (0.0, 0.0),
        (1733123456.25, 1733123456.25),
        (-10.0, 0.0),
        (float("nan"), 0.0),
        (float("inf"), 0.0),
        (float("-inf"), 0.0),
        (True, 0.0),
        ("not-a-float", 0.0),
    ):
        c = PetConfig(last_update_check_ts=raw_ts)  # type: ignore[arg-type]
        c.clamp()
        assert c.last_update_check_ts == expected_ts

    # Boolean coercion
    c_bool = PetConfig(
        portal_animation=0,  # type: ignore[arg-type]
        portal_monitor_hop=0,  # type: ignore[arg-type]
        spawn_near_cursor_on_unhide=0,  # type: ignore[arg-type]
        auto_hide_fullscreen=0,  # type: ignore[arg-type]
        auto_check_updates=0,  # type: ignore[arg-type]
        auto_install_updates=1,  # type: ignore[arg-type]
    )
    c_bool.clamp()
    assert c_bool.portal_animation is False
    assert c_bool.portal_monitor_hop is False
    assert c_bool.spawn_near_cursor_on_unhide is False
    assert c_bool.auto_hide_fullscreen is False
    assert c_bool.auto_check_updates is False
    assert c_bool.auto_install_updates is True

    # Seamless migration from a minimal v1.0.0 config.json
    cfg_path = tmp_path / "config.json"
    v100_payload = {
        "pet_name": "KuroMiku",
        "total_pets": 42,
        "scale": 1.35,
        "fps": 45,
        "roam_mode": "taskbar",
        "cursor_mode": "chase",
        "calm_mode": True,
        "unknown_v100_key": "ignored",
    }
    cfg_path.write_text(json.dumps(v100_payload), encoding="utf-8")

    migrated = load_config(cfg_path)
    assert migrated.pet_name == "KuroMiku"
    assert migrated.total_pets == 42
    assert migrated.scale == 1.35
    assert migrated.fps == 45
    assert migrated.roam_mode == "taskbar"
    assert migrated.cursor_mode == "chase"
    assert migrated.calm_mode is True
    assert not hasattr(migrated, "unknown_v100_key")
    # v1.1 + v1.2 defaults populated cleanly
    assert migrated.perch_on_windows is True
    assert migrated.hide_hotkey == "Ctrl+Alt+M"
    assert migrated.portal_animation is True
    assert migrated.portal_monitor_hop is True
    assert migrated.spawn_near_cursor_on_unhide is True
    assert migrated.auto_hide_fullscreen is True
    assert migrated.auto_check_updates is True
    assert migrated.auto_install_updates is False
    assert migrated.last_update_check_ts == 0.0

    # Round-trip save/load with v1.2 values
    migrated.hide_hotkey = "Super+Shift+M"
    migrated.portal_animation = False
    migrated.auto_install_updates = True
    migrated.last_update_check_ts = 1733100000.5
    save_config(migrated, cfg_path)
    reloaded = load_config(cfg_path)
    assert reloaded == migrated


# ---------------------------------------------------------------------------
# 2. SoundEngine portal_in and portal_out synthesis & playback
# ---------------------------------------------------------------------------


def test_sound_engine_portal_in_and_portal_out_synthesis_and_playback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "portal_in" in SOUND_EVENTS
    assert "portal_out" in SOUND_EVENTS

    in_samples = _synthesize_samples("portal_in", 0.5)
    out_samples = _synthesize_samples("portal_out", 0.5)
    assert len(in_samples) == int(SAMPLE_RATE * 0.32)
    assert len(out_samples) == int(SAMPLE_RATE * 0.30)
    for samples in (in_samples, out_samples):
        assert all(-32767 <= s <= 32767 for s in samples)
        assert max(abs(s) for s in samples) > 1000
        # Smooth raised-cosine fade-in & fade-out avoids clicks at clip edges
        assert abs(samples[0]) <= 5
        assert abs(samples[-1]) <= 5

    assert all(s == 0 for s in _synthesize_samples("portal_in", 0.0))
    assert all(s == 0 for s in _synthesize_samples("portal_out", 0.0))

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(sound.platform, "system", lambda: "Linux")
    monkeypatch.setattr(sound.shutil, "which", lambda name: "/usr/bin/pw-play" if name == "pw-play" else None)
    now = {"t": 50.0}
    monkeypatch.setattr(sound.time, "monotonic", lambda: now["t"])

    spawned: List[List[str]] = []

    class FakeProc:
        def __init__(self) -> None:
            self._rc: Optional[int] = None
            self.terminated = False

        def poll(self) -> Optional[int]:
            return self._rc

        def terminate(self) -> None:
            self.terminated = True
            self._rc = 0

        def kill(self) -> None:
            self._rc = -9

        def wait(self, timeout: Optional[float] = None) -> int:
            return 0

    procs: List[FakeProc] = []

    def fake_popen(cmd, **_kwargs):
        spawned.append(list(cmd))
        p = FakeProc()
        procs.append(p)
        return p

    monkeypatch.setattr(sound.subprocess, "Popen", fake_popen)

    engine = SoundEngine(enabled=True, volume=0.45)
    engine.play("portal_in")
    now["t"] += EVENT_COOLDOWN_SEC * 0.5
    engine.play("portal_in")  # dropped due to cooldown
    now["t"] += 1.0
    engine.play("portal_out")

    assert len(spawned) == 2
    assert Path(spawned[0][-1]).name == "portal_in_v45.wav"
    assert Path(spawned[1][-1]).name == "portal_out_v45.wav"

    with wave.open(spawned[0][-1], "rb") as wf_in:
        assert (wf_in.getnchannels(), wf_in.getsampwidth(), wf_in.getframerate()) == (1, 2, SAMPLE_RATE)
        assert wf_in.getnframes() == int(SAMPLE_RATE * 0.32)
    with wave.open(spawned[1][-1], "rb") as wf_out:
        assert (wf_out.getnchannels(), wf_out.getsampwidth(), wf_out.getframerate()) == (1, 2, SAMPLE_RATE)
        assert wf_out.getnframes() == int(SAMPLE_RATE * 0.30)

    engine.cleanup()
    assert all(p.terminated for p in procs)
    assert not (tmp_path / "miku-sfx").exists()


# ---------------------------------------------------------------------------
# 3. CatBrain v1.2 portal, reversal, fullscreen, monitor hop, idle, IPC
# ---------------------------------------------------------------------------


def test_brain_portal_enter_exit_progression_and_no_animation() -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore", portal_animation=True, spawn_near_cursor_on_unhide=False)
    brain = CatBrain(bounds, cfg, rng=random.Random(101))
    brain.x, brain.y = 800.0, 1038.0

    # Enter portal -> progress through 3 phases -> hidden
    brain.start_portal_hide("manual")
    assert brain.state == CatState.PORTAL_ENTER
    assert brain.is_hidden is False
    assert brain.mood_label == "Entering Portal..."

    snaps_enter = _sim(brain, 1.2)
    assert brain.is_hidden is True
    assert brain.mood_label == "Hidden in Portal"
    assert any(s.portal_active for s in snaps_enter)
    assert any("portal_in" in s.sound_events for s in snaps_enter)
    assert any(p.kind == "sparkle" for s in snaps_enter for p in s.particles)
    assert snaps_enter[-1].is_hidden is True
    assert snaps_enter[-1].portal_active is False
    assert snaps_enter[-1].cat_alpha == 0.0
    assert snaps_enter[-1].portal_alpha == 0.0
    for s in snaps_enter:
        assert lib.get(s.group, s.frame_index) is not None
        if s.portal_active:
            assert 0 <= s.portal_frame < lib.count("portal")

    # Exit portal -> progress -> SIT_IDLE visible
    brain.start_portal_show(target_cursor=False)
    assert brain.is_hidden is False
    assert brain.state == CatState.PORTAL_EXIT
    assert brain.mood_label == "Emerging from Portal!"

    snaps_exit = _sim(brain, 1.2)
    assert brain.is_hidden is False
    assert brain.state == CatState.SIT_IDLE
    assert any("portal_out" in s.sound_events for s in snaps_exit)
    assert any("meow" in s.sound_events for s in snaps_exit)
    assert any(s.speech_text == "tada~!" for s in snaps_exit)
    assert snaps_exit[-1].portal_active is False
    assert snaps_exit[-1].cat_alpha == 1.0
    assert abs(brain.y - 1038.0) < 0.5

    # Instant hide/show when portal_animation=False
    cfg.portal_animation = False
    brain.start_portal_hide("manual")
    assert brain.is_hidden is True
    snap_inst_hide = brain.step(1.0 / 30.0)
    assert snap_inst_hide.is_hidden is True
    assert snap_inst_hide.portal_active is False
    assert "portal_in" not in snap_inst_hide.sound_events

    brain.start_portal_show(target_cursor=False)
    assert brain.is_hidden is False
    assert brain.state == CatState.SIT_IDLE
    snap_inst_show = brain.step(1.0 / 30.0)
    assert snap_inst_show.is_hidden is False
    assert snap_inst_show.portal_active is False
    assert "portal_out" not in snap_inst_show.sound_events


def test_brain_mid_portal_reversal_has_no_discontinuity() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore", portal_animation=True)

    # Reverse PORTAL_ENTER -> PORTAL_EXIT across all 3 phases
    for phase_t in (0.12, 0.50, 0.92):
        brain = CatBrain(bounds, cfg, rng=random.Random(200))
        brain.x, brain.y = 900.0, 1038.0
        brain.start_portal_hide("manual")
        brain.state_timer = phase_t
        brain.anim_time = phase_t
        before = brain._build_snapshot()

        toggled_hidden = brain.toggle_portal_hide()
        assert toggled_hidden is False
        assert brain.state == CatState.PORTAL_EXIT
        after = brain._build_snapshot()

        assert abs(after.anchor_x - before.anchor_x) < 1e-4
        assert abs(after.anchor_y - before.anchor_y) < 1e-4
        assert abs(after.portal_scale - before.portal_scale) < 1e-4
        assert abs(after.portal_alpha - before.portal_alpha) < 1e-4
        assert abs(after.cat_alpha - before.cat_alpha) < 1e-4
        assert abs(after.squash_x - before.squash_x) < 0.05
        _sim(brain, 1.2)
        assert brain.is_hidden is False
        assert brain.state == CatState.SIT_IDLE

    # Reverse PORTAL_EXIT -> PORTAL_ENTER across all 3 phases
    for phase_t in (0.12, 0.50, 0.90):
        brain = CatBrain(bounds, cfg, rng=random.Random(201))
        brain.x, brain.y = 900.0, 1038.0
        brain._is_hidden = True
        brain.start_portal_show(target_cursor=False)
        brain.state_timer = phase_t
        brain.anim_time = phase_t
        before = brain._build_snapshot()

        toggled_hidden = brain.toggle_portal_hide()
        assert toggled_hidden is True
        assert brain.state == CatState.PORTAL_ENTER
        after = brain._build_snapshot()

        assert abs(after.anchor_x - before.anchor_x) < 1e-4
        assert abs(after.anchor_y - before.anchor_y) < 1e-4
        assert abs(after.portal_scale - before.portal_scale) < 1e-4
        assert abs(after.portal_alpha - before.portal_alpha) < 1e-4
        assert abs(after.cat_alpha - before.cat_alpha) < 1e-4
        assert abs(after.squash_x - before.squash_x) < 0.05
        _sim(brain, 1.2)
        assert brain.is_hidden is True


def test_brain_spawn_near_cursor_on_unhide_monitor_clamping() -> None:
    bounds = _dual_monitor_bounds(left_taskbar_y=1038, right_taskbar_y=1070)
    cfg = PetConfig(
        cursor_mode="ignore",
        portal_animation=False,
        spawn_near_cursor_on_unhide=True,
    )
    brain = CatBrain(bounds, cfg, rng=random.Random(300))
    brain.x, brain.y = 400.0, 1038.0

    # Cursor on right monitor -> unhides on right monitor at right taskbar_y
    brain.start_portal_hide("manual")
    brain.set_cursor_pos(2600.0, 500.0, 0.033)
    brain.start_portal_show(target_cursor=True)
    assert 1920 + CatBrain.MARGIN_X <= brain.x <= 3840 - CatBrain.MARGIN_X
    assert abs(brain.x - 2600.0) <= 90.0
    assert brain.y == 1070.0

    # Cursor hugging far-right monitor edge -> clamped strictly inside right monitor
    brain.start_portal_hide("manual")
    brain.set_cursor_pos(3838.0, 200.0, 0.033)
    brain.start_portal_show(target_cursor=True)
    assert brain.x <= 3840 - CatBrain.MARGIN_X
    assert brain.x >= 1920 + CatBrain.MARGIN_X
    assert brain.y == 1070.0

    # Cursor hugging left monitor boundary of right monitor -> clamped inside right monitor
    brain.start_portal_hide("manual")
    brain.set_cursor_pos(1922.0, 200.0, 0.033)
    brain.start_portal_show(target_cursor=True)
    assert 1920 + CatBrain.MARGIN_X <= brain.x <= 3840 - CatBrain.MARGIN_X
    assert brain.y == 1070.0

    # When spawn_near_cursor_on_unhide=False, preserves existing monitor/position
    cfg.spawn_near_cursor_on_unhide = False
    brain.x, brain.y = 500.0, 1038.0
    brain.start_portal_hide("manual")
    brain.set_cursor_pos(3000.0, 400.0, 0.033)
    brain.start_portal_show(target_cursor=True)
    assert brain.x == 500.0
    assert brain.y == 1038.0


def test_brain_fullscreen_auto_hide_restore_and_manual_priority() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore", portal_animation=False, auto_hide_fullscreen=True)
    brain = CatBrain(bounds, cfg, rng=random.Random(400))

    # 1. Fullscreen active -> auto-hide; fullscreen exits -> auto-restore
    brain.set_fullscreen_active(True)
    assert brain.is_hidden is True
    assert brain.hidden_by_fullscreen is True
    assert brain.mood_label == "Hidden (Fullscreen)"
    brain.set_fullscreen_active(False)
    assert brain.is_hidden is False
    assert brain.hidden_by_fullscreen is False

    # 2. Manual hide takes priority: fullscreen enter+exit must NOT unhide manually hidden Miku
    brain.start_portal_hide("manual")
    assert brain.is_hidden is True
    assert brain.hidden_by_fullscreen is False
    brain.set_fullscreen_active(True)
    assert brain.is_hidden is True
    assert brain.hidden_by_fullscreen is False
    brain.set_fullscreen_active(False)
    assert brain.is_hidden is True  # still hidden!

    # 3. User manually unhides while fullscreen is active -> stays visible even when fullscreen exits
    brain.start_portal_show(target_cursor=False)
    assert brain.is_hidden is False
    brain.set_fullscreen_active(True)
    assert brain.is_hidden is True
    assert brain.hidden_by_fullscreen is True
    assert brain.toggle_portal_hide() is False
    assert brain.is_hidden is False
    assert brain.hidden_by_fullscreen is False
    brain.set_fullscreen_active(False)
    assert brain.is_hidden is False

    # 4. auto_hide_fullscreen=False does nothing on fullscreen change
    cfg.auto_hide_fullscreen = False
    brain.set_fullscreen_active(True)
    assert brain.is_hidden is False

    # 5. Fullscreen active during a monitor portal-hop overrides the hop and auto-restores after
    cfg.auto_hide_fullscreen = True
    cfg.portal_animation = True
    cfg.portal_monitor_hop = True
    hop_brain = CatBrain(_dual_monitor_bounds(), cfg, rng=random.Random(401))
    hop_brain.x, hop_brain.y = 500.0, 1038.0
    assert hop_brain._maybe_start_portal_hop(2800.0) is True
    assert hop_brain.state == CatState.PORTAL_ENTER
    hop_brain.set_fullscreen_active(True)
    assert hop_brain.hidden_by_fullscreen is True
    _sim(hop_brain, 1.3)
    assert hop_brain.is_hidden is True
    assert hop_brain.x < 1920.0  # did NOT teleport to second monitor because fullscreen overrode hop
    hop_brain.set_fullscreen_active(False)
    assert hop_brain.is_hidden is False
    _sim(hop_brain, 1.3)
    assert hop_brain.state == CatState.SIT_IDLE


def test_brain_multimonitor_portal_hop_lightweight_idle_and_ipc() -> None:
    bounds = _dual_monitor_bounds(left_taskbar_y=1038, right_taskbar_y=1070)
    cfg = PetConfig(
        cursor_mode="ignore",
        portal_animation=True,
        portal_monitor_hop=True,
        pomodoro_minutes=25,
    )
    brain = CatBrain(bounds, cfg, rng=random.Random(500))
    brain.x, brain.y = 500.0, 1038.0

    # Same monitor -> no hop
    assert brain._maybe_start_portal_hop(900.0) is False

    # Hop disabled -> no hop
    cfg.portal_monitor_hop = False
    assert brain._maybe_start_portal_hop(2800.0) is False

    # Cross-monitor hop executes PORTAL_ENTER -> teleport -> PORTAL_EXIT -> SIT_IDLE without hiding
    cfg.portal_monitor_hop = True
    assert brain._maybe_start_portal_hop(2800.0) is True
    assert brain.state == CatState.PORTAL_ENTER
    snaps = _sim(brain, 2.3)
    assert all(not s.is_hidden for s in snaps)
    assert any(s.state_name == "PORTAL_EXIT" for s in snaps)
    assert brain.x == 2800.0
    assert brain.y == 1070.0
    assert brain.state == CatState.SIT_IDLE

    # Lightweight is_hidden ticking skips pomodoro/ball/wander and recovers energy gently
    cfg.portal_animation = False
    brain.energy = 0.50
    brain._pomodoro_elapsed = 120.0
    brain.toss_ball(start_x=2700.0, start_y=900.0)
    assert brain.ball.active is True
    brain.handle_ipc_command("hide")
    assert brain.is_hidden is True

    for _ in range(10):
        s_hid = brain.step(0.05)
        assert s_hid.is_hidden is True
        assert s_hid.portal_active is False
        assert s_hid.cat_alpha == 0.0
        assert s_hid.shadow_alpha == 0.0
        assert s_hid.ball_pos is None
    assert brain.ball.active is False
    assert brain.vx == 0.0 and brain.vy == 0.0
    assert brain._pomodoro_elapsed == 120.0  # paused while hidden
    assert brain.energy > 0.50

    # Ignored interaction & IPC while hidden
    prev_pets = cfg.total_pets
    brain.on_click()
    brain.on_double_click()
    brain.start_drag(brain.x, brain.y)
    brain.handle_ipc_command("call")
    assert cfg.total_pets == prev_pets
    assert brain.is_hidden is True

    # IPC "show" and "toggle_hide"
    brain.set_cursor_pos(600.0, 500.0, 0.033)
    brain.handle_ipc_command("show")
    assert brain.is_hidden is False
    assert brain.x < 1920.0  # returned to cursor monitor

    brain.handle_ipc_command("toggle_hide")
    assert brain.is_hidden is True
    brain.handle_ipc_command("toggle_hide")
    assert brain.is_hidden is False


# ---------------------------------------------------------------------------
# 4. platform_linux.py v1.2 features
# ---------------------------------------------------------------------------


def test_platform_autostart_legacy_cleanup_and_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    autostart_dir = tmp_path / "autostart"
    autostart_dir.mkdir(parents=True)
    miku_desktop = autostart_dir / "miku.desktop"
    legacy_desktop = autostart_dir / "linux-cat-pet.desktop"

    monkeypatch.setenv("APPIMAGE", "/opt/Miku-v1.1.0.AppImage")
    legacy_desktop.write_text("[Desktop Entry]\nExec=old\n", encoding="utf-8")

    # Enabling autostart creates miku.desktop and removes legacy linux-cat-pet.desktop
    assert set_autostart(True, assets_dir=PROJECT_ROOT / "assets", path=miku_desktop) is True
    assert miku_desktop.is_file()
    assert not legacy_desktop.exists()
    assert "/opt/Miku-v1.1.0.AppImage" in miku_desktop.read_text(encoding="utf-8")

    # refresh_autostart_if_enabled updates Exec when $APPIMAGE changes & cleans legacy file
    legacy_desktop.write_text("[Desktop Entry]\nExec=stale\n", encoding="utf-8")
    monkeypatch.setenv("APPIMAGE", "/opt/Miku-v1.2.0.AppImage")
    assert refresh_autostart_if_enabled(assets_dir=PROJECT_ROOT / "assets", path=miku_desktop) is True
    assert not legacy_desktop.exists()
    assert "/opt/Miku-v1.2.0.AppImage" in miku_desktop.read_text(encoding="utf-8")

    # Disabling removes both miku.desktop and any leftover linux-cat-pet.desktop
    legacy_desktop.write_text("[Desktop Entry]\nExec=stale\n", encoding="utf-8")
    assert set_autostart(False, path=miku_desktop) is True
    assert not miku_desktop.exists()
    assert not legacy_desktop.exists()
    assert is_autostart_enabled(miku_desktop) is False
    assert refresh_autostart_if_enabled(assets_dir=PROJECT_ROOT / "assets", path=miku_desktop) is False


def test_platform_is_window_fullscreen_single_multimonitor_and_shell() -> None:
    bounds = _dual_monitor_bounds()
    assert is_window_fullscreen(None, bounds) is False
    assert is_window_fullscreen(WindowRect(0, 0, 0, 0, title="Zero"), bounds) is False

    # Fullscreen on primary monitor (and within 2px tolerance)
    assert is_window_fullscreen(WindowRect(0, 0, 1920, 1080, title="VLC"), bounds) is True
    assert is_window_fullscreen(WindowRect(1, 1, 1918, 1078, title="Game"), bounds) is True
    # Fullscreen on secondary monitor
    assert is_window_fullscreen(WindowRect(1920, 0, 1920, 1080, title="mpv"), bounds) is True
    # Normal windowed app
    assert is_window_fullscreen(WindowRect(100, 100, 1280, 720, title="Terminal"), bounds) is False
    # Desktop shell surfaces must never trigger fullscreen auto-hide
    for shell_title in ("Desktop", "plasmashell", "xfdesktop", "gnome-shell", "Desktop — Plasma"):
        assert is_window_fullscreen(WindowRect(0, 0, 1920, 1080, title=shell_title), bounds) is False


def test_platform_parse_hotkey_and_mocked_x11_global_hotkey(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert parse_hotkey_spec("Ctrl+Alt+M") == (("Ctrl", "Alt"), "M")
    assert parse_hotkey_spec("<Control><Alt>m") == (("Ctrl", "Alt"), "M")
    assert parse_hotkey_spec("super + shift + space") == (("Shift", "Super"), "Space")
    assert parse_hotkey_spec("Alt+F12") == (("Alt",), "F12")

    for bad in ("", "   ", "Ctrl+", "Ctrl+Alt", "Ctrl+A+B", "<Control>", 123):
        with pytest.raises(ValueError):
            parse_hotkey_spec(bad)  # type: ignore[arg-type]

    # Build a ctypes-compatible Fake X11 implementation
    class FakeX11:
        def __init__(self) -> None:
            self.grabs: List[Tuple[int, int]] = []
            self.ungrabs: List[Tuple[int, int]] = []
            self.closed_displays = 0
            self.err_handler_cb: Optional[Callable[[Any, Any], int]] = None
            self.fail_on_sync_err: int = 0
            self.events: List[Tuple[int, int, int]] = []

        def XOpenDisplay(self, _d):
            return 0x1001

        def XDefaultRootWindow(self, _d) -> int:
            return 0x2002

        def XStringToKeysym(self, name: bytes) -> int:
            table = {b"m": 0x006D, b"k": 0x006B}
            return table.get(name.lower(), 0)

        def XKeysymToKeycode(self, _d, keysym: int) -> int:
            return {0x006D: 58, 0x006B: 45}.get(keysym, 0)

        def XSetErrorHandler(self, ptr):
            prev = self.err_handler_cb
            if ptr:
                self.err_handler_cb = ctypes.cast(ptr, platform_linux._X11_ERR_CALLBACK_TYPE)
            else:
                self.err_handler_cb = None
            return ctypes.cast(prev, ctypes.c_void_p).value if prev else None

        def XGrabKey(self, _d, keycode: int, mask: int, _root: int, _oe: int, _pm: int, _km: int) -> int:
            self.grabs.append((int(keycode), int(mask)))
            return 1

        def XUngrabKey(self, _d, keycode: int, mask: int, _root: int) -> int:
            self.ungrabs.append((int(keycode), int(mask)))
            return 1

        def XSync(self, _d, _discard: int) -> int:
            if self.fail_on_sync_err and self.err_handler_cb is not None:
                ev = platform_linux._XErrorEvent()
                ev.error_code = self.fail_on_sync_err
                self.err_handler_cb(0x1001, ctypes.byref(ev))
            return 1

        def XPending(self, _d) -> int:
            return len(self.events)

        def XNextEvent(self, _d, ev_ptr) -> int:
            etype, kc, state = self.events.pop(0)
            ev = ctypes.cast(ev_ptr, ctypes.POINTER(platform_linux._XEvent)).contents
            ev.type = etype
            ev.xkey.keycode = kc
            ev.xkey.state = state
            return 0

        def XCloseDisplay(self, _d) -> int:
            self.closed_displays += 1
            return 0

    fake_x11 = FakeX11()
    monkeypatch.setattr(platform_linux, "_load_x11_lib", lambda with_xext=False: (fake_x11, None))

    hk = X11GlobalHotkey("Ctrl+Alt+M")
    assert hk.available is True
    assert hk.bound is True
    assert hk.spec == "Ctrl+Alt+M"

    base_mask = platform_linux._X11_CONTROL_MASK | platform_linux._X11_MOD1_MASK
    expected_masks = [base_mask | m for m in (0x00, 0x02, 0x10, 0x12)]
    assert fake_x11.grabs == [(58, m) for m in expected_masks]

    # Poll matching KeyPress with NumLock+CapsLock active (0x12)
    fake_x11.events.append((platform_linux._X11_KEY_PRESS, 58, base_mask | 0x12))
    assert hk.poll_triggered() is True
    # Wrong modifier mask does not trigger
    fake_x11.events.append((platform_linux._X11_KEY_PRESS, 58, platform_linux._X11_SHIFT_MASK))
    assert hk.poll_triggered() is False

    # BadAccess error handler prevents crash, rolls back grab, and reports conflict cleanly
    fake_x11.grabs.clear()
    fake_x11.ungrabs.clear()
    fake_x11.fail_on_sync_err = platform_linux._X11_BAD_ACCESS
    ok_bad, err_bad = hk.rebind("Ctrl+Shift+K")
    assert ok_bad is False
    assert hk.bound is False
    assert "BadAccess" in err_bad
    # Previous bind (58) + failed rollback (45) both ungrabbed across all 4 lock variants
    assert len(fake_x11.ungrabs) == 8

    # Valid rebind succeeds, close() ungrabs all 4 lock variants and closes display once
    fake_x11.fail_on_sync_err = 0
    fake_x11.grabs.clear()
    fake_x11.ungrabs.clear()
    ok_good, _ = hk.rebind("Ctrl+Shift+K")
    assert ok_good is True
    assert hk.bound is True
    assert hk.spec == "Ctrl+Shift+K"
    new_base = platform_linux._X11_CONTROL_MASK | platform_linux._X11_SHIFT_MASK
    assert fake_x11.grabs == [(45, new_base | m) for m in (0x00, 0x02, 0x10, 0x12)]

    hk.close()
    hk.close()  # idempotent
    assert hk.available is False
    assert hk.bound is False
    assert fake_x11.ungrabs == [(45, new_base | m) for m in (0x00, 0x02, 0x10, 0x12)]
    assert fake_x11.closed_displays == 1


def test_platform_hotkey_setup_info_and_wayland_gnome_gsettings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_linux, "_has_global_shortcuts_portal", lambda timeout=0.25: False)
    monkeypatch.setenv("APPIMAGE", "/opt/Miku.AppImage")

    # GNOME Wayland info + gsettings registration
    monkeypatch.setattr(
        platform_linux,
        "detect_linux_session",
        lambda: SessionInfo("linux", "wayland", "gnome", "gnome"),
    )
    info = get_hotkey_setup_info("Ctrl+Alt+M")
    assert info["valid"] is True
    assert info["hotkey"] == "Ctrl+Alt+M"
    assert "--toggle-hide" in info["command"]
    assert info["supports_one_click"] is True
    assert info["native_x11_supported"] is False
    assert "gsettings" in info["snippet"]
    assert "<Control><Alt>m" in info["snippet"]

    invalid_info = get_hotkey_setup_info("Invalid++")
    assert invalid_info["valid"] is False
    assert invalid_info["error"]

    gsettings_calls: List[List[str]] = []

    def fake_run(args, timeout=1.5, on_proc=None):
        gsettings_calls.append(list(args))
        if args[1] == "get":
            return "['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/']"
        return ""

    monkeypatch.setattr(platform_linux.shutil, "which", lambda name: "/usr/bin/gsettings" if name == "gsettings" else None)
    monkeypatch.setattr(platform_linux, "_run_short_subprocess", fake_run)
    ok, msg = setup_wayland_hotkey("Ctrl+Alt+M")
    assert ok is True
    assert "<Control><Alt>m" in msg
    assert len(gsettings_calls) == 5
    set_list_call = gsettings_calls[-1]
    assert set_list_call[1:4] == ["set", "org.gnome.settings-daemon.plugins.media-keys", "custom-keybindings"]
    assert "miku-toggle" in set_list_call[4] and "custom0" in set_list_call[4]

    # Hyprland / Sway return helpful paste snippets without running gsettings
    monkeypatch.setattr(
        platform_linux,
        "detect_linux_session",
        lambda: SessionInfo("linux", "wayland", "hyprland", "hyprland"),
    )
    ok_hypr, msg_hypr = setup_wayland_hotkey("Super+M")
    assert ok_hypr is False
    assert "bind = SUPER, M, exec," in msg_hypr

    monkeypatch.setattr(
        platform_linux,
        "detect_linux_session",
        lambda: SessionInfo("linux", "wayland", "sway", "sway"),
    )
    info_sway = get_hotkey_setup_info("Ctrl+Alt+M")
    assert "bindsym Ctrl+Mod1+m exec" in info_sway["snippet"]


def test_platform_install_mode_sha256_fetch_download_and_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. detect_install_mode
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    monkeypatch.delenv("SNAP", raising=False)
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    app_file = app_dir / "Miku.AppImage"
    app_file.write_bytes(b"old-appimage")
    monkeypatch.setenv("APPIMAGE", str(app_file))
    monkeypatch.setattr(platform_linux.platform, "machine", lambda: "amd64")
    info_app = detect_install_mode()
    assert info_app.mode == "appimage"
    assert info_app.arch == "x86_64"
    assert info_app.writable is True

    monkeypatch.setenv("FLATPAK_ID", "org.miku.Pet")
    assert detect_install_mode().mode == "readonly"
    monkeypatch.delenv("FLATPAK_ID", raising=False)

    monkeypatch.delenv("APPIMAGE", raising=False)
    tar_dir = tmp_path / "miku-install"
    tar_dir.mkdir()
    fake_exe = tar_dir / "miku"
    fake_exe.write_bytes(b"old-bin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    info_tar = detect_install_mode()
    assert info_tar.mode == "tarball"
    assert info_tar.writable is True

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert detect_install_mode().mode == "source"

    # 2. parse_sha256sums (GNU + binary * + BSD)
    h1 = "a" * 64
    h2 = "B" * 64
    h3 = "c" * 64
    sums_text = (
        f"# comment\n"
        f"{h1}  release-assets/Miku-x86_64.AppImage\n"
        f"{h2} *miku-linux-x86_64.tar.gz\n"
        f"SHA256 (Miku-aarch64.AppImage) = {h3}\n"
    )
    parsed = parse_sha256sums(sums_text)
    assert parsed == {
        "Miku-x86_64.AppImage": h1,
        "miku-linux-x86_64.tar.gz": h2.lower(),
        "Miku-aarch64.AppImage": h3,
    }

    # 3. fetch_release_update_info
    release_json = {
        "tag_name": "v1.3.0",
        "html_url": "https://github.com/GurjotSingh1105/miku/releases/tag/v1.3.0",
        "assets": [
            {"name": "Miku-x86_64.AppImage", "browser_download_url": "https://example.invalid/Miku-x86_64.AppImage"},
            {"name": "miku-linux-x86_64.tar.gz", "browser_download_url": "https://example.invalid/miku-linux-x86_64.tar.gz"},
            {"name": "SHA256SUMS.txt", "browser_download_url": "https://example.invalid/SHA256SUMS.txt"},
        ],
    }

    class FakeResp:
        def __init__(self, data: bytes) -> None:
            self._bio = io.BytesIO(data)
            self.headers = {"Content-Length": str(len(data))}

        def read(self, n: int = -1) -> bytes:
            return self._bio.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(
        platform_linux.urllib.request,
        "urlopen",
        lambda req, timeout=8.0: FakeResp(json.dumps(release_json).encode("utf-8")),
    )
    upd_app = fetch_release_update_info("1.2.0", arch="x86_64", mode="appimage")
    assert upd_app is not None
    assert upd_app.has_update is True
    assert upd_app.asset_name == "Miku-x86_64.AppImage"
    assert upd_app.checksums_url == "https://example.invalid/SHA256SUMS.txt"

    upd_same = fetch_release_update_info("1.3.0", arch="x86_64", mode="tarball")
    assert upd_same is not None
    assert upd_same.has_update is False
    assert upd_same.asset_name == "miku-linux-x86_64.tar.gz"

    # 4. download_and_verify_update: valid pass + tampered abort + missing entry abort (cleaning .part)
    payload_bytes = b"new-appimage-binary-payload-v1.3.0" * 10
    good_sha = hashlib.sha256(payload_bytes).hexdigest()

    def fake_dl_open(req, timeout=30.0):
        url = req.full_url
        if url.endswith("SHA256SUMS.txt"):
            return FakeResp(f"{good_sha}  Miku-x86_64.AppImage\n".encode("utf-8"))
        return FakeResp(payload_bytes)

    monkeypatch.setattr(platform_linux.urllib.request, "urlopen", fake_dl_open)
    dl_dir = tmp_path / "dl"
    progress_calls: List[Tuple[int, int]] = []
    ok_dl, dl_path, _ = download_and_verify_update(
        upd_app, dl_dir, progress_cb=lambda d, t: progress_calls.append((d, t))
    )
    assert ok_dl is True
    assert dl_path is not None and dl_path.read_bytes() == payload_bytes
    assert progress_calls and progress_calls[-1] == (len(payload_bytes), len(payload_bytes))
    assert not list(dl_dir.glob("*.part"))

    # Tampered payload -> fails verification & removes .part file
    tampered_dir = tmp_path / "dl_tampered"
    monkeypatch.setattr(
        platform_linux.urllib.request,
        "urlopen",
        lambda req, timeout=30.0: FakeResp(
            f"{good_sha}  Miku-x86_64.AppImage\n".encode("utf-8")
            if req.full_url.endswith("SHA256SUMS.txt")
            else b"evil-tampered-bytes"
        ),
    )
    ok_bad, bad_path, bad_msg = download_and_verify_update(upd_app, tampered_dir)
    assert ok_bad is False
    assert bad_path is None
    assert "SHA-256 verification failed" in bad_msg
    assert not list(tampered_dir.glob("*"))

    # Missing checksum entry -> aborts cleanly
    monkeypatch.setattr(
        platform_linux.urllib.request,
        "urlopen",
        lambda req, timeout=30.0: FakeResp(b"0" * 64 + b"  other-file.tar.gz\n"),
    )
    ok_missing, missing_path, missing_msg = download_and_verify_update(upd_app, tampered_dir)
    assert ok_missing is False
    assert missing_path is None
    assert "Missing SHA-256 entry" in missing_msg

    # 5. apply_update_and_prepare_relaunch: AppImage atomic replace
    ok_apply_app, argv_app, _ = apply_update_and_prepare_relaunch(dl_path, info_app, argv=["--show"])
    assert ok_apply_app is True
    assert argv_app == [str(app_file), "--show"]
    assert app_file.read_bytes() == payload_bytes

    # 6. apply_update_and_prepare_relaunch: Tarball valid swap
    good_tar = tmp_path / "good.tar.gz"
    with tarfile.open(good_tar, "w:gz") as tf:
        data = b"#!/bin/sh\necho new\n"
        ti = tarfile.TarInfo("miku-linux-x86_64/miku")
        ti.size = len(data)
        ti.mode = 0o755
        tf.addfile(ti, io.BytesIO(data))
    ok_apply_tar, argv_tar, _ = apply_update_and_prepare_relaunch(good_tar, info_tar)
    assert ok_apply_tar is True
    assert argv_tar == [str(fake_exe)]
    assert fake_exe.read_bytes() == data

    # 7. Tarball safe extraction rejects .. path traversal, absolute paths, and escaping symlinks
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        evil_data = b"pwned"
        ti = tarfile.TarInfo("miku-linux-x86_64/../../escape.txt")
        ti.size = len(evil_data)
        tf.addfile(ti, io.BytesIO(evil_data))
    ok_evil, argv_evil, msg_evil = apply_update_and_prepare_relaunch(evil_tar, info_tar)
    assert ok_evil is False
    assert argv_evil == []
    assert "path traversal" in msg_evil.lower()
    assert fake_exe.read_bytes() == data
    assert not (tmp_path / "escape.txt").exists()

    abs_tar = tmp_path / "abs.tar.gz"
    with tarfile.open(abs_tar, "w:gz") as tf:
        ti = tarfile.TarInfo("/etc/evil")
        ti.size = 4
        tf.addfile(ti, io.BytesIO(b"nope"))
    ok_abs, _, msg_abs = apply_update_and_prepare_relaunch(abs_tar, info_tar)
    assert ok_abs is False
    assert "absolute path" in msg_abs.lower()

    sym_tar = tmp_path / "sym.tar.gz"
    with tarfile.open(sym_tar, "w:gz") as tf:
        ti = tarfile.TarInfo("miku-linux-x86_64/escape_link")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "../../../etc/passwd"
        tf.addfile(ti)
    ok_sym, _, msg_sym = apply_update_and_prepare_relaunch(sym_tar, info_tar)
    assert ok_sym is False
    assert "symlink" in msg_sym.lower()

    # Cancel event removes partial download
    cancel_ev = threading.Event()
    cancel_ev.set()
    ok_can, path_can, msg_can = download_and_verify_update(upd_app, tampered_dir, cancel_flag=cancel_ev)
    assert ok_can is False and path_can is None and "cancelled" in msg_can.lower()
    assert not list(tampered_dir.glob("*.part"))

    # 8. Readonly fallback
    ro_info = InstallInfo("readonly", "x86_64", app_file, writable=False, reason="Read-only Flatpak")
    ok_ro, argv_ro, msg_ro = apply_update_and_prepare_relaunch(dl_path, ro_info)
    assert ok_ro is False
    assert argv_ro == []
    assert "Read-only Flatpak" in msg_ro


def test_platform_is_gnome_extension_active(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_linux.platform, "system", lambda: "Windows")
    assert is_gnome_extension_active() is False

    monkeypatch.setattr(platform_linux.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        platform_linux,
        "detect_linux_session",
        lambda: SessionInfo("linux", "wayland", "kde", "kde"),
    )
    assert is_gnome_extension_active() is False

    monkeypatch.setattr(
        platform_linux,
        "detect_linux_session",
        lambda: SessionInfo("linux", "wayland", "gnome", "gnome"),
    )
    monkeypatch.setattr(platform_linux, "_query_gnome_companion", lambda _m, timeout=0.25: (True, (10, 20)))
    assert is_gnome_extension_active() is True
    monkeypatch.setattr(platform_linux, "_query_gnome_companion", lambda _m, timeout=0.25: (False, None))
    assert is_gnome_extension_active() is False


# ---------------------------------------------------------------------------
# 5. main.py v1.2 CLI flags (--toggle-hide, --hide, --show, --settings)
# ---------------------------------------------------------------------------


def test_main_v12_cli_flags_and_ipc_forwarding(monkeypatch: pytest.MonkeyPatch) -> None:
    args = cat_main.parse_args(["--toggle-hide", "--hide", "--show", "--settings"])
    assert args.toggle_hide is True
    assert args.hide is True
    assert args.show is True
    assert args.settings is True
    assert cat_main._collect_ipc_commands(args) == ["toggle_hide", "hide", "show", "settings"]

    # Existing instance receives forwarded commands without launching GUI
    forwarded: List[str] = []
    monkeypatch.setattr(cat_main, "send_ipc_command", lambda cmd: forwarded.append(cmd) or True)
    monkeypatch.setattr(
        cat_main,
        "load_config",
        lambda: (_ for _ in ()).throw(AssertionError("should not load config when IPC succeeds")),
    )
    assert cat_main.main(["--toggle-hide"]) == 0
    assert forwarded == ["toggle_hide"]

    forwarded.clear()
    assert cat_main.main(["--settings"]) == 0
    assert forwarded == ["settings"]

    # Fresh startup forwards initial_commands to backend
    monkeypatch.setattr(cat_main, "send_ipc_command", lambda cmd: False)
    monkeypatch.setattr(cat_main, "load_config", lambda: PetConfig())
    monkeypatch.setattr(cat_main, "_can_use_qt", lambda: True)

    seen: Dict[str, Any] = {}
    fake_qt_mod = types.ModuleType("cat_pet.backend_qt")

    def fake_run_qt(library, config, initial_commands=()):
        seen["commands"] = list(initial_commands)
        return 0

    fake_qt_mod.run_qt_app = fake_run_qt  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "cat_pet.backend_qt", fake_qt_mod)
    assert cat_main.main(["--backend", "qt", "--hide", "--settings"]) == 0
    assert seen["commands"] == ["hide", "settings"]


# ---------------------------------------------------------------------------
# 6. Mocked Qt6 & GTK3 helpers for ui_settings / backend integration tests
# ---------------------------------------------------------------------------


class _TempModuleScope:
    """Context manager isolating and restoring sys.modules keys cleanly after each mocked GUI test."""

    def __init__(self, removals: Tuple[str, ...], replacements: Dict[str, Any]) -> None:
        self._roots = tuple(sorted(set(removals) | set(replacements.keys())))
        self._replacements = replacements
        self._saved: Dict[str, Any] = {}
        self._removed_extra: List[str] = []
        self._pkg_attrs: Dict[str, Tuple[bool, Any]] = {}

    def __enter__(self) -> None:
        import cat_pet

        extra_keys: List[str] = []
        for mod_name in list(sys.modules.keys()):
            if mod_name in self._roots or any(mod_name.startswith(f"{r}.") for r in self._roots):
                extra_keys.append(mod_name)

        all_keys = list(dict.fromkeys([*self._roots, *extra_keys]))
        for k in all_keys:
            if k in sys.modules:
                self._saved[k] = sys.modules[k]
                if k not in self._roots:
                    self._removed_extra.append(k)
            sys.modules.pop(k, None)
            if k.startswith("cat_pet.") and "." not in k[len("cat_pet.") :]:
                attr = k.split(".", 1)[1]
                self._pkg_attrs[attr] = (hasattr(cat_pet, attr), getattr(cat_pet, attr, None))
                if hasattr(cat_pet, attr):
                    delattr(cat_pet, attr)
        for k, mod in self._replacements.items():
            sys.modules[k] = mod  # type: ignore[assignment]

    def __exit__(self, *args: Any) -> None:
        import cat_pet

        for k in list(set(self._roots) | set(self._saved.keys()) | set(self._removed_extra)):
            sys.modules.pop(k, None)
        for k, orig in self._saved.items():
            sys.modules[k] = orig
        for attr, (existed, orig_val) in self._pkg_attrs.items():
            if existed:
                setattr(cat_pet, attr, orig_val)
            elif hasattr(cat_pet, attr):
                delattr(cat_pet, attr)


def _make_fake_qt6(binding_name: str = "PySide6") -> Tuple[Dict[str, types.ModuleType], Dict[str, Any]]:
    state: Dict[str, Any] = {
        "clipboard_text": "",
        "quit_called": False,
        "singleshot_calls": [],
        "painters": [],
        "queued": queue.Queue(),
        "tray_available": True,
        "cursor_pos": (420, 510),
    }

    class _BoundSignal:
        def __init__(self) -> None:
            self._slots: List[Tuple[Callable[..., Any], bool]] = []

        def connect(self, fn: Callable[..., Any], conn_type: Any = None) -> None:
            self._slots.append((fn, conn_type == "QueuedConnection"))

        def emit(self, *args: Any) -> None:
            for fn, is_queued in list(self._slots):
                if is_queued:
                    state["queued"].put((fn, args))
                else:
                    fn(*args)

    class _SignalDescriptor:
        def __init__(self, *_types: Any) -> None:
            self._attr = f"_sig_{id(self)}"

        def __get__(self, instance: Any, owner: Any = None) -> _BoundSignal:
            if instance is None:
                return _BoundSignal()
            sig = instance.__dict__.get(self._attr)
            if sig is None:
                sig = _BoundSignal()
                instance.__dict__[self._attr] = sig
            return sig

    def _slot(*_args: Any):
        def _dec(fn):
            return fn
        return _dec

    qt_core = types.ModuleType(f"{binding_name}.QtCore")
    if binding_name == "PySide6":
        qt_core.Signal = _SignalDescriptor  # type: ignore[attr-defined]
        qt_core.Slot = _slot  # type: ignore[attr-defined]
    else:
        qt_core.pyqtSignal = _SignalDescriptor  # type: ignore[attr-defined]
        qt_core.pyqtSlot = _slot  # type: ignore[attr-defined]

    class _EnumNS:
        def __init__(self, **vals: Any) -> None:
            for k, v in vals.items():
                setattr(self, k, v)

    class _Qt:
        WindowType = _EnumNS(
            Dialog=1,
            WindowTitleHint=2,
            WindowCloseButtonHint=4,
            FramelessWindowHint=8,
            WindowStaysOnTopHint=16,
            Tool=32,
            WindowDoesNotAcceptFocus=64,
            WindowTransparentForInput=128,
        )
        Orientation = _EnumNS(Horizontal=1, Vertical=2)
        AlignmentFlag = _EnumNS(AlignRight=1, AlignVCenter=2, AlignCenter=4)
        PenStyle = _EnumNS(NoPen=0)
        BrushStyle = _EnumNS(NoBrush=0)
        ConnectionType = _EnumNS(QueuedConnection="QueuedConnection")
        GlobalColor = _EnumNS(transparent=0)
        FocusPolicy = _EnumNS(NoFocus=0)
        MouseButton = _EnumNS(LeftButton=1, RightButton=2)
        WidgetAttribute = _EnumNS(
            WA_TranslucentBackground=1,
            WA_ShowWithoutActivating=2,
            WA_TransparentForMouseEvents=3,
            WA_NoSystemBackground=4,
        )

    class _QPoint:
        def __init__(self, x: int = 0, y: int = 0) -> None:
            self._x, self._y = int(x), int(y)

        def x(self) -> int:
            return self._x

        def y(self) -> int:
            return self._y

    class _QPointF:
        def __init__(self, x: float = 0.0, y: float = 0.0) -> None:
            self._x, self._y = float(x), float(y)

        def x(self) -> float:
            return self._x

        def y(self) -> float:
            return self._y

        def toPoint(self) -> _QPoint:
            return _QPoint(int(round(self._x)), int(round(self._y)))

    class _QRect:
        def __init__(self, x: int = 0, y: int = 0, w: int = 0, h: int = 0) -> None:
            self._vals = (int(x), int(y), int(w), int(h))

        def x(self) -> int:
            return self._vals[0]

        def y(self) -> int:
            return self._vals[1]

        def width(self) -> int:
            return self._vals[2]

        def height(self) -> int:
            return self._vals[3]

    class _QRectF:
        def __init__(self, x: float = 0.0, y: float = 0.0, w: float = 0.0, h: float = 0.0) -> None:
            self._vals = (float(x), float(y), float(w), float(h))

    class _QTimer:
        def __init__(self, parent: Any = None) -> None:
            self.timeout = _BoundSignal()
            self._active = False
            self._interval = 0

        def start(self, ms: int) -> None:
            self._interval = int(ms)
            self._active = True

        def stop(self) -> None:
            self._active = False

        def isActive(self) -> bool:
            return self._active

        def interval(self) -> int:
            return self._interval

        def setInterval(self, ms: int) -> None:
            self._interval = int(ms)

        @staticmethod
        def singleShot(ms: int, fn: Callable[[], Any]) -> None:
            state["singleshot_calls"].append((int(ms), fn))

    qt_core.Qt = _Qt  # type: ignore[attr-defined]
    qt_core.QPoint = _QPoint  # type: ignore[attr-defined]
    qt_core.QPointF = _QPointF  # type: ignore[attr-defined]
    qt_core.QRect = _QRect  # type: ignore[attr-defined]
    qt_core.QRectF = _QRectF  # type: ignore[attr-defined]
    qt_core.QTimer = _QTimer  # type: ignore[attr-defined]

    qt_gui = types.ModuleType(f"{binding_name}.QtGui")

    class _QColor:
        def __init__(self, *args: Any) -> None:
            self.args = args

    class _QPalette:
        ColorRole = _EnumNS(
            Window=0, WindowText=1, Base=2, AlternateBase=3, ToolTipBase=4, ToolTipText=5,
            Text=6, Button=7, ButtonText=8, BrightText=9, Highlight=10, HighlightedText=11, Accent=12,
        )

        def setColor(self, *_args: Any) -> None:
            pass

    class _QIcon:
        def __init__(self, path: str = "") -> None:
            self._path = path

        def isNull(self) -> bool:
            return not bool(self._path)

    class _QFont:
        def __init__(self, *_args: Any) -> None:
            pass

        def setBold(self, _b: bool) -> None:
            pass

    class _QFontMetrics:
        def __init__(self, _f: Any) -> None:
            pass

        def horizontalAdvance(self, txt: str) -> int:
            return len(txt) * 7

        def height(self) -> int:
            return 14

    class _QFontDatabase:
        SystemFont = _EnumNS(FixedFont=1)

        @staticmethod
        def systemFont(_sf: Any) -> _QFont:
            return _QFont()

    class _QImage:
        Format = _EnumNS(Format_ARGB32_Premultiplied=1)

        def __init__(self, *args: Any) -> None:
            self.args = args

        def fill(self, _c: Any) -> None:
            pass

        def mirrored(self, *_args: Any) -> "_QImage":
            return _QImage(*self.args)

    class _QPixmap:
        def __init__(self, w: int = 32, h: int = 32, tag: str = "") -> None:
            self._w, self._h, self.tag = w, h, tag

        @staticmethod
        def fromImage(img: _QImage) -> "_QPixmap":
            tag = str(img.args[0]) if img.args else ""
            return _QPixmap(tag=tag)

        def isNull(self) -> bool:
            return False

        def scaled(self, w: int, h: int, *_args: Any) -> "_QPixmap":
            return _QPixmap(w=int(w), h=int(h), tag=self.tag)

    class _QRadialGradient:
        def __init__(self, *_args: Any) -> None:
            self.stops: List[Any] = []

        def setColorAt(self, pos: float, color: Any) -> None:
            self.stops.append((pos, color))

    class _QBrush:
        def __init__(self, obj: Any = None) -> None:
            self.obj = obj

    class _QPen:
        def __init__(self, *args: Any) -> None:
            self.args = args

    class _QPainter:
        RenderHint = _EnumNS(Antialiasing=1, SmoothPixmapTransform=2)

        def __init__(self, _target: Any = None) -> None:
            self.ops: List[Tuple[str, Any]] = []
            state["painters"].append(self)

        def setRenderHint(self, *_args: Any) -> None:
            pass

        def save(self) -> None:
            self.ops.append(("save", None))

        def restore(self) -> None:
            self.ops.append(("restore", None))

        def translate(self, x: float, y: float) -> None:
            self.ops.append(("translate", (x, y)))

        def scale(self, sx: float, sy: float) -> None:
            self.ops.append(("scale", (sx, sy)))

        def setOpacity(self, alpha: float) -> None:
            self.ops.append(("opacity", alpha))

        def setBrush(self, brush: Any) -> None:
            self.ops.append(("brush", brush))

        def setPen(self, pen: Any) -> None:
            self.ops.append(("pen", pen))

        def setFont(self, font: Any) -> None:
            pass

        def drawEllipse(self, *args: Any) -> None:
            self.ops.append(("ellipse", args))

        def drawPixmap(self, rect: _QRect, pm: _QPixmap) -> None:
            self.ops.append(("pixmap", (rect._vals, getattr(pm, "tag", ""))))

        def drawText(self, *args: Any) -> None:
            self.ops.append(("text", args))

        def drawRoundedRect(self, *args: Any) -> None:
            self.ops.append(("rounded_rect", args))

        def fillRect(self, *args: Any) -> None:
            self.ops.append(("fill_rect", args))

        def end(self) -> bool:
            self.ops.append(("end", None))
            return True

    class _QCursor:
        @staticmethod
        def pos() -> _QPoint:
            return _QPoint(*state["cursor_pos"])

    qt_gui.QColor = _QColor  # type: ignore[attr-defined]
    qt_gui.QPalette = _QPalette  # type: ignore[attr-defined]
    qt_gui.QIcon = _QIcon  # type: ignore[attr-defined]
    qt_gui.QFont = _QFont  # type: ignore[attr-defined]
    qt_gui.QFontMetrics = _QFontMetrics  # type: ignore[attr-defined]
    qt_gui.QFontDatabase = _QFontDatabase  # type: ignore[attr-defined]
    qt_gui.QImage = _QImage  # type: ignore[attr-defined]
    qt_gui.QPixmap = _QPixmap  # type: ignore[attr-defined]
    qt_gui.QRadialGradient = _QRadialGradient  # type: ignore[attr-defined]
    qt_gui.QBrush = _QBrush  # type: ignore[attr-defined]
    qt_gui.QPen = _QPen  # type: ignore[attr-defined]
    qt_gui.QPainter = _QPainter  # type: ignore[attr-defined]
    qt_gui.QCursor = _QCursor  # type: ignore[attr-defined]
    qt_gui.QCloseEvent = object  # type: ignore[attr-defined]
    qt_gui.QShowEvent = object  # type: ignore[attr-defined]
    qt_gui.QPaintEvent = object  # type: ignore[attr-defined]
    qt_gui.QMouseEvent = object  # type: ignore[attr-defined]

    qt_widgets = types.ModuleType(f"{binding_name}.QtWidgets")

    class _FakeStyle:
        def unpolish(self, _w: Any) -> None:
            pass

        def polish(self, _w: Any) -> None:
            pass

    class _QWidget:
        def __init__(self, parent: Any = None) -> None:
            self._parent = parent
            self._visible = False
            self._w = 360
            self._h = 310
            self._x = 0
            self._y = 0
            self._title = ""
            self._obj_name = ""
            self._icon = _QIcon()
            self._enabled = True
            self.destroyed = _BoundSignal()

        def setWindowFlags(self, _f: Any) -> None:
            pass

        def setAttribute(self, *_args: Any) -> None:
            pass

        def setFocusPolicy(self, *_args: Any) -> None:
            pass

        def setMouseTracking(self, *_args: Any) -> None:
            pass

        def setWindowIcon(self, icon: _QIcon) -> None:
            self._icon = icon

        def windowIcon(self) -> _QIcon:
            return self._icon

        def setObjectName(self, name: str) -> None:
            self._obj_name = name

        def objectName(self) -> str:
            return self._obj_name

        def setPalette(self, _pal: Any) -> None:
            pass

        def setStyleSheet(self, _ss: str) -> None:
            pass

        def setMinimumSize(self, *_args: Any) -> None:
            pass

        def resize(self, w: int, h: int) -> None:
            self._w, self._h = int(w), int(h)

        def setFixedSize(self, w: int, h: int) -> None:
            self._w, self._h = int(w), int(h)

        def width(self) -> int:
            return self._w

        def height(self) -> int:
            return self._h

        def move(self, x: int, y: int) -> None:
            self._x, self._y = int(x), int(y)

        def show(self) -> None:
            self._visible = True

        def hide(self) -> None:
            self._visible = False

        def isVisible(self) -> bool:
            return self._visible

        def setVisible(self, vis: bool) -> None:
            self._visible = bool(vis)

        def raise_(self) -> None:
            pass

        def activateWindow(self) -> None:
            pass

        def update(self) -> None:
            pass

        def close(self) -> bool:
            self._visible = False
            return True

        def deleteLater(self) -> None:
            self.destroyed.emit(self)

        def setWindowTitle(self, title: str) -> None:
            self._title = title

        def windowTitle(self) -> str:
            return self._title

        def setEnabled(self, en: bool) -> None:
            self._enabled = bool(en)

        def isEnabled(self) -> bool:
            return self._enabled

        def winId(self) -> int:
            return 9001

        def style(self) -> _FakeStyle:
            return _FakeStyle()

    class _QDialog(_QWidget):
        def accept(self) -> None:
            self._visible = False

        def reject(self) -> None:
            self._visible = False

        def closeEvent(self, _ev: Any) -> None:
            self._visible = False

    class _QFrame(_QWidget):
        Shape = _EnumNS(NoFrame=0)

    class _QLayout:
        def __init__(self, _parent: Any = None) -> None:
            pass

        def setContentsMargins(self, *_args: Any) -> None:
            pass

        def setSpacing(self, *_args: Any) -> None:
            pass

        def setHorizontalSpacing(self, *_args: Any) -> None:
            pass

        def setVerticalSpacing(self, *_args: Any) -> None:
            pass

        def setColumnStretch(self, *_args: Any) -> None:
            pass

        def addWidget(self, *_args: Any) -> None:
            pass

        def addLayout(self, *_args: Any) -> None:
            pass

        def addStretch(self, *_args: Any) -> None:
            pass

    class _QScrollArea(_QWidget):
        def setWidgetResizable(self, _b: bool) -> None:
            pass

        def setFrameShape(self, _s: Any) -> None:
            pass

        def viewport(self) -> _QWidget:
            return _QWidget()

        def setWidget(self, _w: Any) -> None:
            pass

    class _QTabWidget(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._tabs: List[Tuple[str, Any]] = []

        def addTab(self, widget: Any, title: str) -> int:
            self._tabs.append((title, widget))
            return len(self._tabs) - 1

        def count(self) -> int:
            return len(self._tabs)

        def tabText(self, idx: int) -> str:
            return self._tabs[idx][0]

    class _QLabel(_QWidget):
        def __init__(self, text: str = "", parent: Any = None) -> None:
            super().__init__(parent)
            self._text = text

        def setText(self, txt: str) -> None:
            self._text = txt

        def text(self) -> str:
            return self._text

        def clear(self) -> None:
            self._text = ""

        def setWordWrap(self, _b: bool) -> None:
            pass

        def setMinimumWidth(self, _w: int) -> None:
            pass

        def setAlignment(self, _a: Any) -> None:
            pass

        def setPixmap(self, pm: Any) -> None:
            self._pixmap = pm

    class _QLineEdit(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._text = ""
            self.editingFinished = _BoundSignal()
            self.returnPressed = _BoundSignal()
            self.textChanged = _BoundSignal()

        def setText(self, txt: str) -> None:
            if txt != self._text:
                self._text = txt
                self.textChanged.emit(txt)

        def text(self) -> str:
            return self._text

        def setMaxLength(self, _n: int) -> None:
            pass

        def setPlaceholderText(self, _txt: str) -> None:
            pass

    class _QSlider(_QWidget):
        def __init__(self, _orient: Any = 1, parent: Any = None) -> None:
            super().__init__(parent)
            self._val = 0
            self.valueChanged = _BoundSignal()

        def setRange(self, *_args: Any) -> None:
            pass

        def setSingleStep(self, _s: int) -> None:
            pass

        def setPageStep(self, _s: int) -> None:
            pass

        def setValue(self, v: int) -> None:
            v = int(v)
            if v != self._val:
                self._val = v
                self.valueChanged.emit(v)

        def value(self) -> int:
            return self._val

    class _QSpinBox(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._val = 15
            self.valueChanged = _BoundSignal()

        def setRange(self, *_args: Any) -> None:
            pass

        def setSuffix(self, _s: str) -> None:
            pass

        def setMaximumWidth(self, _w: int) -> None:
            pass

        def setValue(self, v: int) -> None:
            v = int(v)
            if v != self._val:
                self._val = v
                self.valueChanged.emit(v)

        def value(self) -> int:
            return self._val

    class _QCheckBox(_QWidget):
        def __init__(self, text: str = "", parent: Any = None) -> None:
            super().__init__(parent)
            self._text = text
            self._checked = False
            self.toggled = _BoundSignal()

        def setChecked(self, c: bool) -> None:
            c = bool(c)
            if c != self._checked:
                self._checked = c
                self.toggled.emit(c)

        def isChecked(self) -> bool:
            return self._checked

    class _QComboBox(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._items: List[Tuple[str, Any]] = []
            self._idx = -1
            self.currentIndexChanged = _BoundSignal()

        def addItem(self, label: str, data: Any = None) -> None:
            self._items.append((label, data))
            if self._idx < 0:
                self._idx = 0

        def findData(self, data: Any) -> int:
            for i, (_lbl, val) in enumerate(self._items):
                if val == data:
                    return i
            return -1

        def setCurrentIndex(self, idx: int) -> None:
            if idx != self._idx:
                self._idx = idx
                self.currentIndexChanged.emit(idx)

        def currentData(self) -> Any:
            if 0 <= self._idx < len(self._items):
                return self._items[self._idx][1]
            return None

    class _QProgressBar(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._val = 0

        def setRange(self, *_args: Any) -> None:
            pass

        def setFormat(self, _fmt: str) -> None:
            pass

        def setValue(self, v: int) -> None:
            self._val = int(v)

        def value(self) -> int:
            return self._val

    class _QPushButton(_QWidget):
        def __init__(self, text: str = "", parent: Any = None) -> None:
            super().__init__(parent)
            self._text = text
            self.clicked = _BoundSignal()

        def setAutoDefault(self, _b: bool) -> None:
            pass

        def setDefault(self, _b: bool) -> None:
            pass

        def click(self) -> None:
            if self._enabled:
                self.clicked.emit(False)

    class _QPlainTextEdit(_QWidget):
        LineWrapMode = _EnumNS(WidgetWidth=1)

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._text = ""

        def setReadOnly(self, _b: bool) -> None:
            pass

        def setMaximumHeight(self, _h: int) -> None:
            pass

        def setLineWrapMode(self, _m: Any) -> None:
            pass

        def setFont(self, _f: Any) -> None:
            pass

        def setPlainText(self, txt: str) -> None:
            self._text = txt

        def toPlainText(self) -> str:
            return self._text

    class _QAction:
        def __init__(self, text: str = "", sub: Any = None) -> None:
            self._text = text
            self._sub = sub
            self._enabled = True
            self._checkable = False
            self._checked = False
            self.triggered = _BoundSignal()

        def setEnabled(self, b: bool) -> None:
            self._enabled = bool(b)

        def isEnabled(self) -> bool:
            return self._enabled

        def setCheckable(self, b: bool) -> None:
            self._checkable = bool(b)

        def setChecked(self, b: bool) -> None:
            self._checked = bool(b)

        def isChecked(self) -> bool:
            return self._checked

        def text(self) -> str:
            return self._text

        def menu(self) -> Any:
            return self._sub

    class _QMenu(_QWidget):
        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._actions: List[_QAction] = []
            self.aboutToShow = _BoundSignal()

        def addAction(self, text: str) -> _QAction:
            act = _QAction(text)
            self._actions.append(act)
            return act

        def addSeparator(self) -> None:
            pass

        def addMenu(self, title: str) -> "_QMenu":
            sub = _QMenu(self)
            self._actions.append(_QAction(title, sub=sub))
            return sub

        def actions(self) -> List[_QAction]:
            return list(self._actions)

        def removeAction(self, act: _QAction) -> None:
            if act in self._actions:
                self._actions.remove(act)

        def clear(self) -> None:
            self._actions.clear()

        def exec(self, _pt: Any = None) -> None:
            pass

    class _QSystemTrayIcon(_QWidget):
        ActivationReason = _EnumNS(Trigger=1, Context=2)
        MessageIcon = _EnumNS(Information=1)

        def __init__(self, *_args: Any) -> None:
            super().__init__(None)
            self.activated = _BoundSignal()

        @staticmethod
        def isSystemTrayAvailable() -> bool:
            return bool(state["tray_available"])

        def setToolTip(self, _txt: str) -> None:
            pass

        def setContextMenu(self, _menu: Any) -> None:
            pass

        def showMessage(self, *_args: Any) -> None:
            pass

    class _FakeClipboard:
        def setText(self, txt: str) -> None:
            state["clipboard_text"] = txt

        def text(self) -> str:
            return state["clipboard_text"]

    class _FakeScreen:
        def geometry(self) -> _QRect:
            return _QRect(0, 0, 1920, 1080)

        def availableGeometry(self) -> _QRect:
            return _QRect(0, 0, 1920, 1036)

    class _QApplication:
        _inst: Optional["_QApplication"] = None
        _clip = _FakeClipboard()

        def __init__(self, _argv: Any = None) -> None:
            _QApplication._inst = self

        @classmethod
        def instance(cls) -> "_QApplication":
            if cls._inst is None:
                cls._inst = cls([])
            return cls._inst

        @classmethod
        def clipboard(cls) -> _FakeClipboard:
            return cls._clip

        @classmethod
        def focusWidget(cls) -> Any:
            return None

        @classmethod
        def quit(cls) -> None:
            state["quit_called"] = True

        def screens(self) -> List[_FakeScreen]:
            return [_FakeScreen()]

        def primaryScreen(self) -> _FakeScreen:
            return _FakeScreen()

    qt_widgets.QApplication = _QApplication  # type: ignore[attr-defined]
    qt_widgets.QWidget = _QWidget  # type: ignore[attr-defined]
    qt_widgets.QDialog = _QDialog  # type: ignore[attr-defined]
    qt_widgets.QFrame = _QFrame  # type: ignore[attr-defined]
    qt_widgets.QVBoxLayout = _QLayout  # type: ignore[attr-defined]
    qt_widgets.QHBoxLayout = _QLayout  # type: ignore[attr-defined]
    qt_widgets.QGridLayout = _QLayout  # type: ignore[attr-defined]
    qt_widgets.QScrollArea = _QScrollArea  # type: ignore[attr-defined]
    qt_widgets.QTabWidget = _QTabWidget  # type: ignore[attr-defined]
    qt_widgets.QLabel = _QLabel  # type: ignore[attr-defined]
    qt_widgets.QLineEdit = _QLineEdit  # type: ignore[attr-defined]
    qt_widgets.QSlider = _QSlider  # type: ignore[attr-defined]
    qt_widgets.QSpinBox = _QSpinBox  # type: ignore[attr-defined]
    qt_widgets.QCheckBox = _QCheckBox  # type: ignore[attr-defined]
    qt_widgets.QComboBox = _QComboBox  # type: ignore[attr-defined]
    qt_widgets.QProgressBar = _QProgressBar  # type: ignore[attr-defined]
    qt_widgets.QPushButton = _QPushButton  # type: ignore[attr-defined]
    qt_widgets.QPlainTextEdit = _QPlainTextEdit  # type: ignore[attr-defined]
    qt_widgets.QMenu = _QMenu  # type: ignore[attr-defined]
    qt_widgets.QSystemTrayIcon = _QSystemTrayIcon  # type: ignore[attr-defined]

    root = types.ModuleType(binding_name)
    root.QtCore = qt_core  # type: ignore[attr-defined]
    root.QtGui = qt_gui  # type: ignore[attr-defined]
    root.QtWidgets = qt_widgets  # type: ignore[attr-defined]

    def drain_queued() -> int:
        cnt = 0
        while not state["queued"].empty():
            fn, args = state["queued"].get_nowait()
            fn(*args)
            cnt += 1
        return cnt

    state["drain_queued"] = drain_queued
    modules = {
        binding_name: root,
        f"{binding_name}.QtCore": qt_core,
        f"{binding_name}.QtGui": qt_gui,
        f"{binding_name}.QtWidgets": qt_widgets,
    }
    return modules, state


def _make_fake_gtk_and_cairo() -> Tuple[Dict[str, types.ModuleType], Dict[str, Any]]:
    state: Dict[str, Any] = {
        "clipboard_text": "",
        "quit_called": False,
        "main_level": 1,
        "timeout_calls": [],
        "removed_sources": [],
        "idle_queue": queue.Queue(),
        "next_sid": 100,
        "layer_calls": [],
        "draw_areas": [],
        "input_regions": [],
        "cairo_ops": [],
    }

    class _EnumNS:
        def __init__(self, **vals: Any) -> None:
            for k, v in vals.items():
                setattr(self, k, v)

    class _StyleContext:
        def __init__(self) -> None:
            self.classes: set[str] = set()

        def add_class(self, name: str) -> None:
            self.classes.add(name)

        def remove_class(self, name: str) -> None:
            self.classes.discard(name)

        @staticmethod
        def add_provider_for_screen(*_args: Any) -> None:
            pass

    class _GtkWidget:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            self._signals: Dict[str, List[Callable[..., Any]]] = {}
            self._style_ctx = _StyleContext()
            self._visible = False
            self._mapped = False
            self._sensitive = True

        def connect(self, sig: str, cb: Callable[..., Any]) -> int:
            self._signals.setdefault(sig, []).append(cb)
            return len(self._signals[sig])

        def emit_fake(self, sig: str, *args: Any) -> Any:
            last = None
            for cb in list(self._signals.get(sig, [])):
                last = cb(self, *args)
            return last

        def get_style_context(self) -> _StyleContext:
            return self._style_ctx

        def set_size_request(self, *_args: Any) -> None:
            pass

        def set_valign(self, *_args: Any) -> None:
            pass

        def set_hexpand(self, *_args: Any) -> None:
            pass

        def set_margin_top(self, *_args: Any) -> None:
            pass

        def set_margin_bottom(self, *_args: Any) -> None:
            pass

        def set_margin_start(self, *_args: Any) -> None:
            pass

        def set_margin_end(self, *_args: Any) -> None:
            pass

        def set_no_show_all(self, *_args: Any) -> None:
            pass

        def show(self) -> None:
            self._visible = True
            self._mapped = True

        def show_all(self) -> None:
            self._visible = True
            self._mapped = True

        def hide(self) -> None:
            self._visible = False
            self._mapped = False

        def get_visible(self) -> bool:
            return self._visible

        def get_mapped(self) -> bool:
            return self._mapped

        def set_sensitive(self, b: bool) -> None:
            self._sensitive = bool(b)

        def get_sensitive(self) -> bool:
            return self._sensitive

        def destroy(self) -> None:
            self._visible = False
            self.emit_fake("destroy")

        def add_events(self, *_args: Any) -> None:
            pass

        def get_screen(self) -> Any:
            return _GdkScreen()

        def set_visual(self, *_args: Any) -> None:
            pass

        def get_window(self) -> None:
            return None

        def queue_draw(self) -> None:
            state["draw_areas"].append("full")

        def queue_draw_area(self, x: int, y: int, w: int, h: int) -> None:
            state["draw_areas"].append((x, y, w, h))

        def input_shape_combine_region(self, region: Any) -> None:
            state["input_regions"].append(list(region.rects))

    class _GtkWindow(_GtkWidget):
        def __init__(self, title: str = "", type: Any = None) -> None:
            super().__init__()
            self._title = title

        def set_title(self, title: str) -> None:
            self._title = title

        def get_title(self) -> str:
            return self._title

        def set_default_size(self, *_args: Any) -> None:
            pass

        def set_position(self, *_args: Any) -> None:
            pass

        def set_resizable(self, *_args: Any) -> None:
            pass

        def set_icon_from_file(self, *_args: Any) -> None:
            pass

        def set_decorated(self, *_args: Any) -> None:
            pass

        def set_app_paintable(self, *_args: Any) -> None:
            pass

        def set_skip_taskbar_hint(self, *_args: Any) -> None:
            pass

        def set_skip_pager_hint(self, *_args: Any) -> None:
            pass

        def set_accept_focus(self, *_args: Any) -> None:
            pass

        def add(self, *_args: Any) -> None:
            pass

        def present(self) -> None:
            self._visible = True

    class _GtkBox(_GtkWidget):
        def __init__(self, **_kwargs: Any) -> None:
            super().__init__()
            self._children: List[Any] = []

        def pack_start(self, child: Any, *_args: Any) -> None:
            self._children.append(child)

        def pack_end(self, child: Any, *_args: Any) -> None:
            self._children.append(child)

    class _GtkNotebook(_GtkWidget):
        def __init__(self) -> None:
            super().__init__()
            self.pages: List[Tuple[str, Any]] = []

        def set_scrollable(self, _b: bool) -> None:
            pass

        def append_page(self, page: Any, tab_lbl: Any) -> int:
            self.pages.append((tab_lbl.get_text(), page))
            return len(self.pages) - 1

    class _GtkScrolledWindow(_GtkWidget):
        def set_policy(self, *_args: Any) -> None:
            pass

        def set_shadow_type(self, *_args: Any) -> None:
            pass

        def set_min_content_height(self, *_args: Any) -> None:
            pass

        def set_max_content_height(self, *_args: Any) -> None:
            pass

        def add(self, *_args: Any) -> None:
            pass

    class _GtkLabel(_GtkWidget):
        def __init__(self, label: str = "") -> None:
            super().__init__()
            self._text = label

        def set_text(self, txt: str) -> None:
            self._text = txt

        def get_text(self) -> str:
            return self._text

        def set_xalign(self, _a: float) -> None:
            pass

        def set_line_wrap(self, _b: bool) -> None:
            pass

        def set_selectable(self, _b: bool) -> None:
            pass

        def set_width_chars(self, _n: int) -> None:
            pass

    class _GtkEntry(_GtkWidget):
        def __init__(self) -> None:
            super().__init__()
            self._text = ""

        def set_max_length(self, _n: int) -> None:
            pass

        def set_width_chars(self, _n: int) -> None:
            pass

        def set_text(self, txt: str) -> None:
            if txt != self._text:
                self._text = txt
                self.emit_fake("changed")

        def get_text(self) -> str:
            return self._text

    class _GtkAdjustment:
        def __init__(self, value: float = 0.0, **_kwargs: Any) -> None:
            self._val = float(value)
            self._scale: Any = None

        def get_value(self) -> float:
            return self._val

        def set_value(self, v: float) -> None:
            if float(v) != self._val:
                self._val = float(v)
                if self._scale is not None:
                    self._scale.emit_fake("value-changed")

    class _GtkScale(_GtkWidget):
        def __init__(self, orientation: Any = None, adjustment: Optional[_GtkAdjustment] = None) -> None:
            super().__init__()
            self._adj = adjustment or _GtkAdjustment()
            self._adj._scale = self

        def set_digits(self, _d: int) -> None:
            pass

        def set_draw_value(self, _b: bool) -> None:
            pass

        def get_value(self) -> float:
            return self._adj.get_value()

        def set_value(self, v: float) -> None:
            self._adj.set_value(v)

    class _GtkSpinButton(_GtkWidget):
        def __init__(self, adjustment: Optional[_GtkAdjustment] = None, **_kwargs: Any) -> None:
            super().__init__()
            self._adj = adjustment or _GtkAdjustment(30)

        def set_numeric(self, _b: bool) -> None:
            pass

        def set_width_chars(self, _n: int) -> None:
            pass

        def get_value_as_int(self) -> int:
            return int(round(self._adj.get_value()))

        def set_value(self, v: float) -> None:
            if float(v) != self._adj._val:
                self._adj._val = float(v)
                self.emit_fake("value-changed")

    class _GtkSwitch(_GtkWidget):
        def __init__(self) -> None:
            super().__init__()
            self._active = False

        def set_active(self, b: bool) -> None:
            b = bool(b)
            if b != self._active:
                self._active = b
                self.emit_fake("notify::active", None)

        def get_active(self) -> bool:
            return self._active

    class _GtkProgressBar(_GtkWidget):
        def __init__(self) -> None:
            super().__init__()
            self._frac = 0.0
            self._text = ""

        def set_show_text(self, _b: bool) -> None:
            pass

        def set_fraction(self, f: float) -> None:
            self._frac = float(f)

        def get_fraction(self) -> float:
            return self._frac

        def set_text(self, t: str) -> None:
            self._text = t

        def get_text(self) -> str:
            return self._text

        def pulse(self) -> None:
            pass

    class _GtkComboBoxText(_GtkWidget):
        def __init__(self) -> None:
            super().__init__()
            self._items: Dict[str, str] = {}
            self._active_id: Optional[str] = None

        def append(self, id_: str, text: str) -> None:
            self._items[id_] = text

        def set_active_id(self, id_: str) -> None:
            if id_ != self._active_id:
                self._active_id = id_
                self.emit_fake("changed")

        def get_active_id(self) -> Optional[str]:
            return self._active_id

    class _GtkTextBuffer:
        def __init__(self) -> None:
            self._text = ""

        def set_text(self, t: str) -> None:
            self._text = t

        def get_bounds(self) -> Tuple[int, int]:
            return (0, len(self._text))

        def get_text(self, s: int, e: int, _ih: bool) -> str:
            return self._text[s:e]

    class _GtkTextView(_GtkWidget):
        def __init__(self) -> None:
            super().__init__()
            self._buf = _GtkTextBuffer()

        def set_editable(self, _b: bool) -> None:
            pass

        def set_cursor_visible(self, _b: bool) -> None:
            pass

        def set_wrap_mode(self, _m: Any) -> None:
            pass

        def set_left_margin(self, _n: int) -> None:
            pass

        def set_right_margin(self, _n: int) -> None:
            pass

        def set_top_margin(self, _n: int) -> None:
            pass

        def set_bottom_margin(self, _n: int) -> None:
            pass

        def get_buffer(self) -> _GtkTextBuffer:
            return self._buf

    class _GtkButton(_GtkWidget):
        def __init__(self, label: str = "") -> None:
            super().__init__()
            self._label = label

        def click(self) -> None:
            if self._sensitive:
                self.emit_fake("clicked")

    class _GtkLinkButton(_GtkButton):
        def __init__(self, uri: str = "", label: str = "") -> None:
            super().__init__(label=label)
            self._uri = uri

        def set_uri(self, u: str) -> None:
            self._uri = u

        def set_label(self, l: str) -> None:
            self._label = l

    class _GtkMenuItem(_GtkWidget):
        def __init__(self, label: str = "") -> None:
            super().__init__()
            self._label = label
            self._submenu: Any = None

        def set_submenu(self, sub: Any) -> None:
            self._submenu = sub

    class _GtkCheckMenuItem(_GtkMenuItem):
        def __init__(self, label: str = "") -> None:
            super().__init__(label=label)
            self._active = False

        def set_draw_as_radio(self, _b: bool) -> None:
            pass

        def set_active(self, b: bool) -> None:
            self._active = bool(b)

        def get_active(self) -> bool:
            return self._active

    class _GtkMenu(_GtkWidget):
        def __init__(self) -> None:
            super().__init__()
            self._children: List[Any] = []

        def append(self, item: Any) -> None:
            self._children.append(item)

        def remove(self, item: Any) -> None:
            if item in self._children:
                self._children.remove(item)

        def get_children(self) -> List[Any]:
            return list(self._children)

        def popup_at_pointer(self, _ev: Any = None) -> None:
            pass

    class _GtkClipboard:
        @staticmethod
        def get(_sel: Any) -> "_GtkClipboard":
            return _GtkClipboard()

        def set_text(self, txt: str, _length: int) -> None:
            state["clipboard_text"] = txt

        def store(self) -> None:
            pass

    class _GtkCssProvider:
        def load_from_data(self, _data: bytes) -> None:
            pass

    class _GtkMessageDialog(_GtkWindow):
        def __init__(self, **_kwargs: Any) -> None:
            super().__init__()

        def format_secondary_text(self, _t: str) -> None:
            pass

        def add_button(self, *_args: Any) -> None:
            pass

    gtk_mod = types.ModuleType("gi.repository.Gtk")
    gtk_mod.Window = _GtkWindow  # type: ignore[attr-defined]
    gtk_mod.Box = _GtkBox  # type: ignore[attr-defined]
    gtk_mod.Notebook = _GtkNotebook  # type: ignore[attr-defined]
    gtk_mod.ScrolledWindow = _GtkScrolledWindow  # type: ignore[attr-defined]
    gtk_mod.Label = _GtkLabel  # type: ignore[attr-defined]
    gtk_mod.Entry = _GtkEntry  # type: ignore[attr-defined]
    gtk_mod.Adjustment = _GtkAdjustment  # type: ignore[attr-defined]
    gtk_mod.Scale = _GtkScale  # type: ignore[attr-defined]
    gtk_mod.SpinButton = _GtkSpinButton  # type: ignore[attr-defined]
    gtk_mod.Switch = _GtkSwitch  # type: ignore[attr-defined]
    gtk_mod.ProgressBar = _GtkProgressBar  # type: ignore[attr-defined]
    gtk_mod.ComboBoxText = _GtkComboBoxText  # type: ignore[attr-defined]
    gtk_mod.TextView = _GtkTextView  # type: ignore[attr-defined]
    gtk_mod.Button = _GtkButton  # type: ignore[attr-defined]
    gtk_mod.LinkButton = _GtkLinkButton  # type: ignore[attr-defined]
    gtk_mod.Menu = _GtkMenu  # type: ignore[attr-defined]
    gtk_mod.MenuItem = _GtkMenuItem  # type: ignore[attr-defined]
    gtk_mod.CheckMenuItem = _GtkCheckMenuItem  # type: ignore[attr-defined]
    gtk_mod.SeparatorMenuItem = lambda: _GtkMenuItem("-")  # type: ignore[attr-defined]
    class _GtkImage(_GtkWidget):
        @staticmethod
        def new_from_pixbuf(pb: Any) -> "_GtkImage":
            img = _GtkImage()
            img._pixbuf = pb
            return img

    gtk_mod.Image = _GtkImage  # type: ignore[attr-defined]
    gtk_mod.MessageDialog = _GtkMessageDialog  # type: ignore[attr-defined]
    gtk_mod.Clipboard = _GtkClipboard  # type: ignore[attr-defined]
    gtk_mod.CssProvider = _GtkCssProvider  # type: ignore[attr-defined]
    gtk_mod.StyleContext = _StyleContext  # type: ignore[attr-defined]
    gtk_mod.WindowType = _EnumNS(TOPLEVEL=0)  # type: ignore[attr-defined]
    gtk_mod.WindowPosition = _EnumNS(CENTER=1)  # type: ignore[attr-defined]
    gtk_mod.Orientation = _EnumNS(HORIZONTAL=0, VERTICAL=1)  # type: ignore[attr-defined]
    gtk_mod.Align = _EnumNS(CENTER=2)  # type: ignore[attr-defined]
    gtk_mod.PolicyType = _EnumNS(NEVER=0, AUTOMATIC=1)  # type: ignore[attr-defined]
    gtk_mod.ShadowType = _EnumNS(NONE=0)  # type: ignore[attr-defined]
    gtk_mod.WrapMode = _EnumNS(WORD_CHAR=2)  # type: ignore[attr-defined]
    gtk_mod.MessageType = _EnumNS(INFO=0)  # type: ignore[attr-defined]
    gtk_mod.ButtonsType = _EnumNS(NONE=0, CLOSE=1)  # type: ignore[attr-defined]
    gtk_mod.ResponseType = _EnumNS(YES=1, ACCEPT=2, CLOSE=3)  # type: ignore[attr-defined]
    gtk_mod.STYLE_PROVIDER_PRIORITY_APPLICATION = 600  # type: ignore[attr-defined]
    gtk_mod.main_level = lambda: state["main_level"]  # type: ignore[attr-defined]
    gtk_mod.main_quit = lambda: state.__setitem__("quit_called", True)  # type: ignore[attr-defined]

    class _GdkRect:
        def __init__(self, x: int, y: int, w: int, h: int) -> None:
            self.x, self.y, self.width, self.height = x, y, w, h

    class _GdkMonitor:
        def get_geometry(self) -> _GdkRect:
            return _GdkRect(0, 0, 1920, 1080)

        def get_workarea(self) -> _GdkRect:
            return _GdkRect(0, 0, 1920, 1036)

    class _GdkDisplay:
        _mon = _GdkMonitor()

        @staticmethod
        def get_default() -> "_GdkDisplay":
            return _GdkDisplay()

        def get_n_monitors(self) -> int:
            return 1

        def get_primary_monitor(self) -> _GdkMonitor:
            return self._mon

        def get_monitor(self, _idx: int) -> _GdkMonitor:
            return self._mon

    class _GdkScreen:
        @staticmethod
        def get_default() -> "_GdkScreen":
            return _GdkScreen()

        def get_rgba_visual(self) -> object:
            return object()

        def is_composited(self) -> bool:
            return True

    gdk_mod = types.ModuleType("gi.repository.Gdk")
    gdk_mod.Screen = _GdkScreen  # type: ignore[attr-defined]
    gdk_mod.Display = _GdkDisplay  # type: ignore[attr-defined]
    gdk_mod.SELECTION_CLIPBOARD = "CLIPBOARD"  # type: ignore[attr-defined]
    gdk_mod.CURRENT_TIME = 0  # type: ignore[attr-defined]
    gdk_mod.EventMask = _EnumNS(BUTTON_PRESS_MASK=1, BUTTON_RELEASE_MASK=2, POINTER_MOTION_MASK=4)  # type: ignore[attr-defined]
    gdk_mod.cairo_surface_create_from_pixbuf = lambda pb, _s, _w: _CairoSurface(pb.path)  # type: ignore[attr-defined]

    class _FakePixbuf:
        def __init__(self, path: str) -> None:
            self.path = path

        def flip(self, _horiz: bool) -> "_FakePixbuf":
            return _FakePixbuf(self.path)

        def scale_simple(self, *_args: Any) -> "_FakePixbuf":
            return _FakePixbuf(self.path)

    pixbuf_mod = types.ModuleType("gi.repository.GdkPixbuf")
    pixbuf_mod.Pixbuf = _EnumNS(new_from_file=lambda path: _FakePixbuf(path))  # type: ignore[attr-defined]
    pixbuf_mod.InterpType = _EnumNS(NEAREST=0)  # type: ignore[attr-defined]

    glib_mod = types.ModuleType("gi.repository.GLib")

    def _timeout_add(ms: int, fn: Callable[..., Any], *args: Any) -> int:
        sid = state["next_sid"]
        state["next_sid"] += 1
        state["timeout_calls"].append((sid, int(ms), fn))
        return sid

    def _source_remove(sid: int) -> bool:
        state["removed_sources"].append(sid)
        return True

    def _idle_add(fn: Callable[..., Any], *args: Any) -> int:
        state["idle_queue"].put((fn, args))
        return 1

    glib_mod.timeout_add = _timeout_add  # type: ignore[attr-defined]
    glib_mod.source_remove = _source_remove  # type: ignore[attr-defined]
    glib_mod.idle_add = _idle_add  # type: ignore[attr-defined]

    layer_mod = types.ModuleType("gi.repository.GtkLayerShell")
    for fn_name in (
        "init_for_window", "set_namespace", "set_layer", "set_keyboard_mode",
        "set_exclusive_zone", "set_anchor", "set_margin", "set_monitor",
    ):
        setattr(layer_mod, fn_name, lambda *args, _n=fn_name: state["layer_calls"].append((_n, args)))
    layer_mod.Layer = _EnumNS(OVERLAY=3)  # type: ignore[attr-defined]
    layer_mod.KeyboardMode = _EnumNS(NONE=0)  # type: ignore[attr-defined]
    layer_mod.Edge = _EnumNS(LEFT=0, RIGHT=1, TOP=2, BOTTOM=3)  # type: ignore[attr-defined]

    repo_mod = types.ModuleType("gi.repository")
    repo_mod.Gtk = gtk_mod  # type: ignore[attr-defined]
    repo_mod.Gdk = gdk_mod  # type: ignore[attr-defined]
    repo_mod.GdkPixbuf = pixbuf_mod  # type: ignore[attr-defined]
    repo_mod.GLib = glib_mod  # type: ignore[attr-defined]
    repo_mod.GtkLayerShell = layer_mod  # type: ignore[attr-defined]

    gi_mod = types.ModuleType("gi")

    def _require_version(ns: str, _ver: str) -> None:
        if ns in ("AyatanaAppIndicator3", "AppIndicator3"):
            raise ValueError("optional indicator absent")

    gi_mod.require_version = _require_version  # type: ignore[attr-defined]
    gi_mod.repository = repo_mod  # type: ignore[attr-defined]

    class _CairoSurface:
        def __init__(self, tag: Any = None, *_args: Any) -> None:
            self.tag = str(tag or "")

    class _CairoSource:
        def set_filter(self, _f: Any) -> None:
            pass

    class _CairoTextExtents:
        width = 40.0
        height = 12.0
        x_bearing = 0.0
        y_bearing = -10.0

    class _CairoContext:
        def __init__(self, _surf: Any = None) -> None:
            self._source_tag = ""

        def set_operator(self, *_args: Any) -> None:
            pass

        def set_source_rgba(self, *args: Any) -> None:
            state["cairo_ops"].append(("rgba", args))

        def paint(self) -> None:
            state["cairo_ops"].append(("paint", None))

        def paint_with_alpha(self, alpha: float) -> None:
            state["cairo_ops"].append(("paint_with_alpha", (self._source_tag, float(alpha))))

        def save(self) -> None:
            pass

        def restore(self) -> None:
            pass

        def translate(self, *_args: Any) -> None:
            pass

        def scale(self, *_args: Any) -> None:
            pass

        def set_source(self, src: Any) -> None:
            state["cairo_ops"].append(("set_source", src))

        def set_source_surface(self, surf: _CairoSurface, *_args: Any) -> None:
            self._source_tag = surf.tag
            state["cairo_ops"].append(("surface", surf.tag))

        def get_source(self) -> _CairoSource:
            return _CairoSource()

        def new_path(self) -> None:
            pass

        def new_sub_path(self) -> None:
            pass

        def close_path(self) -> None:
            pass

        def arc(self, *_args: Any) -> None:
            state["cairo_ops"].append(("arc", _args))

        def fill(self) -> None:
            state["cairo_ops"].append(("fill", None))

        def fill_preserve(self) -> None:
            pass

        def stroke(self) -> None:
            state["cairo_ops"].append(("stroke", None))

        def set_line_width(self, *_args: Any) -> None:
            pass

        def select_font_face(self, *_args: Any) -> None:
            pass

        def set_font_size(self, *_args: Any) -> None:
            pass

        def move_to(self, *_args: Any) -> None:
            pass

        def show_text(self, *_args: Any) -> None:
            pass

        def text_extents(self, _txt: str) -> _CairoTextExtents:
            return _CairoTextExtents()

        def rectangle(self, *_args: Any) -> None:
            pass

    class _CairoRadialGradient:
        def __init__(self, *_args: Any) -> None:
            self.stops: List[Any] = []

        def add_color_stop_rgba(self, *args: Any) -> None:
            self.stops.append(args)

    class _CairoRectangleInt:
        def __init__(self, x: int, y: int, w: int, h: int) -> None:
            self.rect = (x, y, w, h)

    class _CairoRegion:
        def __init__(self) -> None:
            self.rects: List[Tuple[int, int, int, int]] = []

        def union(self, rect_int: _CairoRectangleInt) -> None:
            self.rects.append(rect_int.rect)

    cairo_mod = types.ModuleType("cairo")
    cairo_mod.FORMAT_ARGB32 = 0  # type: ignore[attr-defined]
    cairo_mod.OPERATOR_SOURCE = 1  # type: ignore[attr-defined]
    cairo_mod.OPERATOR_OVER = 2  # type: ignore[attr-defined]
    cairo_mod.FILTER_GOOD = 3  # type: ignore[attr-defined]
    cairo_mod.FONT_SLANT_NORMAL = 0  # type: ignore[attr-defined]
    cairo_mod.FONT_WEIGHT_BOLD = 1  # type: ignore[attr-defined]
    cairo_mod.FONT_WEIGHT_NORMAL = 0  # type: ignore[attr-defined]
    cairo_mod.ImageSurface = _CairoSurface  # type: ignore[attr-defined]
    cairo_mod.Context = _CairoContext  # type: ignore[attr-defined]
    cairo_mod.RadialGradient = _CairoRadialGradient  # type: ignore[attr-defined]
    cairo_mod.Region = _CairoRegion  # type: ignore[attr-defined]
    cairo_mod.RectangleInt = _CairoRectangleInt  # type: ignore[attr-defined]

    def drain_idle() -> int:
        cnt = 0
        while not state["idle_queue"].empty():
            fn, args = state["idle_queue"].get_nowait()
            fn(*args)
            cnt += 1
        return cnt

    state["drain_idle"] = drain_idle

    modules = {
        "gi": gi_mod,
        "gi.repository": repo_mod,
        "gi.repository.Gtk": gtk_mod,
        "gi.repository.Gdk": gdk_mod,
        "gi.repository.GdkPixbuf": pixbuf_mod,
        "gi.repository.GLib": glib_mod,
        "gi.repository.GtkLayerShell": layer_mod,
        "cairo": cairo_mod,
    }
    return modules, state


# ---------------------------------------------------------------------------
# 7. Mocked integration tests: ui_settings_qt, ui_settings_gtk, backend_qt, backend_wayland_gtk
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("binding_name", ["PySide6", "PyQt6"])
def test_ui_settings_qt_dialog_tabs_sync_and_callbacks(
    binding_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "PyQt6" if binding_name == "PySide6" else "PySide6"
    qt_mods, qt_state = _make_fake_qt6(binding_name)
    # Block the alternate binding with None so real installed PySide6/PyQt6 in CI cannot leak in.
    qt_mods[other] = None  # type: ignore[assignment]
    qt_mods[f"{other}.QtCore"] = None  # type: ignore[assignment]
    qt_mods[f"{other}.QtGui"] = None  # type: ignore[assignment]
    qt_mods[f"{other}.QtWidgets"] = None  # type: ignore[assignment]
    removals = ("cat_pet.ui_settings_qt", other)

    with _TempModuleScope(removals, qt_mods):
        ui_mod = importlib.import_module("cat_pet.ui_settings_qt")
        assert ui_mod.QT_BINDING == binding_name

        monkeypatch.setattr(
            ui_mod,
            "detect_linux_session",
            lambda: SessionInfo("linux", "wayland", "gnome", "gnome"),
        )
        monkeypatch.setattr(ui_mod, "get_hotkey_setup_info", lambda spec: {
            "valid": True,
            "hotkey": spec or "Ctrl+Alt+M",
            "command": "miku --toggle-hide",
            "session_type": "wayland",
            "compositor": "gnome",
            "snippet": f"gsettings set ... {spec}",
            "instructions": "Register GNOME shortcut.",
        })

        config_events: List[Tuple[PetConfig, bool]] = []
        autostart_calls: List[bool] = []
        sound_tests: List[str] = []
        rebind_calls: List[str] = []
        wayland_calls: List[str] = []
        check_calls: List[int] = []
        install_calls: List[int] = []

        cfg = PetConfig(pet_name="Miku", scale=1.0, fps=30, total_pets=38)
        install_ro = InstallInfo("readonly", "x86_64", Path("/usr/bin/miku"), writable=False, reason="Read-only")
        dlg = ui_mod.MikuSettingsDialog(
            cfg,
            on_config_changed=lambda c, lof: config_events.append((c, lof)),
            on_toggle_autostart=lambda en: autostart_calls.append(en) or False,
            on_test_sound=lambda ev: sound_tests.append(ev),
            on_rebind_hotkey=lambda sp: (rebind_calls.append(sp) or True, f"Bound {sp}"),
            on_setup_wayland_hotkey=lambda sp: (wayland_calls.append(sp) or True, f"Registered {sp}"),
            on_check_updates=lambda: check_calls.append(1),
            on_install_update=lambda: install_calls.append(1),
        )

        # 5 tabs verified
        assert [dlg._tabs.tabText(i) for i in range(dlg._tabs.count())] == [
            "General", "Behavior", "Sound & Music", "Hotkeys & Portal", "Updates & About"
        ]
        # sync_state must NOT fire feedback save events
        config_events.clear()
        dlg.sync_state(
            PetConfig(pet_name="Miku39", scale=1.5, fps=45, total_pets=39, hide_hotkey="Super+M"),
            total_pets=39,
            autostart_enabled=True,
            install_info=install_ro,
            hotkey_status="Active",
            gnome_ext_active=True,
        )
        assert config_events == []
        assert dlg._total_pets_label.text() == "Total Pets: 39"
        assert dlg._milestone_9_bar.value() == 3
        assert dlg._milestone_39_bar.value() == 39
        assert dlg._gnome_badge.text() == "Active"

        # User edits: size slider -> layout_or_fps_changed=True, autostart failure rolls back
        dlg._size_slider.setValue(180)
        assert len(config_events) == 1
        assert config_events[-1][0].scale == 1.8 and config_events[-1][1] is True

        dlg._autostart_chk.setChecked(False)
        assert autostart_calls == [False]
        assert dlg._autostart_chk.isChecked() is True  # rolled back

        # Sound preview & hotkey buttons
        dlg._test_meow_btn.click()
        dlg._test_39_btn.click()
        dlg._test_portal_btn.click()
        assert sound_tests == ["meow", "miku39", "portal_out"]

        dlg._hotkey_edit.setText("Ctrl+Shift+K")
        dlg._apply_hotkey_btn.click()
        dlg._copy_snippet_btn.click()
        dlg._bind_de_btn.click()
        assert rebind_calls == ["Ctrl+Shift+K"]
        assert wayland_calls == ["Ctrl+Shift+K"]
        assert "Ctrl+Shift+K" in qt_state["clipboard_text"]

        # Update button stays disabled when install is read-only; enabled when writable + has_update + not busy
        upd = ReleaseUpdateInfo("v1.3.0", "1.3.0", "https://ex/r", "Miku.AppImage", "https://ex/a", "https://ex/s", True)
        dlg.set_update_state(status_text="Available", update_info=upd, busy=False, progress_pct=50)
        assert dlg._update_progress_bar.isVisible() is True
        assert dlg._update_progress_bar.value() == 50
        assert dlg._install_update_btn.isEnabled() is False

        install_rw = InstallInfo("appimage", "x86_64", Path("/tmp/Miku.AppImage"), writable=True)
        dlg.sync_state(cfg, total_pets=39, autostart_enabled=False, install_info=install_rw)
        dlg.set_update_state(status_text="Ready", update_info=upd, busy=False, progress_pct=-1)
        assert dlg._update_progress_bar.isVisible() is False
        assert dlg._install_update_btn.isEnabled() is True
        dlg._check_updates_btn.click()
        dlg._install_update_btn.click()
        assert check_calls == [1] and install_calls == [1]


def test_ui_settings_gtk_zero_layer_shell_and_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    # AST verification: ui_settings_gtk.py must NEVER import or touch GtkLayerShell or KeyboardMode
    src = (PROJECT_ROOT / "cat_pet" / "ui_settings_gtk.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "GtkLayerShell" not in alias.name and "KeyboardMode" not in alias.name
        elif isinstance(node, ast.ImportFrom):
            assert "GtkLayerShell" not in (node.module or "")
            for alias in node.names:
                assert alias.name not in ("GtkLayerShell", "KeyboardMode")
        elif isinstance(node, ast.Name):
            assert node.id not in ("GtkLayerShell", "KeyboardMode")
        elif isinstance(node, ast.Attribute):
            assert node.attr not in ("GtkLayerShell", "KeyboardMode")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "require_version":
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        assert "GtkLayerShell" not in arg.value

    gtk_mods, gtk_state = _make_fake_gtk_and_cairo()
    with _TempModuleScope(("cat_pet.ui_settings_gtk",), gtk_mods):
        ui_gtk = importlib.import_module("cat_pet.ui_settings_gtk")
        monkeypatch.setattr(
            ui_gtk,
            "detect_linux_session",
            lambda: SessionInfo("linux", "wayland", "gnome", "gnome"),
        )
        monkeypatch.setattr(ui_gtk, "get_hotkey_setup_info", lambda spec: {
            "valid": True,
            "hotkey": spec,
            "command": "miku --toggle-hide",
            "session_type": "wayland",
            "compositor": "gnome",
            "snippet": f"gsettings set ... {spec}",
            "instructions": "Register shortcut.",
        })

        saved_events: List[Tuple[PetConfig, bool]] = []
        autostart_calls: List[bool] = []
        sounds: List[str] = []
        rebinds: List[str] = []
        de_calls: List[str] = []
        upd_checks: List[int] = []
        upd_installs: List[int] = []

        cfg = PetConfig(pet_name="Miku", scale=1.0, fps=30, total_pets=10)
        win = ui_gtk.MikuSettingsWindow(
            cfg,
            on_config_changed=lambda c, lof: saved_events.append((c, lof)),
            on_toggle_autostart=lambda en: autostart_calls.append(en) or False,
            on_test_sound=lambda ev: sounds.append(ev),
            on_rebind_hotkey=lambda sp: (rebinds.append(sp) or True, "Saved"),
            on_setup_wayland_hotkey=lambda sp: (de_calls.append(sp) or True, "Registered"),
            on_check_updates=lambda: upd_checks.append(1),
            on_install_update=lambda: upd_installs.append(1),
        )
        assert [title for title, _ in win._notebook.pages] == [
            "General", "Behavior", "Sound & Music", "Hotkeys & Portal", "Updates & About"
        ]

        # sync_state does not emit on_config_changed
        saved_events.clear()
        install_rw = InstallInfo("appimage", "x86_64", Path("/tmp/Miku.AppImage"), writable=True)
        win.sync_state(
            PetConfig(pet_name="MikuGtk", scale=1.25, fps=60, total_pets=18, hide_hotkey="Super+M"),
            total_pets=18,
            autostart_enabled=True,
            install_info=install_rw,
            hotkey_status="Wayland",
            gnome_ext_active=True,
        )
        assert saved_events == []
        assert win._gnome_ext_label.get_text() == "Active"
        assert win._milestone9_bar.get_fraction() == 1.0

        # Scale change triggers layout_or_fps_changed=True; autostart False rolls back
        win._scale_scale.set_value(1.50)
        assert len(saved_events) == 1 and saved_events[-1][0].scale == 1.5 and saved_events[-1][1] is True
        win._autostart_switch.set_active(False)
        assert autostart_calls == [False] and win._autostart_switch.get_active() is True

        # Update controls & delete-event hide
        upd = ReleaseUpdateInfo("v1.3.0", "1.3.0", "https://ex/r", "Miku.AppImage", "https://ex/a", "https://ex/s", True)
        win.set_update_state(status_text="Ready", update_info=upd, busy=False, progress_pct=40)
        assert win._update_progress.get_fraction() == 0.4
        assert win._install_update_btn.get_sensitive() is True
        win._check_updates_btn.click()
        win._install_update_btn.click()
        assert upd_checks == [1] and upd_installs == [1]

        win.show()
        assert win.emit_fake("delete-event", None) is True
        assert win.get_visible() is False
        win.destroy()


def test_backend_qt_portal_zero_clip_hidden_idle_and_update_relaunch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qt_mods, qt_state = _make_fake_qt6("PySide6")
    qt_mods["PyQt6"] = None  # type: ignore[assignment]
    with _TempModuleScope(("cat_pet.backend_qt", "cat_pet.ui_settings_qt", "PyQt6"), qt_mods):
        bqt = importlib.import_module("cat_pet.backend_qt")
        lib = SpriteLibrary(PROJECT_ROOT / "assets")

        class FakeX11Overlay:
            def __init__(self) -> None:
                self.available = True
                self.mask_history: List[List[Tuple[int, int, int, int]]] = []
                self.closed = False
                self._last_rects_sig = None

            def apply_overlay_hints(self, _wid: int) -> None:
                pass

            def set_input_rects(self, _wid: int, rects: List[Tuple[int, int, int, int]]) -> None:
                self.mask_history.append(list(rects))

            def close(self) -> None:
                self.closed = True

        class FakeHotkey:
            def __init__(self, spec: str) -> None:
                self.bound = True
                self.spec = spec
                self.last_error = ""
                self.triggered = False
                self.closed = False

            def poll_triggered(self) -> bool:
                val = self.triggered
                self.triggered = False
                return val

            def rebind(self, spec: str) -> Tuple[bool, str]:
                self.spec = spec
                return True, f"Bound {spec}"

            def close(self) -> None:
                self.closed = True

        class FakeWinProbe:
            available = True

            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                self.wrect: Optional[WindowRect] = None

            def set_self_window_id(self, _wid: int) -> None:
                pass

            def query(self) -> Optional[WindowRect]:
                return self.wrect

            def close(self) -> None:
                pass

        class FakeMprisProbe:
            available = False

            def query(self) -> Tuple[bool, str]:
                return (False, "")

            def close(self) -> None:
                pass

        class FakeIpc:
            available = True

            def __init__(self) -> None:
                self.cmds: List[str] = []

            def poll_commands(self) -> List[str]:
                out = list(self.cmds)
                self.cmds.clear()
                return out

            def close(self) -> None:
                pass

        class FakeSound:
            def __init__(self, enabled: bool = False, volume: float = 0.35) -> None:
                self.enabled = enabled
                self.volume = volume
                self.played: List[str] = []

            def set_enabled(self, en: bool) -> None:
                self.enabled = en

            def set_volume(self, vol: float) -> None:
                self.volume = vol

            def play(self, ev: str) -> None:
                self.played.append(ev)

            def cleanup(self) -> None:
                pass

        app_bin = tmp_path / "Miku.AppImage"
        app_bin.write_bytes(b"old")
        rw_info = InstallInfo("appimage", "x86_64", app_bin, writable=True)

        monkeypatch.setattr(bqt, "detect_linux_session", lambda: SessionInfo("linux", "x11", "xfce", "xfce"))
        monkeypatch.setattr(bqt, "detect_install_mode", lambda: rw_info)
        monkeypatch.setattr(bqt, "refresh_autostart_if_enabled", lambda *_a, **_k: False)
        monkeypatch.setattr(bqt, "X11OverlayHelper", FakeX11Overlay)
        monkeypatch.setattr(bqt, "X11GlobalHotkey", FakeHotkey)
        monkeypatch.setattr(bqt, "ActiveWindowProbe", FakeWinProbe)
        monkeypatch.setattr(bqt, "MprisMusicProbe", FakeMprisProbe)
        monkeypatch.setattr(bqt, "IpcServer", FakeIpc)
        monkeypatch.setattr(bqt, "SoundEngine", FakeSound)
        monkeypatch.setattr(bqt, "save_config", lambda _c: None)

        cfg = PetConfig(scale=1.0, fps=30, auto_check_updates=False, auto_install_updates=False)
        widget = bqt.CatOverlayWidget(lib, cfg)
        hotkey_ref = widget._hotkey
        assert hotkey_ref is not None
        widget.show()

        # 1. Zero-clip canvas layout across scales 0.6..2.2 during PORTAL_ENTER & PORTAL_EXIT
        for sc in (0.6, 1.0, 1.6, 2.2):
            widget.config.scale = sc
            widget.brain.x, widget.brain.y = 960.0, 1036.0
            widget.brain.start_portal_hide("manual")
            for t in (0.12, 0.50, 0.90):
                widget.brain.state_timer = t
                snap = widget.brain._build_snapshot()
                wx, wy, ww, wh = widget._compute_canvas_layout(snap)
                cat_meta = lib.get(snap.group, snap.frame_index)
                cx0, cy0, cw, ch = widget._sprite_rect(
                    cat_meta, snap.anchor_x, snap.anchor_y, snap.facing_right, sc,
                    snap.squash_x, snap.squash_y, snap.center_anchor,
                )
                assert wx <= cx0 and cx0 + cw <= wx + ww
                assert wy <= cy0 and cy0 + ch <= wy + wh
                p_meta = lib.get("portal", snap.portal_frame)
                px0, py0, pw, ph = widget._sprite_rect(
                    p_meta, snap.portal_x, snap.portal_y, False, sc * max(0.05, snap.portal_scale),
                    center_anchor=True,
                )
                assert wx <= px0 and px0 + pw <= wx + ww
                assert wy <= py0 and py0 + ph <= wy + wh

            # Reset visible
            widget.brain.start_portal_show(target_cursor=False)
            _sim(widget.brain, 1.2)

        # Verify paintEvent renders portal & cat sprites when portal is active
        widget.config.scale = 1.0
        widget.brain.start_portal_hide("manual")
        widget._snapshot = widget.brain.step(0.4)
        widget._sync_window_position()
        qt_state["painters"].clear()
        widget.paintEvent(None)
        assert qt_state["painters"]
        ops = qt_state["painters"][-1].ops
        assert any(kind == "pixmap" and "portal_" in val[1] for kind, val in ops)
        assert any(kind == "ellipse" for kind, _ in ops)

        # 2. Hidden 220ms idle transition & IPC/hotkey unhide
        widget.config.portal_animation = False
        widget.brain.start_portal_show(target_cursor=False)
        widget._snapshot = widget.brain.step(0.033)
        widget._enter_visible_from_hidden()
        assert widget._timer.interval() == widget._normal_tick_ms()

        widget.ipc_server.cmds.append("hide")
        widget._last_ipc_poll = 0.0
        widget._on_tick()
        assert widget.brain.is_hidden is True
        assert widget._timer.interval() == 220
        assert widget.isVisible() is False
        assert widget.x11.mask_history[-1] == []

        # Unhide via hotkey while hidden restores normal FPS timer and widget visibility
        widget._hotkey.triggered = True  # type: ignore[union-attr]
        widget._on_tick()
        assert widget.brain.is_hidden is False
        assert widget._timer.interval() == widget._normal_tick_ms()
        assert widget.isVisible() is True

        # Fullscreen window probe auto-hides into 220ms idle and restores on exit
        widget.active_window_probe.wrect = WindowRect(0, 0, 1920, 1080, window_id=777, title="Game")
        widget._on_tick()
        assert widget.brain.is_hidden is True
        assert widget.brain.hidden_by_fullscreen is True
        assert widget._timer.interval() == 220
        widget.active_window_probe.wrect = WindowRect(100, 100, 800, 600, window_id=777, title="Editor")
        widget._on_tick()
        assert widget.brain.is_hidden is False
        assert widget.brain.hidden_by_fullscreen is False
        assert widget._timer.interval() == widget._normal_tick_ms()

        # IPC "settings" opens MikuSettingsDialog cleanly
        widget.ipc_server.cmds.append("settings")
        widget._last_ipc_poll = 0.0
        widget._on_tick()
        assert widget._settings_dialog is not None
        assert widget._settings_dialog.isVisible() is True

        # 3. Auto-updater check -> download -> apply -> cleanup -> Popen relaunch -> QApplication.quit
        upd_info = ReleaseUpdateInfo(
            "v1.3.0", "1.3.0", "https://ex/r", "Miku-x86_64.AppImage",
            "https://ex/Miku-x86_64.AppImage", "https://ex/SHA256SUMS.txt", True,
        )
        fake_dl = tmp_path / "dl.AppImage"
        fake_dl.write_bytes(b"new-appimage")
        popen_calls: List[Tuple[List[str], bool]] = []

        monkeypatch.setattr(bqt, "fetch_release_update_info", lambda *_a, **_k: upd_info)
        monkeypatch.setattr(bqt, "download_and_verify_update", lambda *_a, **_k: (True, fake_dl, "Verified"))
        monkeypatch.setattr(
            bqt,
            "apply_update_and_prepare_relaunch",
            lambda _p, info: (True, [str(info.install_path)], "Updated"),
        )
        monkeypatch.setattr(
            bqt.subprocess,
            "Popen",
            lambda argv, **kw: popen_calls.append((list(argv), bool(kw.get("start_new_session")))) or None,
        )

        widget.config.auto_install_updates = True
        widget._start_update_check(silent=True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not qt_state["quit_called"]:
            qt_state["drain_queued"]()
            threading.Event().wait(0.01)

        assert qt_state["quit_called"] is True
        assert popen_calls == [([str(app_bin)], True)]
        assert widget._cleaned_up is True
        assert hotkey_ref.closed is True
        assert widget._hotkey is None
        assert widget.x11.closed is True


def test_backend_wayland_gtk_portal_draw_damage_hidden_idle_and_relaunch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gtk_mods, gtk_state = _make_fake_gtk_and_cairo()
    with _TempModuleScope(
        ("cat_pet.backend_wayland_gtk", "cat_pet.ui_settings_gtk"),
        gtk_mods,
    ):
        bw = importlib.import_module("cat_pet.backend_wayland_gtk")
        lib = SpriteLibrary(PROJECT_ROOT / "assets")

        class FakeCursorProbe:
            def __init__(self, _comp: str) -> None:
                self.pos: Optional[Tuple[int, int]] = (640, 480)

            def query(self) -> Optional[Tuple[int, int]]:
                return self.pos

        class FakeWinProbe:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                self.wrect: Optional[WindowRect] = None

            def set_self_window_id(self, _wid: int) -> None:
                pass

            def query(self) -> Optional[WindowRect]:
                return self.wrect

            def close(self) -> None:
                pass

        class FakeMprisProbe:
            def __init__(self) -> None:
                self.queries = 0

            def query(self) -> Tuple[bool, str]:
                self.queries += 1
                return (False, "")

            def close(self) -> None:
                pass

        class FakeIpc:
            available = True

            def __init__(self) -> None:
                self.cmds: List[str] = []

            def poll_commands(self) -> List[str]:
                out = list(self.cmds)
                self.cmds.clear()
                return out

            def close(self) -> None:
                pass

        class FakeSound:
            def __init__(self, enabled: bool = False, volume: float = 0.35) -> None:
                self.enabled = enabled
                self.volume = volume

            def set_enabled(self, en: bool) -> None:
                self.enabled = en

            def set_volume(self, vol: float) -> None:
                self.volume = vol

            def play(self, _ev: str) -> None:
                pass

            def cleanup(self) -> None:
                pass

        app_bin = tmp_path / "Miku.AppImage"
        app_bin.write_bytes(b"old")
        rw_info = InstallInfo("appimage", "x86_64", app_bin, writable=True)

        monkeypatch.setattr(bw, "detect_linux_session", lambda: SessionInfo("linux", "wayland", "gnome", "gnome"))
        monkeypatch.setattr(bw, "detect_install_mode", lambda: rw_info)
        monkeypatch.setattr(bw, "refresh_autostart_if_enabled", lambda *_a, **_k: False)
        monkeypatch.setattr(bw, "is_gnome_extension_active", lambda timeout=0.3: True)
        monkeypatch.setattr(bw, "WaylandCursorProbe", FakeCursorProbe)
        monkeypatch.setattr(bw, "ActiveWindowProbe", FakeWinProbe)
        monkeypatch.setattr(bw, "MprisMusicProbe", FakeMprisProbe)
        monkeypatch.setattr(bw, "IpcServer", FakeIpc)
        monkeypatch.setattr(bw, "SoundEngine", FakeSound)
        monkeypatch.setattr(bw, "save_config", lambda _c: None)

        cfg = PetConfig(scale=1.0, fps=30, auto_check_updates=False, auto_install_updates=False)
        overlay = bw.WaylandCatOverlay(lib, cfg)

        # Drain background GNOME extension probe via GLib.idle_add
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and overlay._gnome_ext_active is None:
            gtk_state["drain_idle"]()
            threading.Event().wait(0.01)
        assert overlay._gnome_ext_active is True

        # 1. Portal draw & partial damage rect tracking
        overlay.brain.start_portal_hide("manual")
        overlay._snapshot = overlay.brain.step(0.4)
        p_rect = overlay._portal_rect_for_snapshot(overlay._snapshot)
        assert p_rect is not None
        d_rect = overlay._dirty_rect_for_snapshot(overlay._snapshot, portal_rect=p_rect)
        assert d_rect[0] <= p_rect[0] and d_rect[1] <= p_rect[1]
        assert d_rect[0] + d_rect[2] >= p_rect[0] + p_rect[2]
        assert d_rect[1] + d_rect[3] >= p_rect[1] + p_rect[3]

        gtk_state["draw_areas"].clear()
        overlay._schedule_redraw()
        assert overlay._last_portal_rect == p_rect
        assert isinstance(gtk_state["draw_areas"][-1], tuple)

        gtk_state["cairo_ops"].clear()
        overlay._on_draw(overlay, gtk_mods["cairo"].Context())
        assert any(op == "surface" and "portal_" in val for op, val in gtk_state["cairo_ops"])
        assert any(op == "paint_with_alpha" and "portal_" in val[0] for op, val in gtk_state["cairo_ops"])

        # 2. Hidden 220ms idle & zero ghost portal damage + IPC show restore
        overlay.config.portal_animation = False
        overlay.brain.start_portal_show(target_cursor=False)
        overlay._snapshot = overlay.brain.step(0.033)
        overlay._on_tick()

        overlay.ipc_server.cmds.append("hide")
        gtk_state["timeout_calls"].clear()
        gtk_state["input_regions"].clear()
        overlay._on_tick()
        assert overlay.brain.is_hidden is True
        assert overlay._tick_interval_ms == 220
        assert any(ms == 220 for _sid, ms, _fn in gtk_state["timeout_calls"])
        assert overlay._last_portal_rect is None
        assert gtk_state["input_regions"][-1] == []

        # While hidden, MPRIS is skipped
        mpris_before = overlay.mpris_probe.queries
        overlay._on_tick()
        assert overlay.mpris_probe.queries == mpris_before

        # Hidden draw returns False cleanly without painting sprites
        gtk_state["cairo_ops"].clear()
        assert overlay._on_draw(overlay, gtk_mods["cairo"].Context()) is False
        assert not any(op == "surface" for op, _ in gtk_state["cairo_ops"])

        # Unhide via IPC "show" -> restores active tick interval & schedules redraw
        overlay.ipc_server.cmds.append("show")
        gtk_state["timeout_calls"].clear()
        overlay._on_tick()
        assert overlay.brain.is_hidden is False
        assert overlay._tick_interval_ms == overlay._active_tick_ms()
        assert any(ms == overlay._active_tick_ms() for _sid, ms, _fn in gtk_state["timeout_calls"])

        # Fullscreen window probe auto-hides into 220ms idle and restores on exit
        overlay.active_window_probe.wrect = WindowRect(0, 0, 1920, 1080, window_id=888, title="Game")
        overlay._on_tick()
        assert overlay.brain.is_hidden is True
        assert overlay.brain.hidden_by_fullscreen is True
        assert overlay._tick_interval_ms == 220
        overlay.active_window_probe.wrect = WindowRect(100, 100, 800, 600, window_id=888, title="Editor")
        overlay._on_tick()
        assert overlay.brain.is_hidden is False
        assert overlay.brain.hidden_by_fullscreen is False
        assert overlay._tick_interval_ms == overlay._active_tick_ms()

        # IPC "settings" opens MikuSettingsWindow cleanly
        overlay.ipc_server.cmds.append("settings")
        overlay._on_tick()
        assert overlay._settings_win is not None
        assert overlay._settings_win.get_visible() is True

        # 3. Auto-updater via GLib.idle_add -> apply -> _teardown_and_relaunch -> Popen + Gtk.main_quit
        upd_info = ReleaseUpdateInfo(
            "v1.3.0", "1.3.0", "https://ex/r", "Miku-x86_64.AppImage",
            "https://ex/Miku-x86_64.AppImage", "https://ex/SHA256SUMS.txt", True,
        )
        fake_dl = tmp_path / "dl.AppImage"
        fake_dl.write_bytes(b"new-appimage")
        popen_calls: List[Tuple[List[str], bool]] = []

        monkeypatch.setattr(bw, "fetch_release_update_info", lambda *_a, **_k: upd_info)
        monkeypatch.setattr(bw, "download_and_verify_update", lambda *_a, **_k: (True, fake_dl, "Verified"))
        monkeypatch.setattr(
            bw,
            "apply_update_and_prepare_relaunch",
            lambda _p, info: (True, [str(info.install_path)], "Updated"),
        )
        monkeypatch.setattr(
            bw.subprocess,
            "Popen",
            lambda argv, **kw: popen_calls.append((list(argv), bool(kw.get("start_new_session")))) or None,
        )

        overlay.config.auto_install_updates = True
        overlay._start_update_check(manual=False)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not gtk_state["quit_called"]:
            gtk_state["drain_idle"]()
            threading.Event().wait(0.01)

        assert gtk_state["quit_called"] is True
        assert popen_calls == [([str(app_bin)], True)]
        assert overlay._cleaned_up is True


def test_brain_double_click_9th_pet_milestone_and_sound_player_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, 1038)
    cfg = PetConfig(pet_name="Miku", total_pets=8)
    brain = CatBrain(bounds=bounds, config=cfg, rng=random.Random(9))
    brain.on_double_click()
    assert brain.config.total_pets == 9
    assert brain.state == CatState.REACT_MIKU
    assert brain.speech_text == "Miku~ ♪"
    assert brain._build_snapshot(consume_sounds=True).sound_events == ["miku39"]

    # SoundEngine caches resolved audio player per (shutil.which, PATH) and retries on OSError
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(sound.platform, "system", lambda: "Linux")

    which_calls = {"n": 0}

    def fake_which_pw(name: str) -> Optional[str]:
        which_calls["n"] += 1
        return "/usr/bin/pw-play" if name == "pw-play" else None

    monkeypatch.setattr(sound.shutil, "which", fake_which_pw)

    t = {"now": 100.0}
    monkeypatch.setattr(sound.time, "monotonic", lambda: t["now"])

    class _FakeProc:
        def poll(self) -> Optional[int]:
            return 0

        def terminate(self) -> None:
            pass

        def wait(self, timeout: Optional[float] = None) -> int:
            return 0

    spawned: List[List[str]] = []

    def fake_popen(argv: List[str], **_kw: Any) -> _FakeProc:
        spawned.append(list(argv))
        return _FakeProc()

    monkeypatch.setattr(sound.subprocess, "Popen", fake_popen)

    eng = SoundEngine(enabled=True, volume=0.40)
    eng.play("meow")
    t["now"] += 1.0
    eng.play("purr")
    t["now"] += 1.0
    eng.play("chirp")
    assert len(spawned) == 3
    assert which_calls["n"] == 1  # resolved once, cached across consecutive plays

    # PATH update invalidates cached player
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin")
    t["now"] += 1.0
    eng.play("meow")
    assert which_calls["n"] == 2

    # OSError from Popen clears cache without propagating
    monkeypatch.setattr(sound.subprocess, "Popen", lambda *_a, **_k: (_ for _ in ()).throw(OSError("gone")))
    t["now"] += 1.0
    eng.play("boing")
    assert eng._cached_player_key is None
    eng.cleanup()


def test_platform_clean_relaunch_env_strips_bundle_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/lib:/usr/local/lib")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI10/lib:/usr/lib")
    monkeypatch.setattr(sys, "_MEIPASS", "/tmp/_MEI10", raising=False)
    monkeypatch.setenv("_MEIPASS2", "/tmp/_MEI10")
    monkeypatch.setenv("APPDIR", "/tmp/.mount_Miku1")
    monkeypatch.setenv("QT_PLUGIN_PATH", "/tmp/_MEI10/plugins:/usr/lib/qt6/plugins:/tmp/_MEI100")
    monkeypatch.setenv("QT_QPA_PLATFORM_PLUGIN_PATH", "/tmp/_MEI10/platforms")
    monkeypatch.setenv("QML2_IMPORT_PATH", "/tmp/_MEI10/qml")
    monkeypatch.setenv("PYTHONHOME", "/tmp/_MEI10")
    monkeypatch.setenv("PYTHONPATH", "/tmp/.mount_Miku1/usr/lib/python:/opt/app")
    monkeypatch.setenv("GI_TYPELIB_PATH", "/tmp/.mount_Miku1/usr/lib/girepository:/usr/lib/girepository")

    env = clean_relaunch_env()
    assert env["LD_LIBRARY_PATH"] == "/usr/lib:/usr/local/lib"
    for removed in ("_MEIPASS", "_MEIPASS2", "APPDIR", "QT_QPA_PLATFORM_PLUGIN_PATH", "QML2_IMPORT_PATH", "PYTHONHOME"):
        assert removed not in env
    # Verify non-bundle sibling prefixes (/tmp/_MEI100) are NOT false-positive matched
    assert env["QT_PLUGIN_PATH"] == "/usr/lib/qt6/plugins:/tmp/_MEI100"
    assert env["PYTHONPATH"] == "/opt/app"
    assert env["GI_TYPELIB_PATH"] == "/usr/lib/girepository"


def test_backends_lazy_sprites_head_tracking_fps_speech_clamp_and_cached_autostart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    main_thread = threading.current_thread()

    # Shared lightweight stubs matching backend probe contracts
    class _WinProbe:
        available = True

        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def set_self_window_id(self, _wid: int) -> None:
            pass

        def query(self) -> Optional[WindowRect]:
            return None

        def close(self) -> None:
            pass

    class _MprisProbe:
        available = False

        def query(self) -> Tuple[bool, str]:
            return (False, "")

        def close(self) -> None:
            pass

    class _Ipc:
        available = True

        def poll_commands(self) -> List[str]:
            return []

        def close(self) -> None:
            pass

    class _Sound:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def set_enabled(self, _en: bool) -> None:
            pass

        def set_volume(self, _vol: float) -> None:
            pass

        def play(self, _ev: str) -> None:
            pass

        def cleanup(self) -> None:
            pass

    # --- 1. Qt backend: lazy pixmaps, non-throttled head tracking, worker-thread update apply ---
    qt_mods, qt_state = _make_fake_qt6("PySide6")
    qt_mods["PyQt6"] = None  # type: ignore[assignment]
    with _TempModuleScope(("cat_pet.backend_qt", "cat_pet.ui_settings_qt", "PyQt6"), qt_mods):
        bqt = importlib.import_module("cat_pet.backend_qt")

        class _X11Overlay:
            available = True

            def apply_overlay_hints(self, _wid: int) -> None:
                pass

            def set_input_rects(self, _wid: int, _rects: List[Tuple[int, int, int, int]]) -> None:
                pass

            def close(self) -> None:
                pass

        class _Hotkey:
            def __init__(self, spec: str) -> None:
                self.bound = True
                self.spec = spec
                self.last_error = ""

            def poll_triggered(self) -> bool:
                return False

            def close(self) -> None:
                pass

        app_bin = tmp_path / "MikuQt"
        app_bin.write_bytes(b"old")
        rw_info = InstallInfo("tarball", "x86_64", app_bin, writable=True)

        monkeypatch.setattr(bqt, "detect_linux_session", lambda: SessionInfo("linux", "x11", "xfce", "xfce"))
        monkeypatch.setattr(bqt, "detect_install_mode", lambda: rw_info)
        monkeypatch.setattr(bqt, "refresh_autostart_if_enabled", lambda *_a, **_k: False)
        monkeypatch.setattr(bqt, "X11OverlayHelper", _X11Overlay)
        monkeypatch.setattr(bqt, "X11GlobalHotkey", _Hotkey)
        monkeypatch.setattr(bqt, "ActiveWindowProbe", _WinProbe)
        monkeypatch.setattr(bqt, "MprisMusicProbe", _MprisProbe)
        monkeypatch.setattr(bqt, "IpcServer", _Ipc)
        monkeypatch.setattr(bqt, "SoundEngine", _Sound)
        monkeypatch.setattr(bqt, "save_config", lambda _c: None)

        cfg = PetConfig(scale=1.0, fps=30, head_tracking=True, auto_check_updates=False)
        widget = bqt.CatOverlayWidget(lib, cfg)
        assert len(widget._pixmaps) <= 2

        # Portal draw decodes portal frame lazily without storing a mirrored portal variant
        widget.brain.start_portal_hide("manual")
        for _ in range(8):
            widget._snapshot = widget.brain.step(0.05)
        widget.paintEvent(object())
        assert ("portal", widget._snapshot.portal_frame, False) in widget._pixmaps
        assert all(not (grp == "portal" and flipped) for grp, _idx, flipped in widget._pixmaps)

        # Back in SIT_IDLE with head_tracking=True: consecutive head turns never skip a tick
        widget.brain._is_hidden = False
        widget.brain.state = CatState.SIT_IDLE
        widget.brain.state_duration = 10.0
        widget.brain.state_timer = 0.0
        widget.brain.x = 500.0
        widget._idle_tick_toggle = False
        widget._last_tick = time.monotonic() - 0.033

        sigs: List[Optional[Tuple[object, ...]]] = []
        for cx in (720, 260, 720, 260):
            qt_state["cursor_pos"] = (cx, 800)
            widget._on_tick()
            sigs.append(widget._last_render_sig)
        assert len(set(sigs)) >= 2
        assert sigs[0] != sigs[1] and sigs[1] != sigs[2] and sigs[2] != sigs[3]

        # Worker applies tarball extraction off the Qt UI thread before signaling completion
        apply_on_main_thread: List[bool] = []
        upd_info = ReleaseUpdateInfo(
            "v1.3.0", "1.3.0", "https://ex/r", "miku-linux-x86_64.tar.gz",
            "https://ex/miku.tar.gz", "https://ex/SHA256SUMS.txt", True,
        )
        fake_tar = tmp_path / "dl.tar.gz"
        fake_tar.write_bytes(b"tar")
        monkeypatch.setattr(bqt, "download_and_verify_update", lambda *_a, **_k: (True, fake_tar, "Verified"))
        monkeypatch.setattr(
            bqt,
            "apply_update_and_prepare_relaunch",
            lambda _p, info: apply_on_main_thread.append(threading.current_thread() is main_thread)
            or (True, [str(info.install_path)], "Applied"),
        )
        monkeypatch.setattr(bqt.subprocess, "Popen", lambda *_a, **_k: None)
        widget._latest_update_info = upd_info
        widget._start_update_install(silent=True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not qt_state["quit_called"]:
            qt_state["drain_queued"]()
            threading.Event().wait(0.01)
        assert apply_on_main_thread == [False]
        assert qt_state["quit_called"] is True

    # --- 2. Wayland GTK backend: lazy surfaces, cached autostart, edge speech clamp ---
    gtk_mods, gtk_state = _make_fake_gtk_and_cairo()
    with _TempModuleScope(("cat_pet.backend_wayland_gtk", "cat_pet.ui_settings_gtk"), gtk_mods):
        bw = importlib.import_module("cat_pet.backend_wayland_gtk")

        class _CursorProbe:
            def __init__(self, _comp: str) -> None:
                self.pos: Optional[Tuple[int, int]] = (720, 800)

            def query(self) -> Optional[Tuple[int, int]]:
                return self.pos

        autostart_checks = {"n": 0}

        def fake_is_autostart() -> bool:
            autostart_checks["n"] += 1
            return False

        monkeypatch.setattr(bw, "detect_linux_session", lambda: SessionInfo("linux", "wayland", "gnome", "gnome"))
        monkeypatch.setattr(bw, "detect_install_mode", lambda: InstallInfo("source", "x86_64", Path("/tmp"), False))
        monkeypatch.setattr(bw, "refresh_autostart_if_enabled", lambda *_a, **_k: False)
        monkeypatch.setattr(bw, "is_autostart_enabled", fake_is_autostart)
        monkeypatch.setattr(bw, "set_autostart", lambda *_a, **_k: True)
        monkeypatch.setattr(bw, "is_gnome_extension_active", lambda timeout=0.3: True)
        monkeypatch.setattr(bw, "WaylandCursorProbe", _CursorProbe)
        monkeypatch.setattr(bw, "ActiveWindowProbe", _WinProbe)
        monkeypatch.setattr(bw, "MprisMusicProbe", _MprisProbe)
        monkeypatch.setattr(bw, "IpcServer", _Ipc)
        monkeypatch.setattr(bw, "SoundEngine", _Sound)
        monkeypatch.setattr(bw, "save_config", lambda _c: None)

        cfg = PetConfig(scale=1.0, fps=30, head_tracking=True, auto_check_updates=False)
        overlay = bw.WaylandCatOverlay(lib, cfg)
        assert len(overlay._surfaces) <= 2

        init_checks = autostart_checks["n"]
        assert init_checks == 1

        # Simulate repeated 1 Hz tray menu signature refreshes while ticking: zero extra disk hits
        overlay._tray_menu = gtk_mods["gi.repository.Gtk"].Menu()
        for _ in range(5):
            overlay._last_tray_refresh = 0.0
            overlay._tray_signature()
            overlay._on_tick()
        assert autostart_checks["n"] == init_checks

        # Toggling autostart refreshes cached state once cleanly
        overlay._set_autostart_enabled(True)
        assert autostart_checks["n"] == init_checks + 1

        # Wayland SIT_IDLE cursor head-tracking never skips consecutive cursor-turn ticks
        overlay.brain._is_hidden = False
        overlay.brain.state = CatState.SIT_IDLE
        overlay.brain.state_duration = 10.0
        overlay.brain.state_timer = 0.0
        overlay.brain.x = 500.0
        overlay._idle_tick_toggle = False
        wl_sigs: List[Optional[Tuple[object, ...]]] = []
        for cx in (720, 260, 720, 260):
            overlay.cursor_probe.pos = (cx, 800)  # type: ignore[union-attr]
            overlay._on_tick()
            wl_sigs.append(overlay._last_render_sig)
        assert wl_sigs[0] != wl_sigs[1] and wl_sigs[1] != wl_sigs[2] and wl_sigs[2] != wl_sigs[3]

        # Speech pill clamping at both left (x=4) and right (x=1916) monitor edges
        for edge_x in (4.0, 1916.0):
            overlay.brain.x = edge_x
            overlay.brain._set_speech("Miku! 39 ♪", 2.0)
            overlay.brain.speech_timer = 0.6
            overlay._snapshot = overlay.brain._build_snapshot()
            gtk_state["cairo_ops"].clear()
            overlay._on_draw(overlay, gtk_mods["cairo"].Context())
            pill_arcs = [args for op, args in gtk_state["cairo_ops"] if op == "arc" and args[2] > 2.0]
            assert pill_arcs
            for cx, _cy, r, _a0, _a1 in pill_arcs:
                assert cx - r >= 4.0 - 1e-6
                assert cx + r <= 1920.0 - 4.0 + 1e-6
            dirty = overlay._dirty_rect_for_snapshot(overlay._snapshot)
            assert 0 <= dirty[0] and dirty[0] + dirty[2] <= 1920

        overlay.destroy()


def test_cleanup_user_data_removes_config_autostart_desktop_and_gnome_shortcut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg" / "linux-cat-pet"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "config.json"
    cfg_file.write_text('{"pet_name": "Miku"}', encoding="utf-8")

    unrelated_cfg = tmp_path / "cfg" / "other.txt"
    unrelated_cfg.write_text("keep me", encoding="utf-8")

    auto_dir = tmp_path / "cfg" / "autostart"
    auto_dir.mkdir(parents=True)
    auto_main = auto_dir / "miku.desktop"
    auto_legacy = auto_dir / "linux-cat-pet.desktop"
    auto_main.write_text("[Desktop Entry]\nName=Miku\n", encoding="utf-8")
    auto_legacy.write_text("[Desktop Entry]\nName=Cat\n", encoding="utf-8")

    data_home = tmp_path / "share"
    apps_dir = data_home / "applications"
    apps_dir.mkdir(parents=True)
    app_desktop = apps_dir / "linux-cat-pet.desktop"
    app_desktop.write_text("[Desktop Entry]\nExec=/tmp/Miku\n", encoding="utf-8")

    # Stub GNOME gsettings custom-keybindings containing Miku + another user shortcut
    gsettings_calls: List[List[str]] = []
    monkeypatch.setattr(
        platform_linux,
        "detect_linux_session",
        lambda: SessionInfo("linux", "wayland", "gnome", "gnome"),
    )
    monkeypatch.setattr(platform_linux.shutil, "which", lambda b: "/usr/bin/gsettings" if b == "gsettings" else None)

    def fake_run_short(args: List[str], **_kw: Any) -> Optional[str]:
        gsettings_calls.append(list(args))
        if args[:2] == ["/usr/bin/gsettings", "get"]:
            return (
                "['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/', "
                "'/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/miku-toggle/']"
            )
        return ""

    monkeypatch.setattr(platform_linux, "_run_short_subprocess", fake_run_short)

    report = cleanup_user_data(
        config_path=cfg_file,
        autostart_path=auto_main,
        data_home=data_home,
        remove_gnome_shortcut=True,
    )
    assert report.ok is True
    assert report.removed_gnome_shortcut is True
    assert not cfg_file.exists()
    assert not cfg_dir.exists()
    assert not auto_main.exists()
    assert not auto_legacy.exists()
    assert not app_desktop.exists()
    assert unrelated_cfg.is_file()
    set_calls = [c for c in gsettings_calls if c[1] == "set" and c[3] == "custom-keybindings"]
    assert set_calls == [[
        "/usr/bin/gsettings",
        "set",
        "org.gnome.settings-daemon.plugins.media-keys",
        "custom-keybindings",
        "['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/']",
    ]]
    assert "config.json" in format_cleanup_summary(report)

    # Idempotent when already clean
    second = cleanup_user_data(
        config_path=cfg_file,
        autostart_path=auto_main,
        data_home=data_home,
        remove_gnome_shortcut=False,
    )
    assert second.ok is True
    assert second.removed_paths == ()
    assert "Already clean" in format_cleanup_summary(second)

    # Non-empty config dir keeps extra user files intact while still deleting config.json
    cfg_dir.mkdir(parents=True)
    cfg_file.write_text("{}", encoding="utf-8")
    extra_user_file = cfg_dir / "notes.txt"
    extra_user_file.write_text("do not delete", encoding="utf-8")
    partial_report = cleanup_user_data(
        config_path=cfg_file,
        autostart_path=auto_main,
        data_home=data_home,
        remove_gnome_shortcut=False,
    )
    assert partial_report.ok is True
    assert not cfg_file.exists()
    assert extra_user_file.is_file()


@pytest.mark.parametrize("binding_name", ["PySide6", "PyQt6"])
def test_ui_settings_qt_reset_and_cleanup_inline_confirm_and_quit(
    binding_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "PyQt6" if binding_name == "PySide6" else "PySide6"
    qt_mods, _ = _make_fake_qt6(binding_name)
    qt_mods[other] = None  # type: ignore[assignment]
    qt_mods[f"{other}.QtCore"] = None  # type: ignore[assignment]
    qt_mods[f"{other}.QtGui"] = None  # type: ignore[assignment]
    qt_mods[f"{other}.QtWidgets"] = None  # type: ignore[assignment]

    with _TempModuleScope(("cat_pet.ui_settings_qt", other), qt_mods):
        ui_qt = importlib.import_module("cat_pet.ui_settings_qt")
        monkeypatch.setattr(ui_qt, "detect_linux_session", lambda: SessionInfo("linux", "x11", "xfce", "xfce"))

        events: List[str] = []
        dlg = ui_qt.MikuSettingsDialog(
            PetConfig(pet_name="Custom", scale=1.6, total_pets=15),
            on_config_changed=lambda *_a: None,
            on_toggle_autostart=lambda _b: True,
            on_test_sound=lambda _e: None,
            on_rebind_hotkey=lambda sp: (True, sp),
            on_setup_wayland_hotkey=lambda sp: (True, sp),
            on_check_updates=lambda: None,
            on_install_update=lambda: None,
            on_reset_defaults=lambda: events.append("reset") or (True, "Reset done"),
            on_cleanup_data=lambda: events.append("cleanup") or (True, "Cleanup done"),
            on_quit_app=lambda: events.append("quit"),
        )
        assert dlg._confirm_box.isVisible() is False
        assert dlg._quit_after_cleanup_btn.isVisible() is False

        # Cancel inline confirm does not run action
        dlg._reset_defaults_btn.click()
        assert dlg._confirm_box.isVisible() is True
        assert dlg._confirm_box.objectName() == "ConfirmBox"
        assert dlg._confirm_reset_btn.isVisible() is True
        assert dlg._confirm_cleanup_btn.isVisible() is False
        dlg._confirm_cancel_btn.click()
        assert dlg._confirm_box.isVisible() is False
        assert events == []

        # Confirm Reset runs on_reset_defaults and shows status without Quit button
        dlg._reset_defaults_btn.click()
        dlg._confirm_reset_btn.click()
        assert events == ["reset"]
        assert dlg._maintenance_status_label.text() == "Reset done"
        assert dlg._quit_after_cleanup_btn.isVisible() is False

        # Confirm Cleanup runs on_cleanup_data and reveals Quit Miku button
        dlg._cleanup_data_btn.click()
        assert dlg._confirm_box.objectName() == "ConfirmBoxDanger"
        assert dlg._confirm_cleanup_btn.isVisible() is True
        assert dlg._confirm_reset_btn.isVisible() is False
        dlg._confirm_cleanup_btn.click()
        assert events == ["reset", "cleanup"]
        assert dlg._maintenance_status_label.text() == "Cleanup done"
        assert dlg._quit_after_cleanup_btn.isVisible() is True
        dlg._quit_after_cleanup_btn.click()
        assert events == ["reset", "cleanup", "quit"]


def test_ui_settings_gtk_reset_and_cleanup_inline_confirm_and_quit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gtk_mods, _ = _make_fake_gtk_and_cairo()
    with _TempModuleScope(("cat_pet.ui_settings_gtk",), gtk_mods):
        ui_gtk = importlib.import_module("cat_pet.ui_settings_gtk")
        monkeypatch.setattr(ui_gtk, "detect_linux_session", lambda: SessionInfo("linux", "wayland", "gnome", "gnome"))

        events: List[str] = []
        win = ui_gtk.MikuSettingsWindow(
            PetConfig(pet_name="CustomGtk", scale=1.4),
            on_config_changed=lambda *_a: None,
            on_toggle_autostart=lambda _b: True,
            on_test_sound=lambda _e: None,
            on_rebind_hotkey=lambda sp: (True, sp),
            on_setup_wayland_hotkey=lambda sp: (True, sp),
            on_check_updates=lambda: None,
            on_install_update=lambda: None,
            on_reset_defaults=lambda: events.append("reset") or (True, "GTK reset ok"),
            on_cleanup_data=lambda: events.append("cleanup") or (True, "GTK cleanup ok"),
            on_quit_app=lambda: events.append("quit"),
        )
        assert win._confirm_box.get_visible() is False
        assert win._quit_after_cleanup_btn.get_visible() is False

        win._reset_defaults_btn.click()
        assert win._confirm_box.get_visible() is True
        assert "miku-confirm-danger" not in win._confirm_box.get_style_context().classes
        assert win._confirm_reset_btn.get_visible() is True
        assert win._confirm_cleanup_btn.get_visible() is False
        win._confirm_cancel_btn.click()
        assert events == []

        win._reset_defaults_btn.click()
        win._confirm_reset_btn.click()
        assert events == ["reset"]
        assert win._maintenance_status_label.get_text() == "GTK reset ok"
        assert win._quit_after_cleanup_btn.get_visible() is False

        win._cleanup_data_btn.click()
        assert "miku-confirm-danger" in win._confirm_box.get_style_context().classes
        assert win._confirm_cleanup_btn.get_visible() is True
        assert win._confirm_reset_btn.get_visible() is False
        win._confirm_cleanup_btn.click()
        assert events == ["reset", "cleanup"]
        assert win._quit_after_cleanup_btn.get_visible() is True
        win._quit_after_cleanup_btn.click()
        assert events == ["reset", "cleanup", "quit"]
        win.destroy()


def test_backends_reset_defaults_and_cleanup_suppresses_config_resave_on_quit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    xdg_cfg = tmp_path / "xdg_config"
    xdg_data = tmp_path / "xdg_data"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_cfg))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))

    class _WinProbe:
        available = False

        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def set_self_window_id(self, _wid: int) -> None:
            pass

        def query(self) -> Optional[WindowRect]:
            return None

        def close(self) -> None:
            pass

    class _MprisProbe:
        available = False

        def query(self) -> Tuple[bool, str]:
            return (False, "")

        def close(self) -> None:
            pass

    class _Ipc:
        available = False

        def poll_commands(self) -> List[str]:
            return []

        def close(self) -> None:
            pass

    class _Sound:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def set_enabled(self, _en: bool) -> None:
            pass

        def set_volume(self, _vol: float) -> None:
            pass

        def play(self, _ev: str) -> None:
            pass

        def cleanup(self) -> None:
            pass

    # --- 1. Qt backend reset defaults + cleanup ---
    qt_mods, _ = _make_fake_qt6("PySide6")
    qt_mods["PyQt6"] = None  # type: ignore[assignment]
    with _TempModuleScope(("cat_pet.backend_qt", "cat_pet.ui_settings_qt", "PyQt6"), qt_mods):
        bqt = importlib.import_module("cat_pet.backend_qt")

        class _X11:
            available = False

            def close(self) -> None:
                pass

        class _Hotkey:
            def __init__(self, spec: str) -> None:
                self.bound = True
                self.spec = spec
                self.last_error = ""

            def rebind(self, spec: str) -> Tuple[bool, str]:
                self.spec = spec
                return True, f"Bound {spec}"

            def poll_triggered(self) -> bool:
                return False

            def close(self) -> None:
                pass

        monkeypatch.setattr(bqt, "detect_linux_session", lambda: SessionInfo("linux", "x11", "xfce", "xfce"))
        monkeypatch.setattr(bqt, "detect_install_mode", lambda: InstallInfo("source", "x86_64", tmp_path, False))
        monkeypatch.setattr(bqt, "X11OverlayHelper", _X11)
        monkeypatch.setattr(bqt, "X11GlobalHotkey", _Hotkey)
        monkeypatch.setattr(bqt, "ActiveWindowProbe", _WinProbe)
        monkeypatch.setattr(bqt, "MprisMusicProbe", _MprisProbe)
        monkeypatch.setattr(bqt, "IpcServer", _Ipc)
        monkeypatch.setattr(bqt, "SoundEngine", _Sound)

        cfg = PetConfig(pet_name="CustomQt", scale=1.8, fps=55, total_pets=12, hide_hotkey="Super+M")
        widget = bqt.CatOverlayWidget(lib, cfg)
        widget._on_settings_toggle_autostart(True)
        assert (xdg_cfg / "autostart" / "miku.desktop").is_file()

        ok_r, _ = widget._on_settings_reset_defaults()
        assert ok_r is True
        assert widget.config.pet_name == "Miku"
        assert widget.config.scale == 1.0
        assert widget.config.fps == 30
        assert widget.config.total_pets == 0
        assert widget.config.hide_hotkey == "Ctrl+Alt+M"
        assert (xdg_cfg / "linux-cat-pet" / "config.json").is_file()

        ok_c, _ = widget._on_settings_cleanup_data()
        assert ok_c is True
        assert not (xdg_cfg / "linux-cat-pet").exists()
        assert not (xdg_cfg / "autostart" / "miku.desktop").exists()

        # Petting then quitting must NOT recreate config.json once purged
        widget.brain.on_click()
        widget._quit_app()
        assert not (xdg_cfg / "linux-cat-pet").exists()

    # --- 2. Wayland GTK backend reset defaults + cleanup ---
    gtk_mods, _ = _make_fake_gtk_and_cairo()
    with _TempModuleScope(("cat_pet.backend_wayland_gtk", "cat_pet.ui_settings_gtk"), gtk_mods):
        bw = importlib.import_module("cat_pet.backend_wayland_gtk")

        class _CursorProbe:
            def __init__(self, _c: str) -> None:
                pass

            def query(self) -> Optional[Tuple[int, int]]:
                return None

        monkeypatch.setattr(bw, "detect_linux_session", lambda: SessionInfo("linux", "wayland", "sway", "sway"))
        monkeypatch.setattr(bw, "detect_install_mode", lambda: InstallInfo("source", "x86_64", tmp_path, False))
        monkeypatch.setattr(bw, "WaylandCursorProbe", _CursorProbe)
        monkeypatch.setattr(bw, "ActiveWindowProbe", _WinProbe)
        monkeypatch.setattr(bw, "MprisMusicProbe", _MprisProbe)
        monkeypatch.setattr(bw, "IpcServer", _Ipc)
        monkeypatch.setattr(bw, "SoundEngine", _Sound)

        cfg_gtk = PetConfig(pet_name="CustomWl", scale=1.7, fps=50, total_pets=19, hide_hotkey="Super+K")
        overlay = bw.WaylandCatOverlay(lib, cfg_gtk)
        overlay._on_settings_toggle_autostart(True)
        assert overlay._autostart_enabled_cached is True
        assert (xdg_cfg / "autostart" / "miku.desktop").is_file()

        ok_r, _ = overlay._on_settings_reset_defaults()
        assert ok_r is True
        assert overlay.config.pet_name == "Miku"
        assert overlay.config.scale == 1.0
        assert overlay.config.fps == 30
        assert overlay.config.total_pets == 0
        assert overlay.config.hide_hotkey == "Ctrl+Alt+M"
        assert (xdg_cfg / "linux-cat-pet" / "config.json").is_file()

        ok_c, _ = overlay._on_settings_cleanup_data()
        assert ok_c is True
        assert overlay._autostart_enabled_cached is False
        assert not (xdg_cfg / "linux-cat-pet").exists()
        assert not (xdg_cfg / "autostart" / "miku.desktop").exists()

        overlay.brain.on_click()
        overlay._quit_app()
        assert not (xdg_cfg / "linux-cat-pet").exists()
