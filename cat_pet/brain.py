"""Pure state machine, physics, and lifelike cat AI decoupled from GUI backends."""

from __future__ import annotations

import datetime
import math
import random
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Callable, List, Optional, Tuple

from .config import PetConfig


class CatState(Enum):
    SIT_IDLE = auto()
    BLINK = auto()
    LOOK_AROUND = auto()
    LOOK_UP = auto()
    BACK_VIEW = auto()
    GROOM = auto()
    LIE_RELAXED = auto()
    WALK = auto()
    RUN = auto()
    JUMP_WINDUP = auto()
    JUMP_AIR = auto()
    JUMP_LAND = auto()
    STRETCH = auto()
    PLAY = auto()
    SLEEP_SETTLE = auto()
    SLEEP = auto()
    SLEEP_WAKE = auto()
    CHASE_STARTLE = auto()
    CHASE = auto()
    REACT_HAPPY = auto()
    REACT_WAVE = auto()
    REACT_ANNOYED = auto()
    REACT_MIKU = auto()
    DRAGGED = auto()
    FALLING = auto()


@dataclass
class ScreenBounds:
    left: int = 0
    top: int = 0
    right: int = 1920
    bottom: int = 1080
    taskbar_y: int = 1036
    top_panel_y: Optional[int] = None

    @property
    def width(self) -> int:
        return max(320, self.right - self.left)

    @property
    def height(self) -> int:
        return max(240, self.bottom - self.top)


@dataclass
class FloatingParticle:
    kind: str  # "heart", "z", "Z", "sparkle", "note"
    x: float
    y: float
    vx: float
    vy: float
    age: float = 0.0
    max_age: float = 1.4
    size: float = 1.0

    @property
    def alpha(self) -> float:
        if self.age >= self.max_age:
            return 0.0
        t = self.age / self.max_age
        if t < 0.18:
            return t / 0.18
        return max(0.0, 1.0 - ((t - 0.18) / 0.82) ** 1.3)


@dataclass
class RenderSnapshot:
    group: str
    frame_index: int
    facing_right: bool
    anchor_x: float
    anchor_y: float
    center_anchor: bool
    squash_x: float
    squash_y: float
    shadow_scale: float
    shadow_alpha: float
    state_name: str
    particles: List[FloatingParticle] = field(default_factory=list)
    extra_ball_offset: Optional[Tuple[float, float]] = None
    speech_text: Optional[str] = None
    speech_alpha: float = 0.0


