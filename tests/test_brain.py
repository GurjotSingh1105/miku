"""Tests for CatBrain physics, smooth transitions, taskbar sleep, cursor chase, and clicks."""

from __future__ import annotations

import random
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from cat_pet.brain import CatBrain, CatState, ScreenBounds
from cat_pet.config import PetConfig
from cat_pet.main import choose_backend, parse_args
from cat_pet.platform_linux import compute_screen_bounds
from cat_pet.sprites import SpriteLibrary


def _sim(brain: CatBrain, seconds: float, fps: int = 30):
    dt = 1.0 / fps
    snaps = []
    for _ in range(int(round(seconds * fps))):
        snaps.append(brain.step(dt))
    return snaps


def test_taskbar_bounds_detection() -> None:
    # Bottom taskbar 44px tall on 1920x1080
    b1 = compute_screen_bounds((0, 0, 1920, 1080), (0, 0, 1920, 1036), taskbar_offset_px=3)
    assert b1.taskbar_y == 1039
    assert b1.top_panel_y is None

    # Top panel (GNOME/Waybar) 32px tall
    b2 = compute_screen_bounds((0, 0, 1920, 1080), (0, 32, 1920, 1048), taskbar_offset_px=3)
    assert b2.taskbar_y == 1078
    assert b2.top_panel_y == 35

    # Auto-hide / zero struts
    b3 = compute_screen_bounds((0, 0, 1920, 1080), (0, 0, 1920, 1080), taskbar_offset_px=3)
    assert b3.taskbar_y == 1076


def test_jump_arc_lands_on_taskbar() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore")
    brain = CatBrain(bounds, cfg, rng=random.Random(42))
    brain.x, brain.y = 400.0, 1038.0
    brain._jump_to(720.0, 1038.0, next_state=CatState.SIT_IDLE)

    snaps = _sim(brain, 2.0)
    # Must pass through airborne state and rise above taskbar before landing back on 1038
    assert any(s.state_name == "JUMP_AIR" for s in snaps)
    assert min(s.anchor_y for s in snaps) < 960.0
    assert abs(brain.y - 1038.0) < 0.5
    assert brain.state == CatState.SIT_IDLE


def test_sleep_on_taskbar_and_wake_stretch() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore", allow_sleep_on_taskbar=True)
    brain = CatBrain(bounds, cfg, rng=random.Random(7))
    brain.x, brain.y = 600.0, 700.0  # elevated on screen
    brain.command_sleep_on_taskbar()

    snaps = _sim(brain, 6.0)
    assert abs(brain.y - 1038.0) < 0.5
    assert brain.state == CatState.SLEEP
    assert any(p.kind in ("z", "Z") for s in snaps for p in s.particles)

    # Fast-forward full nap energy recovery -> wakes up into STRETCH
    brain.energy = 0.99
    brain.state_timer = brain.state_duration
    snaps2 = _sim(brain, 1.0)
    assert any(s.state_name == "STRETCH" for s in snaps2)


def test_cursor_chase_respects_click_offset() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="chase", roam_mode="fullscreen", scale=1.0)
    brain = CatBrain(bounds, cfg, rng=random.Random(11))
    brain.x, brain.y = 200.0, 1038.0
    brain.chase_cooldown = 0.0

    # Place cursor far away on screen
    for _ in range(150):
        brain.set_cursor_pos(900.0, 600.0, 1.0 / 30.0)
        brain.step(1.0 / 30.0)

    # Should have moved close to cursor without sitting right ON (900, 600)
    dist_to_cursor = ((brain.x - 900.0) ** 2 + (brain.y - 600.0) ** 2) ** 0.5
    assert dist_to_cursor < 160.0
    assert abs(brain.x - 900.0) >= 35.0


def test_click_double_click_annoyed_and_drag() -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="ignore")
    brain = CatBrain(bounds, cfg, rng=random.Random(3))

    # Single click -> happy or wave + heart particles
    brain.on_click()
    snap = brain.step(1.0 / 30.0)
    assert brain.state in (CatState.REACT_HAPPY, CatState.REACT_WAVE)
    assert any(p.kind == "heart" for p in snap.particles)
    assert lib.get(snap.group, snap.frame_index) is not None

    # Double click -> play with red ball (and verify continuous ball overlay on frame 1)
    brain.on_double_click()
    assert brain.state == CatState.PLAY
    saw_ball_prop = False
    for _ in range(40):
        s = brain.step(1.0 / 30.0)
        if s.extra_ball_offset is not None:
            saw_ball_prop = True
        assert lib.get(s.group, s.frame_index) is not None
    assert saw_ball_prop

    # 5 rapid clicks -> annoyed (still increments total_pets on every click)
    for _ in range(5):
        brain.on_click()
    assert brain.state == CatState.REACT_ANNOYED
    assert cfg.total_pets == 7

    # Drag into air and drop -> falls cleanly back to taskbar
    brain.start_drag(brain.x, brain.y - 40.0)
    assert brain.state == CatState.DRAGGED
    brain.move_drag(800.0, 300.0, 0.033)
    s_drag = brain.step(0.033)
    assert s_drag.center_anchor is True
    brain.end_drag()
    assert brain.state == CatState.FALLING
    _sim(brain, 2.0)
    assert abs(brain.y - 1038.0) < 0.5


