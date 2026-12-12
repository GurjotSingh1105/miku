"""Sprite manifest and frame geometry loader (framework-agnostic)."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple


@dataclass(frozen=True)
class SpriteFrameMeta:
    group: str
    index: int
    path: Path
    width: int
    height: int
    pivot_x: int
    baseline_y: int
    anchor_mode: str  # "bottom" or "center"
    input_rects: Tuple[Tuple[int, int, int, int], ...]
    render_scale: float = 1.0

    @property
    def logical_width(self) -> float:
        return self.width * self.render_scale

    @property
    def logical_height(self) -> float:
        return self.height * self.render_scale

    def get_pivot_x(self, facing_right: bool) -> int:
        return (self.width - self.pivot_x) if facing_right else self.pivot_x

    def get_input_rects(self, facing_right: bool) -> List[Tuple[int, int, int, int]]:
        if not facing_right:
            return list(self.input_rects)
        return [
            (self.width - (x + w), y, w, h)
            for (x, y, w, h) in self.input_rects
        ]

    def draw_origin(
        self,
        anchor_x: float,
        anchor_y: float,
        facing_right: bool,
        scale: float = 1.0,
        squash_x: float = 1.0,
        squash_y: float = 1.0,
        center_anchor: bool = False,
    ) -> Tuple[int, int, int, int]:
        """
        Compute screen-space (left, top, draw_w, draw_h) so the cat's feet
        (baseline_y) or mid-air center (when dragged) sit seamlessly on (anchor_x, anchor_y)
        without popping when frame dimensions change.
        """
        eff = scale * self.render_scale
        draw_w = max(1, int(round(self.width * eff * squash_x)))
        draw_h = max(1, int(round(self.height * eff * squash_y)))
        px = self.get_pivot_x(facing_right) * eff * squash_x
        if center_anchor:
            py = (self.height * 0.5) * eff * squash_y
        else:
            py = self.baseline_y * eff * squash_y
        left = int(round(anchor_x - px))
        top = int(round(anchor_y - py))
        return left, top, draw_w, draw_h


class SpriteLibrary:
    """Loads extracted PNG metadata from assets/frames/manifest.json."""

    def __init__(self, assets_dir: Path | None = None) -> None:
        if assets_dir is None:
            bundle_root = getattr(sys, "_MEIPASS", None)
            if bundle_root is not None:
                assets_dir = Path(bundle_root) / "assets"
            else:
                assets_dir = Path(__file__).resolve().parent.parent / "assets"
        self.assets_dir = assets_dir
        self.frames_dir = assets_dir / "frames"
        self.manifest_path = self.frames_dir / "manifest.json"
        if not self.manifest_path.exists():
            raise FileNotFoundError(
                f"Sprite manifest missing at {self.manifest_path}. "
                "Run tools/extract_sprites.py first."
            )

        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        default_render_scale = max(0.1, float(data.get("render_scale", 1.0)))
        self.groups: Dict[str, List[SpriteFrameMeta]] = {}
        for group_name, entries in data["groups"].items():
            frames: List[SpriteFrameMeta] = []
            for idx, entry in enumerate(entries):
                rects = tuple(tuple(int(v) for v in r) for r in entry.get("input_rects", []))
                frames.append(
                    SpriteFrameMeta(
                        group=group_name,
                        index=idx,
                        path=self.frames_dir / entry["file"],
                        width=int(entry["width"]),
                        height=int(entry["height"]),
                        pivot_x=int(entry["pivot_x"]),
                        baseline_y=int(entry["baseline_y"]),
                        anchor_mode=str(entry.get("anchor_mode", "bottom")),
                        input_rects=rects,
                        render_scale=max(0.1, float(entry.get("render_scale", default_render_scale))),
                    )
                )
            self.groups[group_name] = frames

    def get(self, group: str, index: int) -> SpriteFrameMeta:
        frames = self.groups[group]
        return frames[index % len(frames)]

    def count(self, group: str) -> int:
        return len(self.groups[group])

    @property
    def tray_icon_path(self) -> Path:
        return self.assets_dir / "tray_icon.png"