class CatBrain:
    """Drives autonomous cat behavior, cursor chasing, taskbar sleeping, and reactions."""

    GRAVITY = 1600.0
    MARGIN_X = 64
    MARGIN_TOP = 90
    MAX_PARTICLES = 32

    def __init__(
        self,
        bounds: ScreenBounds,
        config: PetConfig,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.bounds = bounds
        self.config = config
        self.rng = rng or random.Random()

        # Position & physics (baseline anchor coordinates)
        self.x: float = float(bounds.left + bounds.width * 0.5)
        self.y: float = float(bounds.taskbar_y)
        self.vx: float = 0.0
        self.vy: float = 0.0
        self.facing_right: bool = False

        # Target destination & jump flight targets
        self.target_x: float = self.x
        self.target_y: float = float(bounds.taskbar_y)
        self.jump_land_y: float = float(bounds.taskbar_y)
        self.jump_next_state: CatState = CatState.SIT_IDLE
        self.jump_vx: float = 0.0

        # Current state & timers
        self.state: CatState = CatState.SIT_IDLE
        self.state_timer: float = 0.0
        self.state_duration: float = 2.5
        self.anim_time: float = 0.0
        self.total_time: float = 0.0

        # Autonomous personality counters
        self.energy: float = 0.72          # drifts down when awake, restores while sleeping
        self.next_blink_in: float = 2.8
        self.chase_cooldown: float = 6.0
        self.click_reaction_toggle: bool = False
        self.recent_clicks: List[float] = []

        # Cursor tracking
        self.cursor_x: float = self.x
        self.cursor_y: float = self.y
        self.prev_cursor_x: float = self.x
        self.prev_cursor_y: float = self.y
        self.cursor_speed: float = 0.0
        self.cursor_wiggle_energy: float = 0.0

        # Squash/stretch spring & visual polish
        self.squash_x: float = 1.0
        self.squash_y: float = 1.0
        self.sleep_pose_variant: int = 0
        self.sleep_pose_timer: float = 0.0
        self.sleep_z_timer: float = 0.0
        self.particles: List[FloatingParticle] = []
        self.speech_text: Optional[str] = None
        self.speech_timer: float = 0.0
        self.speech_duration: float = 1.8
        self._on_pet_callback: Optional[Callable[[], None]] = None

        # Drag state
        self._drag_offset_x: float = 0.0
        self._drag_offset_y: float = 0.0

    # ------------------------------------------------------------------
    # Public control & events
    # ------------------------------------------------------------------

    def update_bounds(self, bounds: ScreenBounds) -> None:
        was_on_taskbar = abs(self.y - self.bounds.taskbar_y) <= 6.0
        self.bounds = bounds
        if was_on_taskbar and self.state not in (CatState.JUMP_AIR, CatState.FALLING, CatState.DRAGGED):
            self.y = float(bounds.taskbar_y)
            self.target_y = float(bounds.taskbar_y)
        self._clamp_position()

    def set_cursor_pos(self, cx: float, cy: float, dt: float) -> None:
        self.prev_cursor_x = self.cursor_x
        self.prev_cursor_y = self.cursor_y
        self.cursor_x = cx
        self.cursor_y = cy
        if dt > 0.001:
            dx = cx - self.prev_cursor_x
            dy = cy - self.prev_cursor_y
            inst_speed = math.hypot(dx, dy) / dt
            self.cursor_speed = self.cursor_speed * 0.7 + inst_speed * 0.3
            dist = math.hypot(cx - self.x, cy - (self.y - 40.0 * self.config.scale))
            if 40.0 < dist < 380.0 and inst_speed > 260.0:
                self.cursor_wiggle_energy = min(2.0, self.cursor_wiggle_energy + dt * 1.4)
            else:
                self.cursor_wiggle_energy = max(0.0, self.cursor_wiggle_energy - dt * 0.9)

    def on_click(self) -> None:
        if self.state == CatState.DRAGGED:
            return
        now = self.total_time
        self.recent_clicks = [t for t in self.recent_clicks if now - t < 3.0]
        self.recent_clicks.append(now)

        if len(self.recent_clicks) >= 4:
            self.recent_clicks.clear()
            self._set_speech("hiss!", 1.1)
            self._enter_state(CatState.REACT_ANNOYED, duration=1.15)
            self.squash_x, self.squash_y = 1.10, 0.90
            return

        self.config.total_pets += 1
        if self._on_pet_callback is not None:
            self._on_pet_callback()

        # Easter egg: 39 ("Mi-ku" in Japanese goroawase) & March 9 (Miku Day 3/9)
        today = datetime.date.today()
        is_miku_day = (today.month == 3 and today.day == 9)
        if self.config.total_pets % 39 == 0:
            self.energy = min(1.0, self.energy + 0.30)
            self._trigger_miku_celebration(f"{self.config.pet_name}! 39 ♪")
            return

        if self.state in (CatState.SLEEP, CatState.SLEEP_SETTLE):
            self.energy = max(self.energy, 0.55)
            self._spawn_hearts(2)
            self._set_speech("mrrp~", 1.2)
            self._enter_state(CatState.REACT_HAPPY, duration=1.4)
            self.squash_x, self.squash_y = 1.06, 0.94
            return

        self._spawn_hearts(3)
        if self.config.total_pets % 9 == 0 or (is_miku_day and self.rng.random() < 0.5):
            self._spawn_notes(2)
            self._set_speech("mew~ ♪", 1.5)
        elif self.rng.random() < 0.35:
            self._set_speech(self.rng.choice(["mew~", "purr...", "nya~"]), 1.3)

        self.click_reaction_toggle = not self.click_reaction_toggle
        self.squash_x, self.squash_y = 1.10, 0.90
        if self.click_reaction_toggle:
            self._enter_state(CatState.REACT_HAPPY, duration=1.35)
        else:
            self._enter_state(CatState.REACT_WAVE, duration=1.45)

    def _trigger_miku_celebration(self, line: str) -> None:
        self._spawn_hearts(4)
        self._spawn_notes(5)
        self._set_speech(line, 2.5)
        self.squash_x, self.squash_y = 0.90, 1.14
        self._enter_state(CatState.REACT_MIKU, duration=2.5)

    def on_double_click(self) -> None:
        if self.state == CatState.DRAGGED:
            return
        self.recent_clicks.clear()
        self._spawn_particles("sparkle", 3)
        self.energy = min(1.0, self.energy + 0.25)
        self._enter_state(CatState.PLAY, duration=self.rng.uniform(4.2, 6.0))

    def start_drag(self, pointer_x: float, pointer_y: float) -> None:
        self._drag_offset_x = self.x - pointer_x
        self._drag_offset_y = (self.y - 42.0 * self.config.scale) - pointer_y
        self.vx = 0.0
        self.vy = 0.0
        self._enter_state(CatState.DRAGGED, duration=999.0)

    def move_drag(self, pointer_x: float, pointer_y: float, dt: float) -> None:
        if self.state != CatState.DRAGGED:
            return
        new_x = pointer_x + self._drag_offset_x
        new_y = pointer_y + self._drag_offset_y + 42.0 * self.config.scale
        if dt > 0.001:
            dx = new_x - self.x
            if abs(dx) > 1.5:
                self.facing_right = dx > 0
            self.vx = dx / dt
        self.x = new_x
        self.y = new_y
        self._clamp_position()

    def end_drag(self) -> None:
        if self.state != CatState.DRAGGED:
            return
        self.vx = max(-320.0, min(320.0, self.vx * 0.35))
        if self.y < self.bounds.taskbar_y - 4.0:
            self.vy = 40.0
            self.jump_land_y = float(self.bounds.taskbar_y)
            self._enter_state(CatState.FALLING, duration=5.0)
        else:
            self.y = float(self.bounds.taskbar_y)
            self.vx = 0.0
            self._enter_state(CatState.JUMP_LAND, duration=0.18)
            self.squash_x, self.squash_y = 1.15, 0.86

    # Explicit user menu triggers
    def command_play(self) -> None:
        self._spawn_particles("sparkle", 2)
        self._enter_state(CatState.PLAY, duration=5.2)

    def command_stretch(self) -> None:
        self._enter_state(CatState.STRETCH, duration=2.0)

    def command_sleep_on_taskbar(self) -> None:
        if abs(self.y - self.bounds.taskbar_y) <= 8.0:
            self.vx = 0.0
            self._enter_state(CatState.SLEEP_SETTLE, duration=2.4)
        else:
            self._jump_to(self.x, float(self.bounds.taskbar_y), next_state=CatState.SLEEP_SETTLE)

    def command_chase_cursor(self) -> None:
        self.chase_cooldown = 0.0
        self._start_chase()

    def command_wake_and_walk(self) -> None:
        self.energy = 0.85
        self._pick_roam_target()

    def command_call_miku(self) -> None:
        """Call Miku by name: perks up, bounds over near cursor, and waves with music notes."""
        self.energy = max(self.energy, 0.78)
        self.facing_right = self.cursor_x >= self.x
        self._spawn_notes(3)
        self._spawn_hearts(2)
        self._set_speech(f"{self.config.pet_name}~ ♥", 2.0)
        tx, ty = self._chase_target_point()
        dist = math.hypot(tx - self.x, ty - self.y)
        if dist > 90.0 * self.config.scale:
            self._jump_to(tx, ty, next_state=CatState.REACT_MIKU)
        else:
            self._enter_state(CatState.REACT_MIKU, duration=2.0)

    def command_miku_jam(self) -> None:
        """Triggers Miku's 39 ♪ celebration jam."""
        self._trigger_miku_celebration(f"{self.config.pet_name}! 39 ♪")

    # ------------------------------------------------------------------
    # Frame step
    # ------------------------------------------------------------------

    def step(self, dt: float) -> RenderSnapshot:
        dt = max(0.001, min(0.05, dt))
        self.total_time += dt
        self.anim_time += dt
        self.state_timer += dt
        self.chase_cooldown = max(0.0, self.chase_cooldown - dt)
        if self.speech_text is not None:
            self.speech_timer += dt
            if self.speech_timer >= self.speech_duration:
                self.speech_text = None
                self.speech_timer = 0.0

        # Relax squash/stretch smoothly toward (1, 1)
        relax = min(1.0, dt * 11.0)
        self.squash_x += (1.0 - self.squash_x) * relax
        self.squash_y += (1.0 - self.squash_y) * relax

        # Update floating particles
        alive: List[FloatingParticle] = []
        for p in self.particles:
            p.age += dt
            if p.age < p.max_age:
                p.x += p.vx * dt
                p.y += p.vy * dt
                if p.kind in ("z", "Z"):
                    p.vx = math.sin(p.age * 3.5) * 10.0
                alive.append(p)
        self.particles = alive

        # Energy drift
        if self.state in (CatState.SLEEP, CatState.SLEEP_SETTLE):
            self.energy = min(1.0, self.energy + dt * 0.038)
        elif self.state in (CatState.RUN, CatState.CHASE, CatState.JUMP_AIR):
            self.energy = max(0.05, self.energy - dt * 0.025)
        else:
            self.energy = max(0.10, self.energy - dt * 0.008)

        # Global cursor chase check (when awake and not mid-jump/drag/reaction)
        self._maybe_notice_cursor()

        # State update
        handler = getattr(self, f"_step_{self.state.name.lower()}", None)
        if handler is not None:
            handler(dt)

        self._clamp_position()
        return self._build_snapshot()

    # ------------------------------------------------------------------
    # State transitions & behavior handlers
    # ------------------------------------------------------------------

    def _enter_state(self, state: CatState, duration: float) -> None:
        self.state = state
        self.state_timer = 0.0
        self.state_duration = duration
        self.anim_time = 0.0
        if state == CatState.SLEEP:
            self.sleep_pose_variant = 0 if self.rng.random() < 0.65 else 3
            self.sleep_pose_timer = self.rng.uniform(10.0, 18.0)
            self.sleep_z_timer = 0.5

    def _maybe_notice_cursor(self) -> None:
        mode = self.config.cursor_mode
        if mode == "ignore":
            return
        if self.state in (
            CatState.DRAGGED,
            CatState.FALLING,
            CatState.JUMP_WINDUP,
            CatState.JUMP_AIR,
            CatState.JUMP_LAND,
            CatState.REACT_ANNOYED,
            CatState.REACT_HAPPY,
            CatState.REACT_WAVE,
            CatState.CHASE_STARTLE,
            CatState.CHASE,
        ):
            return

        dist = math.hypot(self.cursor_x - self.x, self.cursor_y - (self.y - 36.0 * self.config.scale))
        scale = self.config.scale

        if self.state in (CatState.SLEEP, CatState.SLEEP_SETTLE):
            # Gentle cursor proximity doesn't break naps unless user clicks,
            # though fast wiggling right on top of the cat wakes it curiously
            if mode == "chase" and dist < 120.0 * scale and self.cursor_speed > 320.0:
                self._enter_state(CatState.SLEEP_WAKE, duration=0.45)
            return

        if mode == "chase":
            if dist > 105.0 * scale and self.chase_cooldown <= 0.0:
                self._start_chase()
            return

        # "playful" mode: occasionally notice cursor wiggle or burst into chase
        if self.chase_cooldown <= 0.0 and not self.config.calm_mode:
            if (self.cursor_wiggle_energy > 0.75 and dist < 440.0 * scale) or (
                self.cursor_speed > 380.0 and 120.0 * scale < dist < 500.0 * scale and self.rng.random() < 0.04
            ):
                self.cursor_wiggle_energy = 0.0
                self._enter_state(CatState.CHASE_STARTLE, duration=0.28)

    def _chase_target_point(self) -> Tuple[float, float]:
        """
        Compute a polite offset beside the cursor so the cat eagerly chases your
        mouse WITHOUT blocking your active click target!
        """
        offset_x = 64.0 * self.config.scale
        side = -1.0 if self.x < self.cursor_x else 1.0
        tx = self.cursor_x + side * offset_x
        if self.config.roam_mode == "taskbar":
            ty = float(self.bounds.taskbar_y)
        else:
            ty = min(float(self.bounds.taskbar_y), max(float(self.bounds.top + self.MARGIN_TOP), self.cursor_y + 22.0 * self.config.scale))
        tx = max(self.bounds.left + self.MARGIN_X, min(self.bounds.right - self.MARGIN_X, tx))
        return tx, ty

    def _start_chase(self) -> None:
        self.target_x, self.target_y = self._chase_target_point()
        self.facing_right = self.target_x >= self.x
        dy = self.target_y - self.y
        if self.config.roam_mode == "fullscreen" and dy < -95.0 * self.config.scale and abs(self.target_x - self.x) < 360.0:
            self._jump_to(self.target_x, self.target_y, next_state=CatState.CHASE)
        else:
            self._enter_state(CatState.CHASE, duration=self.rng.uniform(3.2, 5.5))

    def _pick_next_idle_or_roam(self) -> None:
        self.vx = 0.0
        on_taskbar = abs(self.y - self.bounds.taskbar_y) <= 6.0

        # If tired & allowed to sleep on taskbar -> head to taskbar and nap
        if self.config.allow_sleep_on_taskbar and self.energy < 0.34:
            if on_taskbar:
                self._enter_state(CatState.SLEEP_SETTLE, duration=2.4)
            else:
                tx = self.rng.uniform(self.bounds.left + self.MARGIN_X, self.bounds.right - self.MARGIN_X)
                self._jump_to(tx, float(self.bounds.taskbar_y), next_state=CatState.SLEEP_SETTLE)
            return

        roll = self.rng.random()
        if self.config.calm_mode:
            if roll < 0.34:
                self._enter_state(CatState.SLEEP_SETTLE if on_taskbar else CatState.LIE_RELAXED, duration=2.4)
            elif roll < 0.56:
                self._enter_state(CatState.GROOM, duration=self.rng.uniform(2.5, 4.0))
            elif roll < 0.74:
                self._enter_state(CatState.STRETCH, duration=2.0)
            else:
                self._pick_roam_target()
            return

        if roll < 0.24:
            self._pick_roam_target()
        elif roll < 0.36 and not self.config.calm_mode:
            # Playful sprint / zoomies across screen!
            self._pick_run_target()
        elif roll < 0.48:
            # Playful jump!
            self._pick_jump_target()
        elif roll < 0.60:
            self._enter_state(CatState.STRETCH, duration=2.0)
        elif roll < 0.72:
            self._enter_state(CatState.PLAY, duration=self.rng.uniform(3.8, 5.6))
        elif roll < 0.82:
            self._enter_state(CatState.GROOM, duration=self.rng.uniform(2.4, 3.8))
        elif roll < 0.90:
            self._enter_state(CatState.LOOK_AROUND, duration=self.rng.uniform(1.8, 3.0))
        elif roll < 0.96:
            self._enter_state(CatState.LIE_RELAXED, duration=self.rng.uniform(3.5, 6.0))
        else:
            self._enter_state(CatState.BACK_VIEW, duration=self.rng.uniform(2.0, 3.2))

    def _pick_roam_target(self) -> None:
        min_x = self.bounds.left + self.MARGIN_X
        max_x = self.bounds.right - self.MARGIN_X
        tx = self.rng.uniform(min_x, max_x)
        if abs(tx - self.x) < 90.0:
            tx = min_x if self.x > (min_x + max_x) * 0.5 else max_x

        if self.config.roam_mode == "fullscreen" and self.rng.random() < 0.42:
            # Explore a vertical band across the desktop, or return to taskbar
            if abs(self.y - self.bounds.taskbar_y) > 20.0 and self.rng.random() < 0.55:
                ty = float(self.bounds.taskbar_y)
            else:
                ty = self.rng.uniform(
                    self.bounds.top + max(self.MARGIN_TOP, int(self.bounds.height * 0.28)),
                    float(self.bounds.taskbar_y),
                )
            if abs(ty - self.y) > 65.0:
                self._jump_to(tx, ty, next_state=CatState.WALK)
                return
            self.target_y = ty
        else:
            self.target_y = float(self.bounds.taskbar_y) if self.config.roam_mode == "taskbar" else self.y

        self.target_x = tx
        self.facing_right = self.target_x >= self.x
        self._enter_state(CatState.WALK, duration=8.0)

    def _pick_run_target(self) -> None:
        min_x = self.bounds.left + self.MARGIN_X
        max_x = self.bounds.right - self.MARGIN_X
        tx = min_x + (max_x - min_x) * (0.12 if self.x > (min_x + max_x) * 0.5 else 0.88)
        tx += self.rng.uniform(-80.0, 80.0)
        tx = max(min_x, min(max_x, tx))
        self.target_x = tx
        self.target_y = self.y if self.config.roam_mode == "fullscreen" else float(self.bounds.taskbar_y)
        self.facing_right = self.target_x >= self.x
        self._enter_state(CatState.RUN, duration=5.5)

    def _pick_jump_target(self) -> None:
        min_x = self.bounds.left + self.MARGIN_X
        max_x = self.bounds.right - self.MARGIN_X
        hop_dx = self.rng.choice([-1.0, 1.0]) * self.rng.uniform(130.0, 290.0) * self.config.scale
        tx = max(min_x, min(max_x, self.x + hop_dx))
        if self.config.roam_mode == "fullscreen":
            if abs(self.y - self.bounds.taskbar_y) > 40.0 and self.rng.random() < 0.5:
                ty = float(self.bounds.taskbar_y)
            else:
                ty = self.rng.uniform(
                    self.bounds.top + max(self.MARGIN_TOP, int(self.bounds.height * 0.25)),
                    float(self.bounds.taskbar_y),
                )
        else:
            ty = float(self.bounds.taskbar_y)
        self._jump_to(tx, ty, next_state=CatState.SIT_IDLE)

    def _jump_to(self, tx: float, ty: float, next_state: CatState) -> None:
        tx = max(self.bounds.left + self.MARGIN_X, min(self.bounds.right - self.MARGIN_X, tx))
        ty = max(self.bounds.top + self.MARGIN_TOP, min(float(self.bounds.taskbar_y), ty))
        self.target_x = tx
        self.target_y = ty
        self.jump_land_y = ty
        self.jump_next_state = next_state
        if abs(tx - self.x) > 4.0:
            self.facing_right = tx >= self.x
        self.vx = 0.0
        self._enter_state(CatState.JUMP_WINDUP, duration=0.14)
        self.squash_x, self.squash_y = 1.08, 0.90

    # ------------------------------------------------------------------
    # Per-state step logic
    # ------------------------------------------------------------------

    def _step_sit_idle(self, dt: float) -> None:
        self.vx *= max(0.0, 1.0 - dt * 12.0)
        self.next_blink_in -= dt
        # Look up if cursor hovers high above the cat
        dy_cursor = self.cursor_y - (self.y - 48.0 * self.config.scale)
        dx_cursor = abs(self.cursor_x - self.x)
        if self.config.cursor_mode != "ignore" and dy_cursor < -95.0 * self.config.scale and dx_cursor < 220.0 * self.config.scale:
            self.facing_right = self.cursor_x >= self.x
            self._enter_state(CatState.LOOK_UP, duration=self.rng.uniform(1.3, 2.3))
            return

        if self.next_blink_in <= 0.0:
            self.next_blink_in = self.rng.uniform(2.6, 5.8)
            self._enter_state(CatState.BLINK, duration=0.45)
            return

        if self.state_timer >= self.state_duration:
            self._pick_next_idle_or_roam()

    def _step_blink(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.8, 3.6))

    def _step_look_around(self, dt: float) -> None:
        if self.config.cursor_mode != "ignore":
            dx = self.cursor_x - self.x
            if abs(dx) > 40.0:
                self.facing_right = dx > 0
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.4, 2.8))

    def _step_look_up(self, dt: float) -> None:
        if abs(self.cursor_x - self.x) > 15.0:
            self.facing_right = self.cursor_x >= self.x
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.5, 2.6))

    def _step_back_view(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.5, 2.5))

    def _step_groom(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.6, 3.0))

    def _step_lie_relaxed(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            if self.config.allow_sleep_on_taskbar and abs(self.y - self.bounds.taskbar_y) <= 8.0 and self.energy < 0.55:
                self._enter_state(CatState.SLEEP_SETTLE, duration=2.2)
            else:
                self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.4, 2.4))

    def _step_walk(self, dt: float) -> None:
        speed = 112.0 * self.config.scale
        dx = self.target_x - self.x
        dy = self.target_y - self.y
        dist = math.hypot(dx, dy)
        if dist < 10.0 * self.config.scale or self.state_timer >= self.state_duration:
            self.vx = 0.0
            self.vy = 0.0
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.6, 3.4))
            return

        dir_x = dx / dist
        dir_y = dy / dist
        target_vx = dir_x * speed
        target_vy = dir_y * speed * 0.65
        accel = 560.0 * self.config.scale * dt
        self.vx += max(-accel, min(accel, target_vx - self.vx))
        self.vy += max(-accel, min(accel, target_vy - self.vy))
        if abs(self.vx) > 6.0:
            self.facing_right = self.vx > 0
        self.x += self.vx * dt
        self.y += self.vy * dt

    def _step_run(self, dt: float) -> None:
        speed = 320.0 * self.config.scale
        dx = self.target_x - self.x
        if abs(dx) < 22.0 * self.config.scale or self.state_timer >= self.state_duration:
            self.vx = 0.0
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.4, 2.8))
            return

        dir_x = 1.0 if dx > 0 else -1.0
        target_vx = dir_x * speed
        accel = 980.0 * self.config.scale * dt
        self.vx += max(-accel, min(accel, target_vx - self.vx))
        self.facing_right = self.vx >= 0
        self.x += self.vx * dt

    def _step_jump_windup(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            # Solve parabolic arc to reach (target_x, jump_land_y)
            peak_y = min(self.y, self.jump_land_y) - self.rng.uniform(110.0, 185.0) * self.config.scale
            peak_y = max(float(self.bounds.top + self.MARGIN_TOP), peak_y)
            rise = max(25.0, self.y - peak_y)
            vy0 = -math.sqrt(2.0 * self.GRAVITY * rise)
            t_up = abs(vy0) / self.GRAVITY
            fall = max(10.0, self.jump_land_y - peak_y)
            t_down = math.sqrt(2.0 * fall / self.GRAVITY)
            flight_time = max(0.28, t_up + t_down)
            self.vy = vy0
            self.jump_vx = (self.target_x - self.x) / flight_time
            self.vx = self.jump_vx
            if abs(self.vx) > 4.0:
                self.facing_right = self.vx > 0
            self.squash_x, self.squash_y = 0.90, 1.12
            self._enter_state(CatState.JUMP_AIR, duration=flight_time + 0.5)

    def _step_jump_air(self, dt: float) -> None:
        self.vy += self.GRAVITY * dt
        self.x += self.vx * dt
        self.y += self.vy * dt
        if self.vy > 0.0 and self.y >= self.jump_land_y:
            self.y = self.jump_land_y
            self.vy = 0.0
            self.vx *= 0.25
            self.squash_x, self.squash_y = 1.14, 0.87
            self._enter_state(CatState.JUMP_LAND, duration=0.16)

    def _step_jump_land(self, dt: float) -> None:
        self.vx *= max(0.0, 1.0 - dt * 14.0)
        if self.state_timer >= self.state_duration:
            self.vx = 0.0
            nxt = self.jump_next_state
            self.jump_next_state = CatState.SIT_IDLE
            if nxt == CatState.SLEEP_SETTLE:
                self._enter_state(CatState.SLEEP_SETTLE, duration=2.4)
            elif nxt == CatState.CHASE:
                self._enter_state(CatState.CHASE, duration=3.5)
            elif nxt == CatState.WALK:
                self._enter_state(CatState.WALK, duration=4.0)
            elif nxt == CatState.REACT_MIKU:
                self._enter_state(CatState.REACT_MIKU, duration=2.0)
            else:
                self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.2, 2.6))

    def _step_falling(self, dt: float) -> None:
        self.vy += self.GRAVITY * dt
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.vx *= max(0.0, 1.0 - dt * 1.5)
        if self.y >= self.bounds.taskbar_y:
            self.y = float(self.bounds.taskbar_y)
            self.vy = 0.0
            self.vx = 0.0
            self.squash_x, self.squash_y = 1.16, 0.85
            self._enter_state(CatState.JUMP_LAND, duration=0.20)

    def _step_stretch(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.6, 3.0))

    def _step_play(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.8, 3.2))

    def _step_sleep_settle(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SLEEP, duration=self.rng.uniform(14.0, 26.0))

    def _step_sleep(self, dt: float) -> None:
        self.sleep_pose_timer -= dt
        if self.sleep_pose_timer <= 0.0:
            self.sleep_pose_timer = self.rng.uniform(9.0, 16.0)
            # Smoothly shift between curled ball and stretched-out paw-beans sleep
            self.sleep_pose_variant = 3 if self.sleep_pose_variant in (0, 1) else 0

        self.sleep_z_timer -= dt
        if self.sleep_z_timer <= 0.0:
            self.sleep_z_timer = self.rng.uniform(1.2, 2.0)
            kind = "Z" if self.rng.random() < 0.45 else "z"
            head_x = self.x - (16.0 if not self.facing_right else -16.0) * self.config.scale
            self._append_particle(
                FloatingParticle(
                    kind=kind,
                    x=head_x,
                    y=self.y - 46.0 * self.config.scale,
                    vx=0.0,
                    vy=-22.0 * self.config.scale,
                    max_age=1.8,
                    size=self.config.scale,
                )
            )

        if self.state_timer >= self.state_duration and self.energy > 0.88:
            self._enter_state(CatState.SLEEP_WAKE, duration=0.6)

    def _step_sleep_wake(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.STRETCH, duration=2.0)

    def _step_chase_startle(self, dt: float) -> None:
        self.facing_right = self.cursor_x >= self.x
        if self.state_timer >= self.state_duration:
            self._start_chase()

    def _step_chase(self, dt: float) -> None:
        tx, ty = self._chase_target_point()
        self.target_x, self.target_y = tx, ty
        dx = tx - self.x
        dy = ty - self.y
        dist = math.hypot(dx, dy)

        if dist < 24.0 * self.config.scale:
            self.vx *= max(0.0, 1.0 - dt * 15.0)
            self.vy *= max(0.0, 1.0 - dt * 15.0)
            self.facing_right = self.cursor_x >= self.x
            if self.state_timer >= 1.2:
                self.chase_cooldown = self.rng.uniform(14.0, 28.0) if self.config.cursor_mode == "playful" else 0.8
                if self.rng.random() < 0.45:
                    self._enter_state(CatState.REACT_WAVE, duration=1.1)
                else:
                    self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.6, 3.0))
            return

        if self.state_timer >= self.state_duration and self.config.cursor_mode == "playful":
            self.chase_cooldown = self.rng.uniform(16.0, 32.0)
            self.vx = 0.0
            self.vy = 0.0
            self._enter_state(CatState.SIT_IDLE, duration=2.0)
            return

        speed = (330.0 if dist > 110.0 * self.config.scale else 160.0) * self.config.scale
        target_vx = (dx / dist) * speed
        target_vy = (dy / dist) * speed * 0.72
        accel = 1100.0 * self.config.scale * dt
        self.vx += max(-accel, min(accel, target_vx - self.vx))
        self.vy += max(-accel, min(accel, target_vy - self.vy))
        if abs(self.vx) > 8.0:
            self.facing_right = self.vx > 0
        self.x += self.vx * dt
        self.y += self.vy * dt

    def _step_react_happy(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.6, 3.0))

    def _step_react_wave(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.6, 3.0))

    def _step_react_annoyed(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            # Sprints away playfully or turns its back!
            if self.rng.random() < 0.55:
                self._pick_run_target()
            else:
                self._enter_state(CatState.BACK_VIEW, duration=2.2)

    def _step_react_miku(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.8, 3.2))

    # ------------------------------------------------------------------
    # Helpers & Snapshot mapping
    # ------------------------------------------------------------------

    @property
    def mood_label(self) -> str:
        mapping = {
            CatState.SLEEP: "Sleeping on Taskbar",
            CatState.SLEEP_SETTLE: "Getting Cozy",
            CatState.PLAY: "Playing with Yarn Ball",
            CatState.STRETCH: "Big Stretch",
            CatState.RUN: "Zoomies!",
            CatState.CHASE: "Chasing Cursor",
            CatState.CHASE_STARTLE: "Spotted Cursor!",
            CatState.GROOM: "Grooming",
            CatState.REACT_MIKU: "Singing 39 ♪",
            CatState.REACT_ANNOYED: "Grumpy",
            CatState.DRAGGED: "Being Carried",
        }
        return mapping.get(self.state, "Exploring")

    def _set_speech(self, text: str, duration: float = 1.8) -> None:
        self.speech_text = text
        self.speech_timer = 0.0
        self.speech_duration = max(0.4, duration)

    def _append_particle(self, particle: FloatingParticle) -> None:
        if len(self.particles) >= self.MAX_PARTICLES:
            del self.particles[: len(self.particles) - self.MAX_PARTICLES + 1]
        self.particles.append(particle)

    def _spawn_burst(
        self,
        kind: str,
        count: int,
        x_spread: float,
        y_base: float,
        y_step: float,
        vx_spread: float,
        vy_range: Tuple[float, float],
        max_age_range: Tuple[float, float],
    ) -> None:
        s = self.config.scale
        for i in range(count):
            self._append_particle(
                FloatingParticle(
                    kind=kind,
                    x=self.x + self.rng.uniform(-x_spread, x_spread) * s,
                    y=self.y - (y_base + i * y_step) * s,
                    vx=self.rng.uniform(-vx_spread, vx_spread) * s,
                    vy=self.rng.uniform(vy_range[0], vy_range[1]) * s,
                    max_age=self.rng.uniform(max_age_range[0], max_age_range[1]),
                    size=s,
                )
            )

    def _spawn_hearts(self, count: int) -> None:
        self._spawn_burst("heart", count, 20.0, 78.0, 10.0, 16.0, (-44.0, -28.0), (1.0, 1.4))

    def _spawn_notes(self, count: int) -> None:
        self._spawn_burst("note", count, 26.0, 76.0, 8.0, 22.0, (-48.0, -30.0), (1.2, 1.7))

    def _spawn_particles(self, kind: str, count: int) -> None:
        self._spawn_burst(kind, count, 24.0, 70.0, 0.0, 22.0, (-40.0, -22.0), (0.95, 0.95))

    def _clamp_position(self) -> None:
        min_x = float(self.bounds.left + self.MARGIN_X)
        max_x = float(self.bounds.right - self.MARGIN_X)
        if min_x > max_x:
            min_x = max_x = float(self.bounds.left + self.bounds.width * 0.5)
        self.x = max(min_x, min(max_x, self.x))

        min_y = float(self.bounds.top + self.MARGIN_TOP)
        max_y = float(self.bounds.taskbar_y)
        if min_y > max_y:
            min_y = max_y
        if self.state != CatState.DRAGGED:
            self.y = max(min_y, min(max_y, self.y))

    def _build_snapshot(self) -> RenderSnapshot:
        group = "blink"
        idx = 0
        center_anchor = False
        sx = self.squash_x
        sy = self.squash_y
        anchor_y = self.y
        shadow_scale = 1.0
        shadow_alpha = 0.22
        ball_offset: Optional[Tuple[float, float]] = None

        t = self.anim_time
        st = self.state

        if st == CatState.SIT_IDLE:
            # Gentle idle variations anchored on front-facing blink[0] + idle[0..3]
            cycle = [-1, -1, 0, 1, 2, 3, 2, 1]
            step = int(t * 2.2) % len(cycle)
            choice = cycle[step]
            if choice < 0:
                group, idx = "blink", 0
            else:
                group, idx = "idle", choice
            breath = math.sin(self.total_time * 2.2) * 0.012
            sx *= 1.0 + breath * 0.4
            sy *= 1.0 - breath * 0.6

        elif st == CatState.BLINK:
            seq = [0, 1, 2, 2, 1, 3]
            pos = min(len(seq) - 1, int((t / max(0.01, self.state_duration)) * len(seq)))
            group, idx = "blink", seq[pos]

        elif st == CatState.LOOK_AROUND:
            seq = [0, 1, 2, 3, 4, 3, 2, 1]
            pos = int(t * 4.2) % len(seq)
            group, idx = "turn", seq[pos]

        elif st == CatState.LOOK_UP:
            group, idx = "extra", 1

        elif st == CatState.BACK_VIEW:
            group, idx = "extra", 2

        elif st == CatState.GROOM:
            # Subtle paw-lick bobbing
            group, idx = "extra", 4
            bob = math.sin(t * 6.0) * 0.02
            sy *= 1.0 + bob

        elif st == CatState.LIE_RELAXED:
            group, idx = "extra", 0
            shadow_scale = 1.45

        elif st in (CatState.WALK, CatState.RUN, CatState.CHASE):
            speed = math.hypot(self.vx, self.vy)
            if speed < 15.0 * self.config.scale:
                group, idx = "blink", 0
            elif speed < 185.0 * self.config.scale:
                rate = max(6.5, min(12.0, speed / (11.5 * self.config.scale)))
                group = "walk"
                idx = int(t * rate) % 6
                anchor_y -= abs(math.sin(t * rate * math.pi * 0.333)) * 1.5 * self.config.scale
            elif speed < 235.0 * self.config.scale:
                group, idx = "trot", 0
            else:
                group = "run"
                rate = 12.0
                idx = int(t * rate) % 4
                # Smooth rotary gallop bounce
                hop = abs(math.sin(t * rate * math.pi * 0.5)) * 4.5 * self.config.scale
                anchor_y -= hop
                shadow_scale = 1.22

        elif st == CatState.JUMP_WINDUP:
            group, idx = "jump", 0
            shadow_scale = 1.15

        elif st == CatState.JUMP_AIR:
            if self.state_timer < 0.09 and self.vy < -150.0:
                group, idx = "jump", 1
            elif self.vy < 110.0:
                group, idx = "jump", 2
            else:
                group, idx = "jump", 3
            height_above = max(0.0, self.bounds.taskbar_y - self.y)
            fade = max(0.25, 1.0 - height_above / (380.0 * self.config.scale))
            shadow_scale = 0.9 * fade
            shadow_alpha = 0.20 * fade

        elif st == CatState.JUMP_LAND:
            group, idx = "jump", 4
            shadow_scale = 1.15

        elif st == CatState.FALLING:
            group, idx = "jump", 3
            height_above = max(0.0, self.bounds.taskbar_y - self.y)
            fade = max(0.25, 1.0 - height_above / (380.0 * self.config.scale))
            shadow_scale = 0.9 * fade
            shadow_alpha = 0.20 * fade

        elif st == CatState.DRAGGED:
            group, idx = "jump", 2
            center_anchor = True
            shadow_alpha = 0.12

        elif st == CatState.STRETCH:
            # Smooth 4-stage stretch: high bow -> low stretch -> arched back -> standing settle
            if t < 0.55:
                group, idx = "stretch", 0
                sx *= 1.0 + math.sin(t * 5.0) * 0.012
            elif t < 1.25:
                group, idx = "stretch", 1
                sx *= 1.0 + math.sin((t - 0.55) * 4.5) * 0.016
            elif t < 1.72:
                group, idx = "stretch", 2
                sy *= 1.0 + math.sin((t - 1.25) * 5.0) * 0.015
            else:
                group, idx = "stretch", 3
            shadow_scale = 1.42

        elif st == CatState.PLAY:
            seq = [0, 1, 2, 3, 2, 1]
            step = int(t * 4.2) % len(seq)
            idx = seq[step]
            group = "play"
            shadow_scale = 1.3
            # Keep red yarn ball visibly bouncing above paws on frame 1 too!
            if idx == 1:
                ball_offset = (
                    (8.0 if not self.facing_right else -8.0) * self.config.scale,
                    (-82.0 + math.sin(t * 8.0) * 6.0) * self.config.scale,
                )

        elif st == CatState.SLEEP_SETTLE:
            if t < 0.9:
                group, idx = "extra", 5       # loaf awake
            elif t < 1.9:
                group, idx = "expressions", 4 # sleepy Zzz loaf
            else:
                group, idx = "sleep", 1       # settling curl
            shadow_scale = 1.25

        elif st == CatState.SLEEP:
            group = "sleep"
            idx = self.sleep_pose_variant
            breath = math.sin(self.total_time * 2.1) * 0.020
            sx *= 1.0 - breath * 0.45
            sy *= 1.0 + breath
            shadow_scale = 1.38 if idx == 3 else 1.18

        elif st == CatState.SLEEP_WAKE:
            group, idx = "extra", 5
            shadow_scale = 1.15

        elif st == CatState.CHASE_STARTLE:
            group, idx = "expressions", 2     # surprised !
            sy *= 1.06

        elif st == CatState.REACT_HAPPY:
            group, idx = "expressions", 1     # happy ^_^
            hop = abs(math.sin(min(math.pi, t * 5.0))) * 7.0 * self.config.scale
            anchor_y -= hop

        elif st == CatState.REACT_WAVE:
            group, idx = "extra", 3           # waving paw
            tilt = math.sin(t * 9.0) * 0.025
            sx *= 1.0 + tilt
            sy *= 1.0 - tilt

        elif st == CatState.REACT_ANNOYED:
            group, idx = "expressions", 3     # annoyed anger mark

        elif st == CatState.REACT_MIKU:
            # Show custom Miku cyan-ribbon sprites (singing -> wink+wave -> cozy loaf -> happy stretch)
            seq = [0, 1, 0, 1, 2, 3]
            pos = int(t * 2.2) % len(seq)
            group, idx = "miku", seq[pos]
            if idx in (0, 1):
                hop = abs(math.sin(t * 5.2)) * 5.5 * self.config.scale
                anchor_y -= hop
                tilt = math.sin(t * 8.5) * 0.022
                sx *= 1.0 + tilt
                sy *= 1.0 - tilt
            shadow_scale = 1.25 if idx in (2, 3) else 1.05

        speech_alpha = 0.0
        if self.speech_text is not None:
            p = self.speech_timer / max(0.01, self.speech_duration)
            if p < 0.15:
                speech_alpha = p / 0.15
            elif p > 0.75:
                speech_alpha = max(0.0, (1.0 - p) / 0.25)
            else:
                speech_alpha = 1.0

        return RenderSnapshot(
            group=group,
            frame_index=idx,
            facing_right=self.facing_right,
            anchor_x=self.x,
            anchor_y=anchor_y,
            center_anchor=center_anchor,
            squash_x=sx,
            squash_y=sy,
            shadow_scale=shadow_scale,
            shadow_alpha=shadow_alpha,
            state_name=self.state.name,
            particles=list(self.particles),
            extra_ball_offset=ball_offset,
            speech_text=self.speech_text,
            speech_alpha=speech_alpha,
        )