def test_all_snapshot_frames_valid_across_long_roam() -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(cursor_mode="playful", roam_mode="fullscreen")
    brain = CatBrain(bounds, cfg, rng=random.Random(99))

    # Simulate 120 seconds of full autonomous life
    seen_states = set()
    for step_i in range(120 * 30):
        if step_i % 90 == 0:
            brain.set_cursor_pos(400 + (step_i * 7) % 1000, 300 + (step_i * 3) % 600, 1.0 / 30.0)
        snap = brain.step(1.0 / 30.0)
        seen_states.add(snap.state_name)
        meta = lib.get(snap.group, snap.frame_index)
        assert meta.width > 0 and meta.height > 0
        assert bounds.left <= snap.anchor_x <= bounds.right
        assert bounds.top <= snap.anchor_y <= bounds.bottom

    # Should exercise rich variety of behaviors over 2 minutes
    assert len(seen_states) >= 5


def test_miku_easter_eggs_and_call() -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(pet_name="Miku", total_pets=38, cursor_mode="ignore")
    pet_saved = {"count": 0}
    brain = CatBrain(bounds, cfg, rng=random.Random(19))
    brain._on_pet_callback = lambda: pet_saved.__setitem__("count", pet_saved["count"] + 1)

    # 39th pet ("Mi-ku") triggers celebratory singing + teal note particles + speech whisper
    brain.on_click()
    assert cfg.total_pets == 39
    assert pet_saved["count"] == 1
    assert brain.state == CatState.REACT_MIKU
    snaps_miku = _sim(brain, 0.5)
    snap = snaps_miku[-1]
    assert snap.group == "miku"
    assert snap.speech_text == "Miku! 39 ♪"
    assert snap.speech_alpha > 0.9
    assert any(p.kind == "note" for p in snap.particles)
    assert lib.get(snap.group, snap.frame_index) is not None

    # Speech text fades out cleanly after duration
    _sim(brain, 3.0)
    snap_after = brain.step(0.033)
    assert snap_after.speech_text is None

    # Rapid bursts cap floating particles at MAX_PARTICLES (bounded memory)
    for _ in range(25):
        brain.command_miku_jam()
    assert len(brain.particles) <= CatBrain.MAX_PARTICLES

    # Call Miku command wakes her from sleep and greets near cursor
    brain._enter_state(CatState.SLEEP, duration=20.0)
    brain.set_cursor_pos(1200.0, 1000.0, 0.033)
    brain.command_call_miku()
    snaps_call = _sim(brain, 2.0)
    assert any(p.kind == "note" for s in snaps_call for p in s.particles)
    assert any(s.state_name == "REACT_MIKU" for s in snaps_call)


def test_cli_args_and_backend_choice() -> None:
    args = parse_args(["--backend", "qt", "--scale", "1.25", "--roam", "taskbar", "--calm"])
    assert args.backend == "qt"
    assert args.scale == 1.25
    assert args.roam == "taskbar"
    assert args.calm is True
    assert choose_backend("qt") == "qt"
    assert choose_backend("wayland") == "wayland"


def test_rapid_clicks_double_click_and_pet_9_39_milestones() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    cfg = PetConfig(pet_name="Miku", total_pets=0, cursor_mode="ignore")
    pet_calls = {"count": 0}
    brain = CatBrain(bounds, cfg, rng=random.Random(21))
    brain._on_pet_callback = lambda: pet_calls.__setitem__("count", pet_calls["count"] + 1)

    # 5 rapid clicks in < 2.2s trigger REACT_ANNOYED on the 5th click, yet all 5 count toward total_pets
    for _ in range(5):
        brain.on_click()
    assert cfg.total_pets == 5
    assert pet_calls["count"] == 5
    assert brain.state == CatState.REACT_ANNOYED
    brain.step(1.0 / 30.0)

    # Double click increments total_pets and emits chirp while entering PLAY
    brain.on_double_click()
    assert cfg.total_pets == 6
    assert pet_calls["count"] == 6
    assert brain.state == CatState.PLAY
    snap_dbl = brain.step(1.0 / 30.0)
    assert "chirp" in snap_dbl.sound_events

    # Pets 7 & 8 stay normal; pet 9 triggers mini Miku easter egg
    brain.step(1.0)
    brain.on_click()
    assert cfg.total_pets == 7
    assert brain.state in (CatState.REACT_HAPPY, CatState.REACT_WAVE)
    brain.step(1.0)
    brain.on_click()
    assert cfg.total_pets == 8
    assert brain.state in (CatState.REACT_HAPPY, CatState.REACT_WAVE)

    brain.on_click()
    assert cfg.total_pets == 9
    assert brain.state == CatState.REACT_MIKU
    assert abs(brain.state_duration - 1.8) < 1e-6
    snap9 = brain.step(1.0 / 30.0)
    assert snap9.speech_text == "Miku~ ♪"
    assert "miku39" in snap9.sound_events
    assert any(p.kind == "note" for p in snap9.particles)
    assert any(p.kind == "heart" for p in snap9.particles)

    # Double-clicking on pet #39 triggers the full 39 celebration
    cfg.total_pets = 38
    brain.on_double_click()
    assert cfg.total_pets == 39
    assert brain.state == CatState.REACT_MIKU
    assert abs(brain.state_duration - 2.5) < 1e-6
    snap39 = brain.step(1.0 / 30.0)
    assert snap39.speech_text == "Miku! 39 ♪"
    assert "miku39" in snap39.sound_events
