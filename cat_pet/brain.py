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
    PERCH_WINDOW = auto()
    PORTAL_ENTER = auto()
    PORTAL_EXIT = auto()


@dataclass(frozen=True)
class MonitorRect:
    left: int
    top: int
    right: int
    bottom: int
    taskbar_y: int
    top_panel_y: Optional[int] = None


@dataclass(frozen=True)
class ActiveWindowInfo:
    x: int
    y: int
    width: int
    height: int
    window_id: int = 0
    title: str = ""


@dataclass
class YarnBallState:
    x: float = 0.0
    y: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    active: bool = False
    ttl: float = 0.0


@dataclass
class ScreenBounds:
    left: int = 0
    top: int = 0
    right: int = 1920
    bottom: int = 1080
    taskbar_y: int = 1036
    top_panel_y: Optional[int] = None
    monitors: Tuple[MonitorRect, ...] = ()

    @property
    def width(self) -> int:
        return max(320, self.right - self.left)

    @property
    def height(self) -> int:
        return max(240, self.bottom - self.top)

    def taskbar_y_at(self, x: float) -> int:
        """Return the taskbar floor Y coordinate for the monitor containing x."""
        for mon in self.monitors:
            if mon.left <= x < mon.right:
                return mon.taskbar_y
        return self.taskbar_y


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
    ball_pos: Optional[Tuple[float, float]] = None
    treat_pos: Optional[Tuple[float, float]] = None
    sound_events: List[str] = field(default_factory=list)
    portal_active: bool = False
    portal_x: float = 0.0
    portal_y: float = 0.0
    portal_frame: int = 0
    portal_scale: float = 1.0
    portal_alpha: float = 1.0
    cat_alpha: float = 1.0
    is_hidden: bool = False
    hidden_by_fullscreen: bool = False


