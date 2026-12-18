"""Lossy, explicit projection of the brain's feelings onto the body presets.

The brain has fourteen named moods and additive, coexisting affects. Body API
0.3.0 exposes six discrete MetaHuman presets and ignores intensity. This module
keeps the source affect intact in the plan and chooses one defensible preset;
it never claims that the body reproduced the full feeling.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .contracts import clamp


BODY_EMOTIONS = ("idle", "happy", "sad", "fear", "surprise", "anger")

# Primary path: the Chinese display name carried by mind.outward()["name"].
BY_NAME = {
    "平静": "idle",
    "亲近": "happy",
    "欣喜": "happy",
    "好奇": "idle",
    "担心": "sad",
    "难过": "sad",
    "困惑": "idle",
    "不耐烦": "anger",
    "生气": "anger",
    "惊讶": "surprise",
    "不安": "fear",
    "疲倦": "sad",
    "慌张": "fear",
    "害怕": "fear",
}

# Fallback for a future brain that renames the Chinese labels but keeps the
# current voice-style expression codes.
BY_EXPRESSION = {
    "soft": "idle",
    "warm": "happy",
    "joy": "happy",
    "curious": "idle",
    "concern": "sad",
    "sad": "sad",
    "puzzled": "idle",
    "impatient": "anger",
    "firm": "anger",
    "surprise": "surprise",
    "rest": "idle",
    "startle": "fear",
    "fear": "fear",
}


@dataclass(frozen=True)
class EmotionPlan:
    body_label: str
    fade_seconds: float
    intensity: float
    source_name: str
    source_expression: str
    blend: dict[str, float]
    fallback: bool

    def detail(self) -> str:
        origin = self.source_name or self.source_expression or "unknown"
        return f"expression:{origin}->{self.body_label}"


def plan_emotion(
    args: dict[str, Any], *,
    fade_min: float = 0.25, fade_max: float = 0.60,
) -> EmotionPlan:
    name = args.get("name")
    name = name.strip() if isinstance(name, str) else ""
    expression = args.get("expression")
    expression = expression.strip().lower() if isinstance(expression, str) else ""
    intensity = clamp(
        float(args["intensity"])
        if type(args.get("intensity")) in (int, float) else 0.5
    )
    raw_blend = args.get("blend")
    blend: dict[str, float] = {}
    if isinstance(raw_blend, dict):
        for key, value in raw_blend.items():
            if isinstance(key, str) and type(value) in (int, float):
                blend[key] = round(clamp(float(value)), 3)

    fallback = False
    label = BY_NAME.get(name)
    if label is None:
        label = BY_EXPRESSION.get(expression)
    if label is None:
        fallback = True
        label = "idle"

    # Body 0.3.0 cannot apply intensity. Use it only to select a respectful
    # transition duration; it is still passed to the body? No: the adapter does
    # not send a parameter the body explicitly says it ignores.
    fade = 0.45 if label == "idle" else fade_min + (fade_max - fade_min) * (1.0 - intensity)
    fade = round(min(fade_max, max(0.0, fade)), 3)
    return EmotionPlan(
        body_label=label,
        fade_seconds=fade,
        intensity=intensity,
        source_name=name,
        source_expression=expression,
        blend=blend,
        fallback=fallback,
    )
