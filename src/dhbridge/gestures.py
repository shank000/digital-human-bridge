"""Translation of brain gesture names to body API 0.3.0 actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .contracts import as_float


DIRECT = {
    "nod": "nod",
    "shake": "shake_head",
    "wave": "wave",
    "offer": "offer_hand",
    # Future/alternate brain spellings from the body vocabulary.
    "shake_head": "shake_head",
    "offer_hand": "offer_hand",
}

# Intentional no-ops: the body's natural idle and the bridge's gaze policy
# already cover these; there is no corresponding motor command in API 0.3.0.
NOOP = frozenset({"listen", "blink", "pause", "look"})

UNSUPPORTED = {
    "smile": "smile is folded into the expression channel; no separate body gesture",
    "tilt": "head tilt has no reviewed body action",
    "heart": "heart gesture has no reviewed body action",
    "bow": "bow has no reviewed body action",
    "shrug": "shrug has no reviewed body action",
    "yawn": "yawn has no reviewed body action",
}


@dataclass(frozen=True)
class GesturePlan:
    source: str
    mode: Literal["play", "noop", "unsupported"]
    body_name: str = ""
    detail: str = ""
    duration_hint: float = 0.0


def plan_gesture(args: dict[str, Any], *, speed: float = 1.0) -> GesturePlan:
    name = args.get("name")
    name = name.strip() if isinstance(name, str) else ""
    duration = max(0.0, as_float(args.get("duration"), 0.0) / max(speed, 1e-9))
    if name in DIRECT:
        mapped = DIRECT[name]
        return GesturePlan(name, "play", mapped, f"gesture:{name}->{mapped}", duration)
    if name in NOOP:
        return GesturePlan(name, "noop", detail=f"noop:{name}")
    reason = UNSUPPORTED.get(name, "unknown gesture")
    return GesturePlan(name, "unsupported", detail=f"unsupported_gesture:{name} ({reason})")


def plan_gaze(args: dict[str, Any], *, mode: str = "ignore") -> "GazePlan":
    target = args.get("target")
    target = target if isinstance(target, str) else "unknown"
    if mode == "ignore":
        return GazePlan("ignore", target, detail=f"noop:gaze:{target[:24]}")
    if args.get("frame") == "screen":
        return GazePlan("ignore", target, detail="noop:gaze:screen_is_not_a_range")
    xyz = args.get("xyz")
    if not isinstance(xyz, (list, tuple)) or len(xyz) != 3 or not all(
        type(value) in (int, float) and value == value
        and abs(value) != float("inf") for value in xyz
    ):
        return GazePlan("ignore", target, detail="noop:gaze:no_position")
    right, _up, forward = (float(value) for value in xyz)
    # brain world.look(): x=right, y=up, z=forward, in metres. body stage:
    # X=forward, Y=right, in centimetres (only safe after assuming a common
    # origin and initial facing; the README explains this limitation).
    return GazePlan(
        "face_target", target, x_cm=round(forward * 100.0, 1),
        y_cm=round(right * 100.0, 1), detail=f"gaze:{target[:24]}->face_target",
    )


@dataclass(frozen=True)
class GazePlan:
    mode: Literal["ignore", "face_target"]
    target: str
    x_cm: float = 0.0
    y_cm: float = 0.0
    detail: str = ""