class CatBrain:
    """Drives autonomous cat behavior, cursor chasing, taskbar sleeping, and reactions."""

    GRAVITY = 1600.0
    MARGIN_X = 64
    MARGIN_TOP = 90
    MAX_PARTICLES = 32
    AFK_SLEEP_THRESHOLD = 300.0
    PORTAL_ENTER_DURATION = 1.05
    PORTAL_EXIT_DURATION = 1.02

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
        floor_y = float(bounds.taskbar_y_at(self.x))
        self.y: float = floor_y
        self.vx: float = 0.0
        self.vy: float = 0.0
        self.facing_right: bool = False

        # Target destination & jump flight targets
        self.target_x: float = self.x
        self.target_y: float = floor_y
        self.jump_land_y: float = floor_y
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
        self._on_treat_callback: Optional[Callable[[], None]] = None

        # AFK auto-sleep tracking
        self.afk_seconds: float = 0.0
        self._afk_sleeping: bool = False

        # Drag state
        self._drag_offset_x: float = 0.0
        self._drag_offset_y: float = 0.0

        # Active window perching, throwable yarn ball, MPRIS music, time/pomodoro, sounds
        self._active_window: Optional[ActiveWindowInfo] = None
        self._perched_window: Optional[ActiveWindowInfo] = None
        self._pending_perch_window: Optional[ActiveWindowInfo] = None
        self._perch_cooldown: float = 0.0
        self._last_perched_window_id: Optional[int] = None

        self.ball: YarnBallState = YarnBallState()
        self._ball_bat_cooldown: float = 0.0
        self._ball_pounce_cooldown: float = 0.0
        self._chasing_ball: bool = False
        self.treat: YarnBallState = YarnBallState()
        self._chasing_treat: bool = False

        self._music_playing: bool = False
        self._music_track: str = ""
        self._music_note_timer: float = 1.6
        self._music_vibe_cooldown: float = 6.0

        self._local_hour: int = datetime.datetime.now().hour
        self._pomodoro_elapsed: float = 0.0
        self._pending_sound_events: List[str] = []

        # Portal hide/unhide, fullscreen auto-hide, and multi-monitor portal-hop state
        self._is_hidden: bool = False
        self._hidden_by_fullscreen: bool = False
        self._hide_reason: str = "manual"
        self._fullscreen_active: bool = False
        self._portal_hop_target: Optional[Tuple[float, float]] = None
        self._portal_x: float = self.x
        self._portal_y: float = max(float(bounds.top + 48.0 * config.scale), floor_y - 58.0 * config.scale)
        self._portal_start_x: float = self.x
        self._portal_start_y: float = floor_y
        self._portal_facing_right: bool = self.facing_right
        self._portal_sound_played: bool = False
        self._state_handlers: Dict[CatState, Callable[[float], None]] = {
            st: fn
            for st in CatState
            if callable(fn := getattr(self, f"_step_{st.name.lower()}", None))
        }

    # ------------------------------------------------------------------
    # Public control & events
    # ------------------------------------------------------------------

    @property
    def is_hidden(self) -> bool:
        return self._is_hidden

    @property
    def hidden_by_fullscreen(self) -> bool:
        return self._hidden_by_fullscreen

    def _floor_y_at(self, x: Optional[float] = None) -> float:
        return float(self.bounds.taskbar_y_at(self.x if x is None else x))

    def _emit_sound(self, event: str) -> None:
        if event:
            self._pending_sound_events.append(event)

    def _monitor_for_x(self, x: float) -> Optional[MonitorRect]:
        for mon in self.bounds.monitors:
            if mon.left <= x < mon.right:
                return mon
        return None

    def _nearest_monitor_for_x(self, x: float) -> Optional[MonitorRect]:
        mon = self._monitor_for_x(x)
        if mon is not None:
            return mon
        if not self.bounds.monitors:
            return None
        return min(
            self.bounds.monitors,
            key=lambda m: min(abs(x - m.left), abs(x - max(m.left, m.right - 1))),
        )

    def _compute_portal_position(
        self,
        anchor_x: float,
        anchor_y: float,
        prefer_ahead: bool,
    ) -> Tuple[float, float, bool]:
        scale = self.config.scale
        mon = self._nearest_monitor_for_x(anchor_x)
        if mon is not None:
            span_left = float(mon.left)
            span_right = float(mon.right)
        else:
            span_left = float(self.bounds.left)
            span_right = float(self.bounds.right)

        if span_right <= span_left:
            min_x = max_x = anchor_x
        else:
            min_x = span_left + self.MARGIN_X
            max_x = span_right - self.MARGIN_X
            if min_x > max_x:
                min_x = max_x = (span_left + span_right) * 0.5

        offset = 54.0 * scale
        dir_sign = 1.0 if self.facing_right else -1.0
        if prefer_ahead:
            px = anchor_x + dir_sign * offset
            if px < min_x or px > max_x:
                dir_sign = -dir_sign
                px = anchor_x + dir_sign * offset
            px = max(min_x, min(max_x, px))
            portal_facing_right = (px >= anchor_x) if abs(px - anchor_x) > 1.0 else (dir_sign > 0.0)
        else:
            px = anchor_x - dir_sign * offset
            if px < min_x or px > max_x:
                dir_sign = -dir_sign
                px = anchor_x - dir_sign * offset
            px = max(min_x, min(max_x, px))
            portal_facing_right = (anchor_x >= px) if abs(anchor_x - px) > 1.0 else (dir_sign > 0.0)

        floor_y = self._floor_y_at(px)
        min_py = float(self.bounds.top) + min(52.0 * scale, max(16.0, self.bounds.height * 0.15))
        max_py = max(min_py, floor_y - 28.0 * scale)
        py = max(min_py, min(max_py, anchor_y - 58.0 * scale))
        return px, py, portal_facing_right

    def _reposition_near_cursor(self) -> None:
        mon = self._nearest_monitor_for_x(self.cursor_x)
        if mon is not None:
            span_left = float(mon.left)
            span_right = float(mon.right)
        else:
            span_left = float(self.bounds.left)
            span_right = float(self.bounds.right)

        if span_right <= span_left:
            self.x = span_left
            self.y = float(self.bounds.taskbar_y_at(self.x))
            self.target_x = self.x
            self.target_y = self.y
            return

        min_x = span_left + self.MARGIN_X
        max_x = span_right - self.MARGIN_X
        if min_x > max_x:
            mid = (span_left + span_right) * 0.5
            min_x = mid
            max_x = mid

        offset = 54.0 * self.config.scale
        if self.cursor_x <= min_x + offset:
            cand_x = self.cursor_x + offset
        elif self.cursor_x >= max_x - offset:
            cand_x = self.cursor_x - offset
        else:
            side = -1.0 if self.x <= self.cursor_x else 1.0
            cand_x = self.cursor_x + side * offset

        self.x = max(min_x, min(max_x, cand_x))
        self.y = float(self.bounds.taskbar_y_at(self.x))
        self.target_x = self.x
        self.target_y = self.y
        if abs(self.cursor_x - self.x) > 4.0:
            self.facing_right = self.cursor_x >= self.x

    def _clear_drag_and_ball(self) -> None:
        self._drag_offset_x = 0.0
        self._drag_offset_y = 0.0
        self.vx = 0.0
        self.vy = 0.0
        self._perched_window = None
        self._pending_perch_window = None
        self.ball.active = False
        self.ball.vx = 0.0
        self.ball.vy = 0.0
        self.ball.ttl = 0.0
        self._chasing_ball = False

    def _begin_portal_enter(self) -> None:
        self._portal_start_x = self.x
        self._portal_start_y = self.y
        px, py, p_facing = self._compute_portal_position(self.x, self.y, prefer_ahead=True)
        self._portal_x = px
        self._portal_y = py
        self._portal_facing_right = p_facing
        self.facing_right = p_facing
        self._portal_sound_played = False
        self.vx = 0.0
        self.vy = 0.0
        self.squash_x = 1.0
        self.squash_y = 1.0
        self._enter_state(CatState.PORTAL_ENTER, duration=self.PORTAL_ENTER_DURATION)

    def _begin_portal_exit(self) -> None:
        self._portal_start_x = self.x
        self._portal_start_y = self.y
        px, py, p_facing = self._compute_portal_position(self.x, self.y, prefer_ahead=False)
        self._portal_x = px
        self._portal_y = py
        self._portal_facing_right = p_facing
        self.facing_right = p_facing
        self._portal_sound_played = False
        self.vx = 0.0
        self.vy = 0.0
        self.squash_x = 1.0
        self.squash_y = 1.0
        self._enter_state(CatState.PORTAL_EXIT, duration=self.PORTAL_EXIT_DURATION)

    def start_portal_hide(self, reason: str = "manual") -> None:
        norm_reason = "fullscreen" if reason == "fullscreen" else "manual"
        if self._is_hidden:
            return
        was_hop = self._portal_hop_target is not None
        self._portal_hop_target = None
        self._clear_drag_and_ball()
        if self.state == CatState.PORTAL_ENTER:
            if was_hop or self._hide_reason != "manual":
                self._hide_reason = norm_reason
                self._hidden_by_fullscreen = (norm_reason == "fullscreen")
            return
        self._hide_reason = norm_reason
        self._hidden_by_fullscreen = (norm_reason == "fullscreen")
        if not getattr(self.config, "portal_animation", True):
            self._is_hidden = True
            self.particles.clear()
            self.speech_text = None
            self.speech_timer = 0.0
            self.squash_x = 1.0
            self.squash_y = 1.0
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.8, 3.2))
            return
        if self.state == CatState.PORTAL_EXIT:
            t = max(0.0, min(self.PORTAL_EXIT_DURATION, self.state_timer))
            if t < 0.26:
                p_open = t / 0.26
                new_t = 0.80 + (1.0 - p_open) * 0.25
                self._portal_sound_played = True
            elif t < 0.78:
                p_cat = (t - 0.26) / 0.52
                new_t = 0.24 + (1.0 - p_cat) * 0.56
                self._portal_sound_played = False
                if abs(self._portal_x - self._portal_start_x) > 1.0:
                    self._portal_facing_right = self._portal_x >= self._portal_start_x
                self.facing_right = self._portal_facing_right
            else:
                p_open = max(0.0, 1.0 - (t - 0.78) / 0.24)
                new_t = p_open * 0.24
                self._portal_sound_played = False
                if abs(self._portal_x - self._portal_start_x) > 1.0:
                    self._portal_facing_right = self._portal_x >= self._portal_start_x
                self.facing_right = self._portal_facing_right
            self._enter_state(CatState.PORTAL_ENTER, duration=self.PORTAL_ENTER_DURATION)
            self.state_timer = new_t
            self.anim_time = new_t
            return
        self._begin_portal_enter()

    def start_portal_show(self, target_cursor: bool = False) -> None:
        self._hidden_by_fullscreen = False
        self._portal_hop_target = None
        if self.state == CatState.PORTAL_ENTER:
            self._is_hidden = False
            if not getattr(self.config, "portal_animation", True):
                self.squash_x = 1.0
                self.squash_y = 1.0
                self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.8, 3.2))
                return
            t = max(0.0, min(self.PORTAL_ENTER_DURATION, self.state_timer))
            if t < 0.24:
                p_open = t / 0.24
                new_t = 0.78 + (1.0 - p_open) * 0.24
                self._portal_sound_played = True
            elif t < 0.80:
                p_in = (t - 0.24) / 0.56
                new_t = 0.26 + (1.0 - p_in) * 0.52
                self._portal_sound_played = False
                if abs(self._portal_start_x - self._portal_x) > 1.0:
                    self._portal_facing_right = self._portal_start_x >= self._portal_x
                self.facing_right = self._portal_facing_right
            else:
                p_open = max(0.0, 1.0 - (t - 0.80) / 0.25)
                new_t = p_open * 0.26
                self._portal_sound_played = False
                if abs(self._portal_start_x - self._portal_x) > 1.0:
                    self._portal_facing_right = self._portal_start_x >= self._portal_x
                self.facing_right = self._portal_facing_right
            self._enter_state(CatState.PORTAL_EXIT, duration=self.PORTAL_EXIT_DURATION)
            self.state_timer = new_t
            self.anim_time = new_t
            return
        if not self._is_hidden:
            return
        if target_cursor and getattr(self.config, "spawn_near_cursor_on_unhide", True):
            self._reposition_near_cursor()
        else:
            self.y = self._floor_y_at(self.x)
            self._clamp_position()
        self._is_hidden = False
        self._perched_window = None
        self._pending_perch_window = None
        self.vx = 0.0
        self.vy = 0.0
        if not getattr(self.config, "portal_animation", True):
            self.squash_x = 1.0
            self.squash_y = 1.0
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.8, 3.2))
            return
        self._begin_portal_exit()

    def toggle_portal_hide(self) -> bool:
        if self._is_hidden or self.state == CatState.PORTAL_ENTER:
            self.start_portal_show(target_cursor=True)
            return False
        self.start_portal_hide(reason="manual")
        return True

    def set_fullscreen_active(self, active: bool) -> None:
        active = bool(active)
        prev = self._fullscreen_active
        self._fullscreen_active = active
        if not getattr(self.config, "auto_hide_fullscreen", True):
            return
        if active and not prev:
            if not self._is_hidden and (self.state != CatState.PORTAL_ENTER or self._portal_hop_target is not None):
                self._hidden_by_fullscreen = True
                self.start_portal_hide(reason="fullscreen")
        elif not active and prev:
            if self._hidden_by_fullscreen:
                self._hidden_by_fullscreen = False
                self.start_portal_show(target_cursor=False)

    def update_bounds(self, bounds: ScreenBounds) -> None:
        was_on_taskbar = self._perched_window is None and abs(self.y - self._floor_y_at(self.x)) <= 6.0
        self.bounds = bounds
        self._clamp_position()
        if self._portal_hop_target is not None:
            hx = max(
                float(bounds.left + self.MARGIN_X),
                min(float(bounds.right - self.MARGIN_X), self._portal_hop_target[0]),
            )
            self._portal_hop_target = (hx, float(bounds.taskbar_y_at(hx)))
        if self._is_hidden:
            self.y = self._floor_y_at(self.x)
            return
        if was_on_taskbar and self.state not in (
            CatState.JUMP_AIR,
            CatState.FALLING,
            CatState.DRAGGED,
            CatState.PORTAL_ENTER,
            CatState.PORTAL_EXIT,
        ):
            floor_y = self._floor_y_at(self.x)
            self.y = floor_y
            self.target_y = floor_y
            self._clamp_position()

    def set_active_window(self, win: Optional[ActiveWindowInfo]) -> None:
        self._active_window = win
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            self._perched_window = None
            return
        if self._perched_window is not None:
            if self.state == CatState.DRAGGED:
                self._perched_window = None
            elif self.state not in (CatState.FALLING, CatState.JUMP_AIR, CatState.JUMP_WINDUP):
                if not self._is_perched_window_intact(win):
                    self._drop_from_perched_window()
                else:
                    assert win is not None
                    self._perched_window = win
                    self.y = float(win.y)
                    if self.state not in (CatState.WALK, CatState.RUN):
                        self.target_y = float(win.y)
        if (
            self.state in (CatState.JUMP_WINDUP, CatState.JUMP_AIR)
            and self.jump_next_state == CatState.PERCH_WINDOW
            and not self._is_window_valid(win)
        ):
            self._pending_perch_window = None
            self.jump_next_state = CatState.SIT_IDLE
            self.jump_land_y = self._floor_y_at(self.target_x)

    def set_music_playing(self, playing: bool, track_title: str = "") -> None:
        was_playing = self._music_playing
        self._music_playing = bool(playing)
        self._music_track = str(track_title or "").strip()
        if self._music_playing and not was_playing:
            self._music_note_timer = min(self._music_note_timer, 0.7)
            self._music_vibe_cooldown = min(self._music_vibe_cooldown, 3.5)

    def set_local_hour(self, hour: Optional[int] = None) -> None:
        if hour is None:
            self._local_hour = datetime.datetime.now().hour
        else:
            self._local_hour = int(hour) % 24

    def reset_pomodoro(self) -> None:
        self._pomodoro_elapsed = 0.0

    def toss_ball(
        self,
        start_x: Optional[float] = None,
        start_y: Optional[float] = None,
        vx: Optional[float] = None,
        vy: Optional[float] = None,
    ) -> None:
        if self._is_hidden or self.state == CatState.PORTAL_ENTER:
            return
        scale = self.config.scale
        center_x = self.bounds.left + self.bounds.width * 0.5
        dir_sign = 1.0 if self.x <= center_x else -1.0
        bx = (
            float(start_x)
            if start_x is not None
            else max(self.bounds.left + 32.0, min(self.bounds.right - 32.0, self.x + dir_sign * 42.0 * scale))
        )
        bx = max(float(self.bounds.left + 16.0), min(float(self.bounds.right - 16.0), bx))
        floor_y = self._floor_y_at(bx) - 8.0 * scale
        by = (
            float(start_y)
            if start_y is not None
            else max(float(self.bounds.top + 32.0), min(floor_y, self.y - 96.0 * scale))
        )
        by = max(float(self.bounds.top + 16.0), min(floor_y, by))
        bvx = float(vx) if vx is not None else dir_sign * self.rng.uniform(280.0, 420.0) * scale
        bvy = float(vy) if vy is not None else -self.rng.uniform(340.0, 480.0) * scale
        self._note_user_activity(wake_if_afk=False)
        self.ball = YarnBallState(x=bx, y=by, vx=bvx, vy=bvy, active=True, ttl=18.0)
        self._ball_bat_cooldown = 0.16
        self._ball_pounce_cooldown = 0.15
        if self.state not in (CatState.DRAGGED, CatState.PORTAL_EXIT):
            self.energy = max(self.energy, 0.58)
            self._spawn_particles("sparkle", 2)
            self._set_speech("yarn~!", 1.3)
            self._chase_active_ball()

    def toss_treat(
        self,
        start_x: Optional[float] = None,
        start_y: Optional[float] = None,
        vx: Optional[float] = None,
        vy: Optional[float] = None,
    ) -> None:
        """Toss a crunchy fish treat onto the floor/desktop for Miku to chase and munch."""
        if self._is_hidden or self.state == CatState.PORTAL_ENTER:
            return
        self._note_user_activity(wake_if_afk=False)
        scale = self.config.scale
        dir_sign = 1.0 if self.x <= (self.bounds.left + self.bounds.width * 0.5) else -1.0
        tx = (
            float(start_x)
            if start_x is not None
            else (self.cursor_x if abs(self.cursor_x - self.x) > 48.0 * scale else self.x + dir_sign * 90.0 * scale)
        )
        tx = max(float(self.bounds.left + self.MARGIN_X), min(float(self.bounds.right - self.MARGIN_X), tx))
        floor_y = self._floor_y_at(tx) - 6.0 * scale
        ty = (
            float(start_y)
            if start_y is not None
            else max(float(self.bounds.top + self.MARGIN_TOP), min(floor_y, self.y - 72.0 * scale))
        )
        ty = max(float(self.bounds.top + 16.0), min(floor_y, ty))
        tvx = float(vx) if vx is not None else dir_sign * self.rng.uniform(70.0, 140.0) * scale
        tvy = float(vy) if vy is not None else -self.rng.uniform(160.0, 240.0) * scale
        self.treat = YarnBallState(x=tx, y=ty, vx=tvx, vy=tvy, active=True, ttl=16.0)
        if self.state not in (CatState.DRAGGED, CatState.PORTAL_EXIT):
            self.energy = max(self.energy, 0.55)
            self._emit_sound("chirp")
            self._spawn_particles("sparkle", 2)
            self._set_speech("snack! ♪", 1.5)
            self._chase_active_treat()

    def greet_on_launch(self) -> None:
        """Show a subtle time-aware greeting pill on desktop launch."""
        if self._is_morning():
            self._set_speech("morning~ ♪", 2.2)
        elif self._is_late_night():
            self._set_speech("late night~", 2.2)
        else:
            self._set_speech("nya~!", 1.8)

    def _note_user_activity(self, *, wake_if_afk: bool = True) -> None:
        self.afk_seconds = 0.0
        if wake_if_afk and self._afk_sleeping:
            self._afk_sleeping = False
            if self.state in (CatState.SLEEP, CatState.SLEEP_SETTLE):
                self._emit_sound("chirp")
                self._set_speech("welcome back~", 1.8)
                self._enter_state(CatState.SLEEP_WAKE, duration=0.6)

    def handle_ipc_command(self, cmd: str) -> None:
        action = str(cmd or "").strip().lower()
        if action in ("toggle_hide", "toggle", "hide_toggle"):
            self.toggle_portal_hide()
            return
        if action == "hide":
            self.start_portal_hide(reason="manual")
            return
        if action == "show":
            self.start_portal_show(target_cursor=True)
            return
        if self._is_hidden or self.state == CatState.PORTAL_ENTER:
            return
        if action == "toss":
            self.toss_ball()
            return
        if action == "treat":
            self.toss_treat()
            return
        if self.state == CatState.DRAGGED:
            return
        if action == "call":
            self.command_call_miku()
        elif action == "jam":
            self.command_miku_jam()
        elif action == "stretch":
            self.command_stretch()
        elif action == "sleep":
            self.command_sleep_on_taskbar()
        elif action == "play":
            self.command_play()
        elif action == "chase":
            self.command_chase_cursor()
        elif action == "walk":
            self.command_wake_and_walk()

    def set_cursor_pos(self, cx: float, cy: float, dt: float) -> None:
        self.prev_cursor_x = self.cursor_x
        self.prev_cursor_y = self.cursor_y
        self.cursor_x = cx
        self.cursor_y = cy
        if math.hypot(cx - self.prev_cursor_x, cy - self.prev_cursor_y) >= 3.0:
            self._note_user_activity()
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

    def _record_pet(self) -> int:
        self.config.total_pets += 1
        if self._on_pet_callback is not None:
            self._on_pet_callback()
        return self.config.total_pets

    def _trigger_mini_miku_easter_egg(self) -> None:
        self.energy = min(1.0, self.energy + 0.15)
        self._emit_sound("miku39")
        self._spawn_notes(3)
        self._spawn_hearts(2)
        self._set_speech(f"{self.config.pet_name}~ ♪", 1.8)
        self.squash_x, self.squash_y = 0.94, 1.08
        self._enter_state(CatState.REACT_MIKU, duration=1.8)

    def _maybe_trigger_pet_milestone(self, pets: int) -> bool:
        """Trigger the 39 ('Miku') or every-9th mini-Miku celebration if *pets* matches."""
        if pets % 39 == 0:
            self.recent_clicks.clear()
            self.energy = min(1.0, self.energy + 0.30)
            self._trigger_miku_celebration(f"{self.config.pet_name}! 39 ♪")
            return True
        if pets % 9 == 0:
            self.recent_clicks.clear()
            self._trigger_mini_miku_easter_egg()
            return True
        return False

    def on_click(self) -> None:
        if self._is_hidden or self.state in (CatState.DRAGGED, CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self._note_user_activity(wake_if_afk=False)
        self._afk_sleeping = False
        pets = self._record_pet()

        now = self.total_time
        self.recent_clicks = [t for t in self.recent_clicks if now - t < 2.2]
        self.recent_clicks.append(now)

        # Easter egg: 39 ("Mi-ku" in Japanese goroawase) & every 9th pet mini Miku
        if self._maybe_trigger_pet_milestone(pets):
            return

        if len(self.recent_clicks) >= 5:
            self.recent_clicks.clear()
            self._set_speech("hiss!", 1.1)
            self._enter_state(CatState.REACT_ANNOYED, duration=1.15)
            self.squash_x, self.squash_y = 1.10, 0.90
            return

        today = datetime.date.today()
        is_miku_day = (today.month == 3 and today.day == 9)

        if self.state in (CatState.SLEEP, CatState.SLEEP_SETTLE):
            self.energy = max(self.energy, 0.55)
            self._spawn_hearts(2)
            self._emit_sound("purr")
            self._set_speech("mrrp~", 1.2)
            self._enter_state(CatState.REACT_HAPPY, duration=1.4)
            self.squash_x, self.squash_y = 1.06, 0.94
            return

        self._spawn_hearts(3)
        if is_miku_day and self.rng.random() < 0.5:
            self._spawn_notes(2)
            self._set_speech("mew~ ♪", 1.5)
        elif self.rng.random() < 0.35:
            self._set_speech(self.rng.choice(["mew~", "purr...", "nya~"]), 1.3)

        self.click_reaction_toggle = not self.click_reaction_toggle
        self.squash_x, self.squash_y = 1.10, 0.90
        if self.click_reaction_toggle:
            self._emit_sound("purr")
            self._enter_state(CatState.REACT_HAPPY, duration=1.35)
        else:
            self._emit_sound("meow")
            self._enter_state(CatState.REACT_WAVE, duration=1.45)

    def _trigger_miku_celebration(self, line: str) -> None:
        self._emit_sound("miku39")
        self._spawn_hearts(4)
        self._spawn_notes(5)
        self._set_speech(line, 2.5)
        self.squash_x, self.squash_y = 0.90, 1.14
        self._enter_state(CatState.REACT_MIKU, duration=2.5)

    def on_double_click(self) -> None:
        if self._is_hidden or self.state in (CatState.DRAGGED, CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self._note_user_activity(wake_if_afk=False)
        self._afk_sleeping = False
        self.recent_clicks.clear()
        pets = self._record_pet()
        if self._maybe_trigger_pet_milestone(pets):
            return
        self._emit_sound("chirp")
        self._spawn_particles("sparkle", 3)
        self.energy = min(1.0, self.energy + 0.25)
        self._enter_state(CatState.PLAY, duration=self.rng.uniform(4.2, 6.0))

    def start_drag(self, pointer_x: float, pointer_y: float) -> None:
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self._note_user_activity(wake_if_afk=False)
        self._afk_sleeping = False
        self._drag_offset_x = self.x - pointer_x
        self._drag_offset_y = (self.y - 42.0 * self.config.scale) - pointer_y
        self.vx = 0.0
        self.vy = 0.0
        self._perched_window = None
        self._pending_perch_window = None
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
        win = self._active_window
        if self.config.roam_mode == "fullscreen" and self._is_window_valid(win):
            assert win is not None
            ledge_left, ledge_right = self._window_ledge_span(win)
            if (ledge_left - 14.0) <= self.x <= (ledge_right + 14.0) and abs(self.y - win.y) <= 18.0:
                self._perched_window = win
                self._last_perched_window_id = win.window_id
                self.y = float(win.y)
                self.vx = 0.0
                self.jump_next_state = CatState.PERCH_WINDOW
                self._enter_state(CatState.JUMP_LAND, duration=0.16)
                self.squash_x, self.squash_y = 1.12, 0.88
                return

        floor_y = self._floor_y_at(self.x)
        if self.y < floor_y - 4.0:
            self.vy = 40.0
            self.jump_land_y = floor_y
            self._enter_state(CatState.FALLING, duration=5.0)
        else:
            self.y = floor_y
            self.vx = 0.0
            self._enter_state(CatState.JUMP_LAND, duration=0.18)
            self.squash_x, self.squash_y = 1.15, 0.86

    # Explicit user menu triggers
    def command_play(self) -> None:
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self._spawn_particles("sparkle", 2)
        self._enter_state(CatState.PLAY, duration=5.2)

    def command_stretch(self) -> None:
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self._enter_state(CatState.STRETCH, duration=2.0)

    def command_sleep_on_taskbar(self) -> None:
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self._perched_window = None
        floor_y = self._floor_y_at(self.x)
        if abs(self.y - floor_y) <= 8.0:
            self.vx = 0.0
            self._enter_state(CatState.SLEEP_SETTLE, duration=2.4)
        else:
            self._jump_to(self.x, floor_y, next_state=CatState.SLEEP_SETTLE)

    def command_chase_cursor(self) -> None:
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self.chase_cooldown = 0.0
        self._start_chase()

    def command_wake_and_walk(self) -> None:
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self.energy = 0.85
        self._pick_roam_target()

    def command_call_miku(self) -> None:
        """Call Miku by name: perks up, bounds over near cursor, and waves with music notes."""
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self._perched_window = None
        self.energy = max(self.energy, 0.78)
        self.facing_right = self.cursor_x >= self.x
        self._emit_sound("chirp")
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
        if self._is_hidden or self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            return
        self._trigger_miku_celebration(f"{self.config.pet_name}! 39 ♪")

    # ------------------------------------------------------------------
    # Frame step
    # ------------------------------------------------------------------

    def step(self, dt: float) -> RenderSnapshot:
        dt = max(0.001, min(0.05, dt))
        self.total_time += dt
        self.chase_cooldown = max(0.0, self.chase_cooldown - dt)
        self._perch_cooldown = max(0.0, self._perch_cooldown - dt)
        self._ball_bat_cooldown = max(0.0, self._ball_bat_cooldown - dt)
        self._ball_pounce_cooldown = max(0.0, self._ball_pounce_cooldown - dt)
        if self.speech_text is not None:
            self.speech_timer += dt
            if self.speech_timer >= self.speech_duration:
                self.speech_text = None
                self.speech_timer = 0.0

        # Update floating particles (keeps fade-outs clean even right after hiding)
        if self.particles:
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

        if self._is_hidden:
            self.ball.active = False
            self.treat.active = False
            self._chasing_ball = False
            self._chasing_treat = False
            self.vx = 0.0
            self.vy = 0.0
            self.energy = min(1.0, self.energy + dt * 0.02)
            return self._build_snapshot(consume_sounds=True)

        self.anim_time += dt
        self.state_timer += dt

        # Relax squash/stretch smoothly toward (1, 1)
        relax = min(1.0, dt * 11.0)
        self.squash_x += (1.0 - self.squash_x) * relax
        self.squash_y += (1.0 - self.squash_y) * relax

        if self.state in (CatState.PORTAL_ENTER, CatState.PORTAL_EXIT):
            handler = self._state_handlers.get(self.state)
            if handler is not None:
                handler(dt)
            self._clamp_position()
            return self._build_snapshot(consume_sounds=True)

        # Energy drift (late night 23..5 drains slightly faster)
        drain_mult = 1.35 if self._is_late_night() else 1.0
        if self.state in (CatState.SLEEP, CatState.SLEEP_SETTLE):
            self.energy = min(1.0, self.energy + dt * 0.038)
        elif self.state in (CatState.RUN, CatState.CHASE, CatState.JUMP_AIR):
            self.energy = max(0.05, self.energy - dt * 0.025 * drain_mult)
        else:
            self.energy = max(0.10, self.energy - dt * 0.008 * drain_mult)

        # Active throwable yarn ball & treat physics
        self._step_ball(dt)
        self._step_treat(dt)

        # Pomodoro stretch reminder
        self._step_pomodoro(dt)

        # AFK auto-sleep after prolonged desktop inactivity
        self._step_afk_idle(dt)

        # Active window perch integrity check
        if (
            self._perched_window is not None
            and self.state not in (CatState.DRAGGED, CatState.FALLING, CatState.JUMP_AIR, CatState.JUMP_WINDUP)
            and not self._is_perched_window_intact(self._active_window)
        ):
            self._drop_from_perched_window()

        # MPRIS music-reactive vibing when calmly sitting/relaxed
        self._step_music_vibe(dt)

        # Ball / treat chase takes precedence over cursor chase when active
        if self.ball.active:
            self._maybe_chase_ball()
        elif self.treat.active:
            self._maybe_chase_treat()
        else:
            self._maybe_notice_cursor()

        prev_floor = self._floor_y_at(self.x)
        was_on_floor = self._perched_window is None and abs(self.y - prev_floor) <= 6.0

        # State update
        handler = self._state_handlers.get(self.state)
        if handler is not None:
            handler(dt)

        # Follow varying multi-monitor taskbar floor heights when moving along the taskbar
        if (
            was_on_floor
            and self._perched_window is None
            and self.state in (CatState.WALK, CatState.RUN, CatState.CHASE)
            and (
                self.config.roam_mode == "taskbar"
                or abs(self.target_y - self._floor_y_at(self.target_x)) <= 8.0
            )
        ):
            new_floor = self._floor_y_at(self.x)
            if new_floor > self.y + 18.0:
                self.jump_land_y = new_floor
                self.vy = 20.0
                self._enter_state(CatState.FALLING, duration=5.0)
            elif abs(new_floor - self.y) <= 18.0:
                self.y = new_floor

        self._clamp_position()
        return self._build_snapshot(consume_sounds=True)

    # ------------------------------------------------------------------
    # State transitions & behavior handlers
    # ------------------------------------------------------------------

    def _is_late_night(self) -> bool:
        return self._local_hour >= 23 or self._local_hour <= 5

    def _is_morning(self) -> bool:
        return 6 <= self._local_hour <= 10

    def _window_center_x(self, win: ActiveWindowInfo) -> float:
        return max(float(self.bounds.left), min(float(self.bounds.right - 1), win.x + win.width * 0.5))

    def _window_ledge_span(self, win: ActiveWindowInfo) -> Tuple[float, float]:
        ledge_left = max(float(self.bounds.left + self.MARGIN_X), float(win.x + 28))
        ledge_right = min(float(self.bounds.right - self.MARGIN_X), float(win.x + win.width - 28))
        return ledge_left, ledge_right

    def _is_window_valid(self, win: Optional[ActiveWindowInfo]) -> bool:
        if win is None or not getattr(self.config, "perch_on_windows", True):
            return False
        if win.width < 140 or win.height <= 0:
            return False
        if win.y < self.bounds.top + self.MARGIN_TOP:
            return False
        floor_y = self.bounds.taskbar_y_at(self._window_center_x(win))
        if win.y > floor_y - 50:
            return False
        ledge_left, ledge_right = self._window_ledge_span(win)
        return (ledge_right - ledge_left) >= 50.0

    def _is_perched_window_intact(self, win: Optional[ActiveWindowInfo]) -> bool:
        old = self._perched_window
        if old is None or not self._is_window_valid(win):
            return False
        assert win is not None
        if old.window_id != 0 and win.window_id != 0 and old.window_id != win.window_id:
            return False
        if abs(win.x - old.x) > 24 or abs(win.y - old.y) > 16 or abs(win.width - old.width) > 40:
            return False
        ledge_left, ledge_right = self._window_ledge_span(win)
        if self.x < ledge_left - 18.0 or self.x > ledge_right + 18.0:
            return False
        return True

    def _drop_from_perched_window(self) -> None:
        self._perched_window = None
        self._pending_perch_window = None
        self._perch_cooldown = 4.0
        self.vx = max(-140.0, min(140.0, self.vx * 0.4))
        self.vy = 25.0
        floor_y = self._floor_y_at(self.x)
        self.jump_land_y = floor_y
        if self.y < floor_y - 4.0:
            self._enter_state(CatState.FALLING, duration=5.0)
        else:
            self.y = floor_y
            self._enter_state(CatState.JUMP_LAND, duration=0.16)

    def _jump_to_window(self, win: ActiveWindowInfo) -> None:
        ledge_left, ledge_right = self._window_ledge_span(win)
        tx = self.rng.uniform(ledge_left, ledge_right)
        self._pending_perch_window = win
        self._perched_window = None
        self._jump_to(tx, float(win.y), next_state=CatState.PERCH_WINDOW)

    def _step_prop_physics(
        self,
        prop: YarnBallState,
        dt: float,
        *,
        restitution_y: float = 0.68,
        wall_bounce: float = 0.82,
        floor_offset: float = 8.0,
    ) -> None:
        if not prop.active:
            return
        prop.ttl -= dt
        if prop.ttl <= 0.0:
            prop.active = False
            prop.ttl = 0.0
            return

        scale = self.config.scale
        prop.vy += 1280.0 * dt
        prop.vx *= max(0.0, 1.0 - dt * 0.35)
        prop.x += prop.vx * dt
        prop.y += prop.vy * dt

        min_bx = float(self.bounds.left + 16.0)
        max_bx = float(self.bounds.right - 16.0)
        if prop.x < min_bx:
            prop.x = min_bx
            prop.vx = abs(prop.vx) * wall_bounce
        elif prop.x > max_bx:
            prop.x = max_bx
            prop.vx = -abs(prop.vx) * wall_bounce

        min_by = float(self.bounds.top + 16.0)
        if prop.y < min_by:
            prop.y = min_by
            prop.vy = abs(prop.vy) * 0.70

        floor_y = self._floor_y_at(prop.x) - floor_offset * scale
        if prop.y >= floor_y:
            prop.y = floor_y
            if abs(prop.vy) > 65.0:
                prop.vy = -abs(prop.vy) * restitution_y
                prop.vx *= 0.88
            else:
                prop.vy = 0.0
                prop.vx *= max(0.0, 1.0 - dt * 2.6)

    def _step_ball(self, dt: float) -> None:
        self._step_prop_physics(self.ball, dt, restitution_y=0.68, wall_bounce=0.82, floor_offset=8.0)

    def _step_treat(self, dt: float) -> None:
        self._step_prop_physics(self.treat, dt, restitution_y=0.35, wall_bounce=0.55, floor_offset=6.0)

    def _eat_treat(self) -> None:
        self.treat.active = False
        self.treat.ttl = 0.0
        self._chasing_treat = False
        self.vx = 0.0
        self.vy = 0.0
        self.energy = min(1.0, self.energy + 0.25)
        self.config.treats_fed = max(0, int(getattr(self.config, "treats_fed", 0))) + 1
        if self._on_treat_callback is not None:
            self._on_treat_callback()
        self.squash_x, self.squash_y = 1.08, 0.92
        self._emit_sound("purr")
        self._spawn_hearts(3)
        self._spawn_particles("sparkle", 2)
        self._set_speech("nom~ ♪", 1.8)
        self._enter_state(CatState.REACT_HAPPY, duration=1.5)

    def _chase_active_treat(self) -> None:
        if not self.treat.active or self.ball.active:
            return
        if self.state in (
            CatState.DRAGGED,
            CatState.FALLING,
            CatState.JUMP_WINDUP,
            CatState.JUMP_AIR,
            CatState.JUMP_LAND,
            CatState.REACT_ANNOYED,
            CatState.PORTAL_ENTER,
            CatState.PORTAL_EXIT,
        ):
            return
        self._chasing_treat = True
        self.facing_right = self.treat.x >= self.x
        if self._perched_window is not None:
            self._perched_window = None
            floor_y = self._floor_y_at(self.treat.x)
            if floor_y - self.y > 45.0 * self.config.scale:
                self._jump_to(self.treat.x, floor_y, next_state=CatState.CHASE)
                return
        if self.state != CatState.CHASE:
            self._enter_state(CatState.CHASE, duration=max(2.0, self.treat.ttl))

    def _maybe_chase_treat(self) -> None:
        if not self.treat.active or self.ball.active:
            return
        if self.state in (
            CatState.DRAGGED,
            CatState.FALLING,
            CatState.JUMP_WINDUP,
            CatState.JUMP_AIR,
            CatState.JUMP_LAND,
            CatState.REACT_ANNOYED,
            CatState.REACT_MIKU,
            CatState.PORTAL_ENTER,
            CatState.PORTAL_EXIT,
        ):
            return
        self._chase_active_treat()

    def _step_afk_idle(self, dt: float) -> None:
        if (
            self._is_hidden
            or self.ball.active
            or self.treat.active
            or self.state == CatState.DRAGGED
        ):
            return
        self.afk_seconds += dt
        if not getattr(self.config, "afk_sleep_enabled", True):
            return
        if self._afk_sleeping or self.afk_seconds < self.AFK_SLEEP_THRESHOLD:
            return
        idle_states = (
            CatState.SIT_IDLE,
            CatState.BLINK,
            CatState.LOOK_AROUND,
            CatState.LOOK_UP,
            CatState.BACK_VIEW,
            CatState.GROOM,
            CatState.LIE_RELAXED,
        )
        if self.state in idle_states and (self._perched_window is not None or self.config.allow_sleep_on_taskbar):
            self._afk_sleeping = True
            self.vx = 0.0
            self.vy = 0.0
            self._set_speech("afk nap~", 1.8)
            self._enter_state(CatState.SLEEP_SETTLE, duration=2.4)

    def _bat_yarn_ball(self) -> None:
        scale = self.config.scale
        self._ball_bat_cooldown = 0.45
        bat_dir = 1.0 if self.ball.x >= self.x else -1.0
        if self.ball.x < self.bounds.left + 140.0:
            bat_dir = 1.0
        elif self.ball.x > self.bounds.right - 140.0:
            bat_dir = -1.0
        self.ball.vx = bat_dir * self.rng.uniform(220.0, 380.0) * scale
        self.ball.vy = -self.rng.uniform(380.0, 560.0) * scale
        self.ball.y = min(self.ball.y, self._floor_y_at(self.ball.x) - 12.0 * scale)
        self.facing_right = bat_dir > 0.0
        self.vx *= 0.25
        self.squash_x, self.squash_y = 1.16, 0.86
        self._emit_sound("boing")
        self._spawn_particles("sparkle", 3)

    def _check_ball_bat(self) -> bool:
        if not self.ball.active or self._ball_bat_cooldown > 0.0:
            return False
        scale = self.config.scale
        cat_mid_y = self.y - 24.0 * scale
        dx = self.ball.x - self.x
        dy = self.ball.y - cat_mid_y
        if math.hypot(dx, dy) <= 52.0 * scale or (abs(dx) <= 44.0 * scale and abs(dy) <= 58.0 * scale):
            self._bat_yarn_ball()
            return True
        return False

    def _chase_active_ball(self) -> None:
        if not self.ball.active:
            return
        if self.state in (
            CatState.DRAGGED,
            CatState.FALLING,
            CatState.JUMP_WINDUP,
            CatState.JUMP_AIR,
            CatState.JUMP_LAND,
            CatState.REACT_ANNOYED,
            CatState.PORTAL_ENTER,
            CatState.PORTAL_EXIT,
        ):
            return
        self._chasing_ball = True
        self.facing_right = self.ball.x >= self.x
        if self._perched_window is not None:
            self._perched_window = None
            floor_y = self._floor_y_at(self.ball.x)
            if floor_y - self.y > 45.0 * self.config.scale:
                self._jump_to(self.ball.x, floor_y, next_state=CatState.CHASE)
                return
        if self.state != CatState.CHASE:
            self._enter_state(CatState.CHASE, duration=max(2.0, self.ball.ttl))

    def _maybe_chase_ball(self) -> None:
        if not self.ball.active:
            return
        if self.state in (
            CatState.DRAGGED,
            CatState.FALLING,
            CatState.JUMP_WINDUP,
            CatState.JUMP_AIR,
            CatState.JUMP_LAND,
            CatState.REACT_ANNOYED,
            CatState.REACT_MIKU,
            CatState.PLAY,
            CatState.PORTAL_ENTER,
            CatState.PORTAL_EXIT,
        ):
            return
        if self.state == CatState.STRETCH and self.speech_text == "stretch break~ ♪":
            return
        self._chase_active_ball()

    def _step_pomodoro(self, dt: float) -> None:
        pomo_mins = int(getattr(self.config, "pomodoro_minutes", 0) or 0)
        if pomo_mins <= 0:
            self._pomodoro_elapsed = 0.0
            return
        self._pomodoro_elapsed += dt
        if (
            self._pomodoro_elapsed >= pomo_mins * 60.0
            and not self._is_hidden
            and self.state not in (
                CatState.DRAGGED,
                CatState.FALLING,
                CatState.JUMP_WINDUP,
                CatState.JUMP_AIR,
                CatState.PORTAL_ENTER,
                CatState.PORTAL_EXIT,
            )
        ):
            self._trigger_pomodoro_break()

    def _trigger_pomodoro_break(self) -> None:
        self.reset_pomodoro()
        self._perched_window = None
        self.energy = max(self.energy, 0.72)
        self.facing_right = self.cursor_x >= self.x
        self._emit_sound("chirp")
        self._spawn_notes(2)
        self._set_speech("stretch break~ ♪", 3.2)
        tx, ty = self._chase_target_point()
        dist = math.hypot(tx - self.x, ty - self.y)
        if dist > 90.0 * self.config.scale:
            self._jump_to(tx, ty, next_state=CatState.STRETCH)
        else:
            self.vx = 0.0
            self.vy = 0.0
            self._enter_state(CatState.STRETCH, duration=2.2)

    def _step_music_vibe(self, dt: float) -> None:
        if not getattr(self.config, "mpris_reactive", True) or not self._music_playing:
            return
        if self.ball.active:
            return
        calm_states = (
            CatState.SIT_IDLE,
            CatState.LIE_RELAXED,
            CatState.PERCH_WINDOW,
            CatState.GROOM,
            CatState.BACK_VIEW,
        )
        if self.state not in calm_states:
            return

        self._music_note_timer -= dt
        if self._music_note_timer <= 0.0:
            self._music_note_timer = self.rng.uniform(1.5, 2.8)
            self._spawn_notes(1)

        self._music_vibe_cooldown -= dt
        if self._music_vibe_cooldown <= 0.0:
            self._music_vibe_cooldown = self.rng.uniform(8.0, 14.0)
            if self.state in (CatState.SIT_IDLE, CatState.LIE_RELAXED, CatState.PERCH_WINDOW) and self.rng.random() < 0.70:
                self._spawn_notes(2)
                self._enter_state(CatState.REACT_MIKU, duration=self.rng.uniform(1.8, 2.5))

    def _return_to_idle_state(self, duration: Optional[float] = None) -> None:
        dur = self.rng.uniform(1.6, 3.0) if duration is None else duration
        if self._perched_window is not None:
            self._enter_state(CatState.PERCH_WINDOW, duration=dur)
        else:
            self._enter_state(CatState.SIT_IDLE, duration=dur)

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
            CatState.PORTAL_ENTER,
            CatState.PORTAL_EXIT,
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
        tx = max(self.bounds.left + self.MARGIN_X, min(self.bounds.right - self.MARGIN_X, tx))
        floor_y = self._floor_y_at(tx)
        if self.config.roam_mode == "taskbar":
            ty = floor_y
        else:
            ty = min(floor_y, max(float(self.bounds.top + self.MARGIN_TOP), self.cursor_y + 22.0 * self.config.scale))
        return tx, ty

    def _start_chase(self) -> None:
        self._chasing_ball = False
        self.target_x, self.target_y = self._chase_target_point()
        self.facing_right = self.target_x >= self.x
        dy = self.target_y - self.y
        if self._perched_window is not None:
            win = self._perched_window
            ledge_left, ledge_right = self._window_ledge_span(win)
            if abs(self.target_y - win.y) > 40.0 * self.config.scale or self.target_x < ledge_left - 24.0 or self.target_x > ledge_right + 24.0:
                self._perched_window = None
        if self.config.roam_mode == "fullscreen" and dy < -95.0 * self.config.scale and abs(self.target_x - self.x) < 360.0:
            self._jump_to(self.target_x, self.target_y, next_state=CatState.CHASE)
        else:
            self._enter_state(CatState.CHASE, duration=self.rng.uniform(3.2, 5.5))

    def _pick_perched_idle_action(self, late_night: bool, morning: bool) -> None:
        win = self._perched_window
        if win is None or not self._is_perched_window_intact(self._active_window):
            self._drop_from_perched_window()
            return
        ledge_left, ledge_right = self._window_ledge_span(win)
        sleep_thresh = 0.48 if late_night else 0.34
        if self.energy < sleep_thresh or (late_night and self.rng.random() < 0.25):
            self._enter_state(CatState.SLEEP_SETTLE, duration=2.4)
            return
        if morning and self.rng.random() < 0.30:
            self._enter_state(CatState.STRETCH, duration=2.0)
            return
        roll = self.rng.random()
        if roll < 0.32:
            tx = self.rng.uniform(ledge_left, ledge_right)
            if abs(tx - self.x) < 40.0 and (ledge_right - ledge_left) > 90.0:
                tx = ledge_left if self.x > (ledge_left + ledge_right) * 0.5 else ledge_right
            self.target_x = tx
            self.target_y = float(win.y)
            self.facing_right = tx >= self.x
            self._enter_state(CatState.WALK, duration=6.0)
        elif roll < 0.48:
            self._enter_state(CatState.LIE_RELAXED, duration=self.rng.uniform(3.0, 5.5))
        elif roll < 0.62:
            self._enter_state(CatState.GROOM, duration=self.rng.uniform(2.2, 3.6))
        elif roll < 0.74:
            self._enter_state(CatState.LOOK_AROUND, duration=self.rng.uniform(1.8, 3.0))
        elif roll < 0.80:
            self._enter_state(CatState.STRETCH, duration=2.0)
        else:
            self._perched_window = None
            self._perch_cooldown = 8.0
            tx = self.rng.uniform(self.bounds.left + self.MARGIN_X, self.bounds.right - self.MARGIN_X)
            self._jump_to(tx, self._floor_y_at(tx), next_state=CatState.SIT_IDLE)

    def _pick_next_idle_or_roam(self) -> None:
        self.vx = 0.0
        late_night = self._is_late_night()
        morning = self._is_morning()

        if self._perched_window is not None:
            self._pick_perched_idle_action(late_night, morning)
            return

        on_taskbar = abs(self.y - self._floor_y_at(self.x)) <= 6.0
        sleep_thresh = 0.48 if late_night else 0.34

        # If tired & allowed to sleep on taskbar -> head to taskbar and nap
        if self.config.allow_sleep_on_taskbar and (self.energy < sleep_thresh or (late_night and self.rng.random() < 0.22)):
            if on_taskbar:
                self._enter_state(CatState.SLEEP_SETTLE, duration=2.4)
            else:
                tx = self.rng.uniform(self.bounds.left + self.MARGIN_X, self.bounds.right - self.MARGIN_X)
                self._jump_to(tx, self._floor_y_at(tx), next_state=CatState.SLEEP_SETTLE)
            return

        # Perch onto an active window titlebar ledge when available
        if (
            self.config.roam_mode == "fullscreen"
            and self._perch_cooldown <= 0.0
            and self._is_window_valid(self._active_window)
        ):
            win = self._active_window
            assert win is not None
            perch_prob = 0.55 if (self._last_perched_window_id != win.window_id) else (0.24 if self.config.calm_mode else 0.32)
            if self.rng.random() < perch_prob:
                self._jump_to_window(win)
                return

        if morning and self.rng.random() < (0.34 if self.config.calm_mode else 0.28):
            self._enter_state(CatState.STRETCH, duration=2.0)
            return

        roll = self.rng.random()
        if self.config.calm_mode:
            nap_cutoff = 0.48 if late_night else 0.34
            if roll < nap_cutoff:
                self._enter_state(CatState.SLEEP_SETTLE if on_taskbar else CatState.LIE_RELAXED, duration=2.4)
            elif roll < 0.62:
                self._enter_state(CatState.GROOM, duration=self.rng.uniform(2.5, 4.0))
            elif roll < 0.78:
                self._enter_state(CatState.STRETCH, duration=2.0)
            else:
                self._pick_roam_target()
            return

        if roll < 0.24:
            self._pick_roam_target()
        elif roll < 0.36:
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

    def _maybe_start_portal_hop(self, dest_x: float) -> bool:
        if (
            not getattr(self.config, "portal_monitor_hop", True)
            or not getattr(self.config, "portal_animation", True)
            or len(self.bounds.monitors) <= 1
            or self._is_hidden
        ):
            return False
        src_mon = self._monitor_for_x(self.x)
        raw_dst_mon = self._monitor_for_x(dest_x)
        dst_mon = raw_dst_mon or self._nearest_monitor_for_x(dest_x)
        if src_mon is None or dst_mon is None or src_mon == dst_mon:
            return False
        if (
            raw_dst_mon is not None
            and src_mon.taskbar_y == dst_mon.taskbar_y
            and abs(dest_x - self.x) <= 280.0
        ):
            return False
        mon_min_x = float(dst_mon.left + self.MARGIN_X)
        mon_max_x = float(dst_mon.right - self.MARGIN_X)
        if mon_min_x > mon_max_x:
            mon_min_x = mon_max_x = float(dst_mon.left + (dst_mon.right - dst_mon.left) * 0.5)
        clamped_x = max(mon_min_x, min(mon_max_x, dest_x))
        dest_y = float(self.bounds.taskbar_y_at(clamped_x))
        self._perched_window = None
        self._pending_perch_window = None
        self._hide_reason = "hop"
        self._hidden_by_fullscreen = False
        self._portal_hop_target = (clamped_x, dest_y)
        self._begin_portal_enter()
        return True

    def _pick_roam_target(self) -> None:
        if self._perched_window is not None:
            ledge_left, ledge_right = self._window_ledge_span(self._perched_window)
            tx = self.rng.uniform(ledge_left, ledge_right)
            self.target_x = tx
            self.target_y = float(self._perched_window.y)
            self.facing_right = tx >= self.x
            self._enter_state(CatState.WALK, duration=6.0)
            return

        min_x = self.bounds.left + self.MARGIN_X
        max_x = self.bounds.right - self.MARGIN_X
        tx = self.rng.uniform(min_x, max_x)
        if abs(tx - self.x) < 90.0:
            tx = min_x if self.x > (min_x + max_x) * 0.5 else max_x
        if self._maybe_start_portal_hop(tx):
            return
        floor_y_tx = self._floor_y_at(tx)
        floor_y_here = self._floor_y_at(self.x)

        if self.config.roam_mode == "fullscreen" and self.rng.random() < 0.42:
            # Explore a vertical band across the desktop, or return to taskbar
            if abs(self.y - floor_y_here) > 20.0 and self.rng.random() < 0.55:
                ty = floor_y_tx
            else:
                ty = self.rng.uniform(
                    self.bounds.top + max(self.MARGIN_TOP, int(self.bounds.height * 0.28)),
                    floor_y_tx,
                )
            if abs(ty - self.y) > 65.0:
                self._jump_to(tx, ty, next_state=CatState.WALK)
                return
            self.target_y = ty
        else:
            self.target_y = floor_y_tx if self.config.roam_mode == "taskbar" else min(floor_y_tx, self.y)

        self.target_x = tx
        self.facing_right = self.target_x >= self.x
        self._enter_state(CatState.WALK, duration=8.0)

    def _pick_run_target(self) -> None:
        self._perched_window = None
        min_x = self.bounds.left + self.MARGIN_X
        max_x = self.bounds.right - self.MARGIN_X
        tx = min_x + (max_x - min_x) * (0.12 if self.x > (min_x + max_x) * 0.5 else 0.88)
        tx += self.rng.uniform(-80.0, 80.0)
        tx = max(min_x, min(max_x, tx))
        if self._maybe_start_portal_hop(tx):
            return
        floor_y_tx = self._floor_y_at(tx)
        self.target_x = tx
        self.target_y = min(floor_y_tx, self.y) if self.config.roam_mode == "fullscreen" else floor_y_tx
        self.facing_right = self.target_x >= self.x
        self._enter_state(CatState.RUN, duration=5.5)

    def _pick_jump_target(self) -> None:
        self._perched_window = None
        min_x = self.bounds.left + self.MARGIN_X
        max_x = self.bounds.right - self.MARGIN_X
        hop_dx = self.rng.choice([-1.0, 1.0]) * self.rng.uniform(130.0, 290.0) * self.config.scale
        tx = max(min_x, min(max_x, self.x + hop_dx))
        if self._maybe_start_portal_hop(tx):
            return
        floor_y_tx = self._floor_y_at(tx)
        floor_y_here = self._floor_y_at(self.x)
        if self.config.roam_mode == "fullscreen":
            if abs(self.y - floor_y_here) > 40.0 and self.rng.random() < 0.5:
                ty = floor_y_tx
            else:
                ty = self.rng.uniform(
                    self.bounds.top + max(self.MARGIN_TOP, int(self.bounds.height * 0.25)),
                    floor_y_tx,
                )
        else:
            ty = floor_y_tx
        self._jump_to(tx, ty, next_state=CatState.SIT_IDLE)

    def _jump_to(self, tx: float, ty: float, next_state: CatState) -> None:
        if next_state != CatState.PERCH_WINDOW:
            self._perched_window = None
            self._pending_perch_window = None
        tx = max(self.bounds.left + self.MARGIN_X, min(self.bounds.right - self.MARGIN_X, tx))
        floor_y = self._floor_y_at(tx)
        ty = max(float(self.bounds.top + self.MARGIN_TOP), min(floor_y, ty))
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

    def _step_sitting_common(self, dt: float) -> None:
        self.vx *= max(0.0, 1.0 - dt * 12.0)
        self.next_blink_in -= dt
        scale = self.config.scale
        dx = self.cursor_x - self.x
        abs_dx = abs(dx)
        # Look up if cursor hovers high above the cat
        dy_cursor = self.cursor_y - (self.y - 48.0 * scale)
        if self.config.cursor_mode != "ignore" and dy_cursor < -95.0 * scale and abs_dx < 220.0 * scale:
            self.facing_right = dx >= 0.0
            self._enter_state(CatState.LOOK_UP, duration=self.rng.uniform(1.3, 2.3))
            return

        if (
            getattr(self.config, "head_tracking", True)
            and self.config.cursor_mode != "ignore"
            and (26.0 * scale) < abs_dx <= (440.0 * scale)
        ):
            self.facing_right = dx > 0.0

        if self.next_blink_in <= 0.0:
            self.next_blink_in = self.rng.uniform(2.6, 5.8)
            self._enter_state(CatState.BLINK, duration=0.45)
            return

        if self.state_timer >= self.state_duration:
            self._pick_next_idle_or_roam()

    def _step_sit_idle(self, dt: float) -> None:
        self._step_sitting_common(dt)

    def _step_perch_window(self, dt: float) -> None:
        if not self._is_perched_window_intact(self._active_window):
            self._drop_from_perched_window()
            return
        self._step_sitting_common(dt)

    def _step_blink(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.8, 3.6))

    def _step_look_around(self, dt: float) -> None:
        if self.config.cursor_mode != "ignore":
            dx = self.cursor_x - self.x
            if abs(dx) > 40.0:
                self.facing_right = dx > 0
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.4, 2.8))

    def _step_look_up(self, dt: float) -> None:
        if abs(self.cursor_x - self.x) > 15.0:
            self.facing_right = self.cursor_x >= self.x
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.5, 2.6))

    def _step_back_view(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.5, 2.5))

    def _step_groom(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.6, 3.0))

    def _step_lie_relaxed(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            sleep_thresh = 0.72 if self._is_late_night() else 0.55
            on_taskbar = abs(self.y - self._floor_y_at(self.x)) <= 8.0
            if (self._perched_window is not None or (self.config.allow_sleep_on_taskbar and on_taskbar)) and self.energy < sleep_thresh:
                self._enter_state(CatState.SLEEP_SETTLE, duration=2.2)
            else:
                self._return_to_idle_state(self.rng.uniform(1.4, 2.4))

    def _step_walk(self, dt: float) -> None:
        if self._perched_window is not None:
            ledge_left, ledge_right = self._window_ledge_span(self._perched_window)
            self.target_x = max(ledge_left, min(ledge_right, self.target_x))
            self.target_y = float(self._perched_window.y)
        speed = 112.0 * self.config.scale
        dx = self.target_x - self.x
        dy = self.target_y - self.y
        dist = math.hypot(dx, dy)
        if dist < 10.0 * self.config.scale or self.state_timer >= self.state_duration:
            self.vx = 0.0
            self.vy = 0.0
            self._return_to_idle_state(self.rng.uniform(1.6, 3.4))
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
        if self.ball.active:
            self._check_ball_bat()
        floor_y = self._floor_y_at(self.x)
        effective_land_y = min(self.jump_land_y, floor_y)
        if self.vy > 0.0 and self.y >= effective_land_y:
            if floor_y < self.jump_land_y and self.jump_next_state == CatState.PERCH_WINDOW:
                self._pending_perch_window = None
                self.jump_next_state = CatState.SIT_IDLE
            self.y = effective_land_y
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
                self._enter_state(CatState.CHASE, duration=max(3.5, self.ball.ttl if self.ball.active else 3.5))
            elif nxt == CatState.WALK:
                self._enter_state(CatState.WALK, duration=4.0)
            elif nxt == CatState.STRETCH:
                self._enter_state(CatState.STRETCH, duration=2.2)
            elif nxt == CatState.REACT_MIKU:
                self._enter_state(CatState.REACT_MIKU, duration=2.0)
            elif nxt == CatState.PERCH_WINDOW:
                win = self._pending_perch_window or self._active_window
                self._pending_perch_window = None
                if self._is_window_valid(win):
                    assert win is not None
                    self._perched_window = win
                    self._last_perched_window_id = win.window_id
                    self.y = float(win.y)
                    self._enter_state(CatState.PERCH_WINDOW, duration=self.rng.uniform(2.6, 4.4))
                else:
                    self._drop_from_perched_window()
            else:
                self._return_to_idle_state(self.rng.uniform(1.2, 2.6))

    def _step_falling(self, dt: float) -> None:
        self.vy += self.GRAVITY * dt
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.vx *= max(0.0, 1.0 - dt * 1.5)
        floor_y = self._floor_y_at(self.x)
        if self.y >= floor_y:
            self.y = floor_y
            self.vy = 0.0
            self.vx = 0.0
            self.squash_x, self.squash_y = 1.16, 0.85
            self._enter_state(CatState.JUMP_LAND, duration=0.20)

    def _step_stretch(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.6, 3.0))

    def _step_play(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.8, 3.2))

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

        if self.state_timer >= self.state_duration and self.energy > 0.88 and not self._afk_sleeping:
            self._enter_state(CatState.SLEEP_WAKE, duration=0.6)

    def _step_sleep_wake(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._enter_state(CatState.STRETCH, duration=2.0)

    def _step_chase_startle(self, dt: float) -> None:
        self.facing_right = self.cursor_x >= self.x
        if self.state_timer >= self.state_duration:
            self._start_chase()

    def _step_chase_ball(self, dt: float) -> None:
        self._chasing_ball = True
        scale = self.config.scale
        tx = max(self.bounds.left + self.MARGIN_X, min(self.bounds.right - self.MARGIN_X, self.ball.x))
        floor_y = self._floor_y_at(tx)
        if self.config.roam_mode == "taskbar":
            ty = floor_y
        else:
            ty = min(floor_y, max(float(self.bounds.top + self.MARGIN_TOP), self.ball.y + 12.0 * scale))
        self.target_x, self.target_y = tx, ty

        if self._check_ball_bat():
            return

        if (
            self.config.roam_mode == "fullscreen"
            and self.ball.y < self.y - 95.0 * scale
            and abs(self.ball.x - self.x) < 220.0 * scale
            and self._ball_pounce_cooldown <= 0.0
        ):
            self._ball_pounce_cooldown = 1.1
            pounce_y = max(float(self.bounds.top + self.MARGIN_TOP), min(floor_y, self.ball.y + 18.0 * scale))
            self._jump_to(tx, pounce_y, next_state=CatState.CHASE)
            return

        dx = tx - self.x
        dy = ty - self.y
        dist = math.hypot(dx, dy)
        if dist > 2.0:
            speed = 340.0 * scale
            target_vx = (dx / dist) * speed
            target_vy = (dy / dist) * speed * 0.72
            accel = 1300.0 * scale * dt
            self.vx += max(-accel, min(accel, target_vx - self.vx))
            self.vy += max(-accel, min(accel, target_vy - self.vy))
            if abs(self.vx) > 8.0:
                self.facing_right = self.vx > 0
        else:
            self.vx *= max(0.0, 1.0 - dt * 12.0)
            self.vy *= max(0.0, 1.0 - dt * 12.0)
        self.x += self.vx * dt
        self.y += self.vy * dt

    def _step_chase_treat(self, dt: float) -> None:
        self._chasing_treat = True
        scale = self.config.scale
        tx = max(self.bounds.left + self.MARGIN_X, min(self.bounds.right - self.MARGIN_X, self.treat.x))
        floor_y = self._floor_y_at(tx)
        ty = floor_y if self.config.roam_mode == "taskbar" else min(floor_y, max(float(self.bounds.top + self.MARGIN_TOP), self.treat.y + 8.0 * scale))
        self.target_x, self.target_y = tx, ty

        if math.hypot(self.treat.x - self.x, (self.treat.y - (self.y - 20.0 * scale))) <= 40.0 * scale or (
            abs(self.treat.x - self.x) <= 34.0 * scale and abs(self.treat.y - (self.y - 16.0 * scale)) <= 48.0 * scale
        ):
            self._eat_treat()
            return

        dx = tx - self.x
        dy = ty - self.y
        dist = math.hypot(dx, dy)
        if dist > 2.0:
            speed = 230.0 * scale
            target_vx = (dx / dist) * speed
            target_vy = (dy / dist) * speed * 0.72
            accel = 900.0 * scale * dt
            self.vx += max(-accel, min(accel, target_vx - self.vx))
            self.vy += max(-accel, min(accel, target_vy - self.vy))
            if abs(self.vx) > 6.0:
                self.facing_right = self.vx > 0
        self.x += self.vx * dt
        self.y += self.vy * dt

    def _step_chase(self, dt: float) -> None:
        if self.ball.active:
            self._step_chase_ball(dt)
            return

        if self._chasing_ball:
            self._chasing_ball = False
            self.vx = 0.0
            self.vy = 0.0
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.5, 2.8))
            return

        if self.treat.active:
            self._step_chase_treat(dt)
            return

        if self._chasing_treat:
            self._chasing_treat = False
            self.vx = 0.0
            self.vy = 0.0
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.5, 2.8))
            return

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
            self._return_to_idle_state(self.rng.uniform(1.6, 3.0))

    def _step_react_wave(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.6, 3.0))

    def _step_react_annoyed(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            # Sprints away playfully or turns its back!
            if self._perched_window is None and self.rng.random() < 0.55:
                self._pick_run_target()
            else:
                self._enter_state(CatState.BACK_VIEW, duration=2.2)

    def _step_react_miku(self, dt: float) -> None:
        if self.state_timer >= self.state_duration:
            self._return_to_idle_state(self.rng.uniform(1.8, 3.2))

    def _step_portal_enter(self, dt: float) -> None:
        t = self.state_timer
        if t >= 0.24 and not self._portal_sound_played:
            self._portal_sound_played = True
            self._emit_sound("portal_in")
            self._spawn_portal_sparkles(self._portal_x, self._portal_y, 5)
        if t >= self.state_duration:
            if (
                self._portal_hop_target is not None
                and not self._hidden_by_fullscreen
                and self._hide_reason != "manual"
            ):
                dest_x, dest_y = self._portal_hop_target
                self._portal_hop_target = None
                self.x = dest_x
                self.y = dest_y
                self.target_x = dest_x
                self.target_y = dest_y
                self._clamp_position()
                self._is_hidden = False
                self._begin_portal_exit()
            else:
                self._portal_hop_target = None
                self._is_hidden = True
                self.vx = 0.0
                self.vy = 0.0
                self.particles.clear()
                self.speech_text = None
                self.speech_timer = 0.0
                self.squash_x = 1.0
                self.squash_y = 1.0
                self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.8, 3.2))

    def _step_portal_exit(self, dt: float) -> None:
        t = self.state_timer
        if t >= 0.26 and not self._portal_sound_played:
            self._portal_sound_played = True
            self._emit_sound("portal_out")
            self._emit_sound("meow")
            self._spawn_portal_sparkles(self._portal_x, self._portal_y, 6)
            self._set_speech("tada~!", 1.35)
        if t >= self.state_duration:
            self.x = self._portal_start_x
            self.y = self._portal_start_y
            self.target_x = self.x
            self.target_y = self.y
            self.vx = 0.0
            self.vy = 0.0
            self.squash_x = 1.0
            self.squash_y = 1.0
            self._clamp_position()
            self._enter_state(CatState.SIT_IDLE, duration=self.rng.uniform(1.8, 3.2))

    # ------------------------------------------------------------------
    # Helpers & Snapshot mapping
    # ------------------------------------------------------------------

    @property
    def mood_label(self) -> str:
        if self._is_hidden:
            return "Hidden (Fullscreen)" if self._hidden_by_fullscreen else "Hidden in Portal"
        if self._perched_window is not None:
            if self.state in (CatState.SLEEP, CatState.SLEEP_SETTLE):
                return "Napping on Window"
            return "Perching on Window"
        if self.ball.active and self.state == CatState.CHASE:
            return "Chasing Yarn Ball"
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
            CatState.PERCH_WINDOW: "Perching on Window",
            CatState.PORTAL_ENTER: "Entering Portal...",
            CatState.PORTAL_EXIT: "Emerging from Portal!",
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

    def _spawn_portal_sparkles(self, cx: float, cy: float, count: int) -> None:
        s = self.config.scale
        for _ in range(count):
            angle = self.rng.uniform(0.0, 2.0 * math.pi)
            speed = self.rng.uniform(28.0, 72.0) * s
            self._append_particle(
                FloatingParticle(
                    kind="sparkle",
                    x=cx + self.rng.uniform(-16.0, 16.0) * s,
                    y=cy + self.rng.uniform(-22.0, 22.0) * s,
                    vx=math.cos(angle) * speed,
                    vy=math.sin(angle) * speed - 18.0 * s,
                    max_age=self.rng.uniform(0.65, 1.05),
                    size=s,
                )
            )

    @staticmethod
    def _portal_open_scale_alpha(p_open: float) -> Tuple[float, float]:
        p = max(0.0, min(1.0, p_open))
        portal_scale = min(1.15, max(0.0, (1.0 - (1.0 - p) ** 3) + 0.20 * math.sin(p * math.pi)))
        portal_alpha = max(0.0, min(1.0, p ** 0.75))
        return portal_scale, portal_alpha

    def _clamp_position(self) -> None:
        min_x = float(self.bounds.left + self.MARGIN_X)
        max_x = float(self.bounds.right - self.MARGIN_X)
        if min_x > max_x:
            min_x = max_x = float(self.bounds.left + self.bounds.width * 0.5)
        self.x = max(min_x, min(max_x, self.x))

        if (
            self._perched_window is not None
            and self.state not in (CatState.DRAGGED, CatState.FALLING, CatState.JUMP_WINDUP, CatState.JUMP_AIR)
        ):
            ledge_left, ledge_right = self._window_ledge_span(self._perched_window)
            if ledge_left <= ledge_right:
                self.x = max(ledge_left, min(ledge_right, self.x))

        min_y = float(self.bounds.top + self.MARGIN_TOP)
        max_y = self._floor_y_at(self.x)
        if min_y > max_y:
            min_y = max_y
        if self.state != CatState.DRAGGED:
            self.y = max(min_y, min(max_y, self.y))

    def _idle_or_head_track_frame(self, t: float) -> Tuple[str, int, bool]:
        """Select sitting frame, smoothly tracking cursor across turn_01..turn_03 when in range."""
        scale = self.config.scale
        dx = self.cursor_x - self.x
        abs_dx = abs(dx)
        if (
            getattr(self.config, "head_tracking", True)
            and self.config.cursor_mode != "ignore"
            and (26.0 * scale) < abs_dx <= (440.0 * scale)
        ):
            ratio = (abs_dx - 26.0 * scale) / (414.0 * scale)
            if ratio < 0.34:
                idx = 1
            elif ratio < 0.68:
                idx = 2
            else:
                idx = 3
            return "turn", idx, (dx > 0.0)

        cycle = [-1, -1, 0, 1, 2, 3, 2, 1]
        step = int(t * 2.2) % len(cycle)
        choice = cycle[step]
        if choice < 0:
            return "blink", 0, self.facing_right
        return "idle", choice, self.facing_right

    def _build_snapshot(self, consume_sounds: bool = False) -> RenderSnapshot:
        if self._is_hidden:
            sound_events: List[str] = []
            if consume_sounds and self._pending_sound_events:
                sound_events = list(self._pending_sound_events)
                self._pending_sound_events.clear()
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
                group="idle",
                frame_index=0,
                facing_right=self.facing_right,
                anchor_x=self.x,
                anchor_y=self.y,
                center_anchor=False,
                squash_x=1.0,
                squash_y=1.0,
                shadow_scale=1.0,
                shadow_alpha=0.0,
                state_name=self.state.name,
                particles=list(self.particles),
                extra_ball_offset=None,
                speech_text=self.speech_text,
                speech_alpha=speech_alpha,
                ball_pos=None,
                sound_events=sound_events,
                portal_active=False,
                portal_x=self._portal_x,
                portal_y=self._portal_y,
                portal_frame=0,
                portal_scale=0.0,
                portal_alpha=0.0,
                cat_alpha=0.0,
                is_hidden=True,
                hidden_by_fullscreen=self._hidden_by_fullscreen,
            )

        group = "blink"
        idx = 0
        facing_right = self.facing_right
        center_anchor = False
        sx = self.squash_x
        sy = self.squash_y
        anchor_x = self.x
        anchor_y = self.y
        shadow_scale = 1.0
        shadow_alpha = 0.22
        ball_offset: Optional[Tuple[float, float]] = None
        portal_active = False
        portal_x = self._portal_x
        portal_y = self._portal_y
        portal_frame = 0
        portal_scale = 1.0
        portal_alpha = 1.0
        cat_alpha = 1.0

        t = self.anim_time
        st = self.state

        if st in (CatState.SIT_IDLE, CatState.PERCH_WINDOW):
            group, idx, facing_right = self._idle_or_head_track_frame(t)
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
            height_above = max(0.0, self._floor_y_at(self.x) - self.y)
            fade = max(0.25, 1.0 - height_above / (380.0 * self.config.scale))
            shadow_scale = 0.9 * fade
            shadow_alpha = 0.20 * fade

        elif st == CatState.JUMP_LAND:
            group, idx = "jump", 4
            shadow_scale = 1.15

        elif st == CatState.FALLING:
            group, idx = "jump", 3
            height_above = max(0.0, self._floor_y_at(self.x) - self.y)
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
            if idx == 1 and not self.ball.active:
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

        elif st == CatState.PORTAL_ENTER:
            portal_active = True
            portal_frame = int(self.total_time * 12.0) % 6
            facing_right = self._portal_facing_right
            scale = self.config.scale
            if t < 0.24:
                p_open = max(0.0, min(1.0, t / 0.24))
                portal_scale, portal_alpha = self._portal_open_scale_alpha(p_open)
                group = "turn"
                idx = min(4, int(p_open * 4.99))
                anchor_x = self._portal_start_x
                anchor_y = self._portal_start_y
                center_anchor = False
                cat_alpha = 1.0
                if p_open > 0.6:
                    crouch = (p_open - 0.6) / 0.4
                    sx = 1.0 + 0.08 * crouch
                    sy = 1.0 - 0.08 * crouch
                else:
                    sx = 1.0
                    sy = 1.0
                shadow_scale = 1.0
                shadow_alpha = 0.22
            elif t < 0.80:
                p_in = max(0.0, min(1.0, (t - 0.24) / 0.56))
                portal_scale = min(1.15, 1.0 + 0.06 * math.sin(p_in * math.pi))
                portal_alpha = 1.0
                group = "jump"
                idx = 1 if p_in < 0.22 else (2 if p_in < 0.72 else 3)
                ease = p_in * p_in * (3.0 - 2.0 * p_in)
                arc_lift = math.sin(p_in * math.pi) * 28.0 * scale
                start_cy = self._portal_start_y - 48.0 * scale
                anchor_x = self._portal_start_x + (self._portal_x - self._portal_start_x) * ease
                anchor_y = start_cy + (self._portal_y - start_cy) * ease - arc_lift
                center_anchor = True
                cat_scale = max(0.06, 1.0 - 0.94 * (p_in ** 1.35))
                sx = cat_scale
                sy = cat_scale
                cat_alpha = max(0.0, min(1.0, 1.0 - (p_in ** 1.25)))
                shadow_alpha = max(0.0, 0.22 * (1.0 - p_in))
                shadow_scale = max(0.2, 1.0 - 0.8 * p_in)
            else:
                p_close = max(0.0, min(1.0, (t - 0.80) / 0.25))
                p_open = 1.0 - p_close
                portal_scale, portal_alpha = self._portal_open_scale_alpha(p_open)
                group = "jump"
                idx = 2
                anchor_x = self._portal_x
                anchor_y = self._portal_y
                center_anchor = True
                sx = 0.06
                sy = 0.06
                cat_alpha = 0.0
                shadow_alpha = 0.0
                shadow_scale = 0.2
            anchor_x = max(float(self.bounds.left), min(float(self.bounds.right), anchor_x))
            anchor_y = max(float(self.bounds.top), min(float(self.bounds.bottom), anchor_y))

        elif st == CatState.PORTAL_EXIT:
            portal_active = True
            portal_frame = int(self.total_time * 12.0) % 6
            facing_right = self._portal_facing_right
            scale = self.config.scale
            if t < 0.26:
                p_open = max(0.0, min(1.0, t / 0.26))
                portal_scale, portal_alpha = self._portal_open_scale_alpha(p_open)
                group = "jump"
                idx = 2
                anchor_x = self._portal_x
                anchor_y = self._portal_y
                center_anchor = True
                sx = 0.06
                sy = 0.06
                cat_alpha = 0.0
                shadow_alpha = 0.0
                shadow_scale = 0.2
            elif t < 0.78:
                p_cat = max(0.0, min(1.0, (t - 0.26) / 0.52))
                p_rev = 1.0 - p_cat
                portal_scale = min(1.15, 1.0 + 0.06 * math.sin(p_cat * math.pi))
                portal_alpha = 1.0
                group = "jump"
                idx = 1 if p_cat < 0.35 else (2 if p_cat < 0.80 else 3)
                ease_out = 1.0 - (p_rev * p_rev * (3.0 - 2.0 * p_rev))
                arc_lift = math.sin(p_cat * math.pi) * 28.0 * scale
                end_cy = self._portal_start_y - 48.0 * scale
                anchor_x = self._portal_x + (self._portal_start_x - self._portal_x) * ease_out
                anchor_y = self._portal_y + (end_cy - self._portal_y) * ease_out - arc_lift
                center_anchor = True
                cat_scale = max(0.06, 1.0 - 0.94 * (p_rev ** 1.35))
                sx = cat_scale
                sy = cat_scale
                cat_alpha = max(0.0, min(1.0, 1.0 - (p_rev ** 1.25)))
                shadow_alpha = max(0.0, 0.22 * p_cat)
                shadow_scale = 0.2 + 0.8 * p_cat
            else:
                p_close = max(0.0, min(1.0, (t - 0.78) / 0.24))
                p_open = 1.0 - p_close
                portal_scale, portal_alpha = self._portal_open_scale_alpha(p_open)
                if p_close < 0.42:
                    group, idx = "jump", 4
                else:
                    group, idx = "idle", 0
                anchor_x = self._portal_start_x
                anchor_y = self._portal_start_y
                center_anchor = False
                land_spring = max(0.0, 1.0 - p_close * 2.4)
                sx = 1.0 + 0.12 * land_spring
                sy = 1.0 - 0.10 * land_spring
                cat_alpha = 1.0
                shadow_alpha = 0.22
                shadow_scale = 1.0 + 0.12 * land_spring
            anchor_x = max(float(self.bounds.left), min(float(self.bounds.right), anchor_x))
            anchor_y = max(float(self.bounds.top), min(float(self.bounds.bottom), anchor_y))

        speech_alpha = 0.0
        if self.speech_text is not None:
            p = self.speech_timer / max(0.01, self.speech_duration)
            if p < 0.15:
                speech_alpha = p / 0.15
            elif p > 0.75:
                speech_alpha = max(0.0, (1.0 - p) / 0.25)
            else:
                speech_alpha = 1.0

        sound_events: List[str] = []
        if consume_sounds and self._pending_sound_events:
            sound_events = list(self._pending_sound_events)
            self._pending_sound_events.clear()

        ball_pos = (self.ball.x, self.ball.y) if self.ball.active else None
        treat_pos = (self.treat.x, self.treat.y) if self.treat.active else None
        if not getattr(self.config, "ground_shadow_enabled", True):
            shadow_alpha = 0.0

        return RenderSnapshot(
            group=group,
            frame_index=idx,
            facing_right=facing_right,
            anchor_x=anchor_x,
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
            ball_pos=ball_pos,
            treat_pos=treat_pos,
            sound_events=sound_events,
            portal_active=portal_active,
            portal_x=portal_x,
            portal_y=portal_y,
            portal_frame=portal_frame,
            portal_scale=portal_scale,
            portal_alpha=portal_alpha,
            cat_alpha=cat_alpha,
            is_hidden=self._is_hidden,
            hidden_by_fullscreen=self._hidden_by_fullscreen,
        )
