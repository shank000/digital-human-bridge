"""Small, dependency-free copies of the two wire contracts the bridge uses."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any, Literal


RECEIPT_STATUSES = ("done", "failed", "interrupted", "deferred")


class ContractError(ValueError):
    """An upstream message does not match the reviewed wire contract."""


@dataclass(frozen=True)
class BrainAction:
    """One row from the brain's `actions` table, as sent by /ws/motion."""

    id: int
    kind: str
    args: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"
    at: float = 0.0

    @classmethod
    def from_json(cls, raw: Any) -> "BrainAction":
        if not isinstance(raw, dict):
            raise ContractError("action must be an object")
        action_id = raw.get("id")
        if type(action_id) is not int or action_id <= 0:
            raise ContractError("action id must be a positive integer")
        kind = raw.get("kind")
        if not isinstance(kind, str) or not kind or len(kind) > 32:
            raise ContractError("action kind must be a short string")
        args = raw.get("args", {})
        if not isinstance(args, dict):
            raise ContractError("action args must be an object")
        at = raw.get("at", 0.0)
        if type(at) not in (int, float) or not math.isfinite(at):
            raise ContractError("action timestamp must be finite")
        status = raw.get("status", "pending")
        if status != "pending":
            # /ws/motion is documented to send pending rows only. Refuse a
            # malformed/foreign frame instead of re-running a finished action.
            raise ContractError("only pending actions may be dispatched")
        return cls(id=action_id, kind=kind, args=dict(args), status="pending", at=float(at))


@dataclass(frozen=True)
class Receipt:
    action_id: int
    status: Literal["done", "failed", "interrupted", "deferred"]
    detail: str = ""
    playback: dict[str, int | bool] | None = None

    def __post_init__(self) -> None:
        if type(self.action_id) is not int or self.action_id <= 0:
            raise ContractError("receipt action_id must be positive")
        if self.status not in RECEIPT_STATUSES:
            raise ContractError(f"bad receipt status: {self.status!r}")
        if not isinstance(self.detail, str) or len(self.detail) > 120:
            raise ContractError("receipt detail must be at most 120 characters")

    def to_json(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "action_id": self.action_id,
            "status": self.status,
            "detail": self.detail,
        }
        if self.playback is not None:
            value["playback"] = self.playback
        return value


def parse_action_message(payload: Any) -> list[BrainAction]:
    """Parse one /ws/motion frame and return actions in ascending id order."""
    if not isinstance(payload, dict):
        raise ContractError("motion frame must be an object")
    raw_actions = payload.get("actions")
    if not isinstance(raw_actions, list):
        raise ContractError("motion frame is missing actions[]")
    if len(raw_actions) > 120:
        raise ContractError("motion frame carries more than 120 actions")
    actions = [BrainAction.from_json(item) for item in raw_actions]
    actions.sort(key=lambda item: item.id)
    if len({item.id for item in actions}) != len(actions):
        raise ContractError("motion frame contains duplicate action ids")
    return actions


# These are the actions produced by the pinned brain's host code. The bridge
# handles a reviewed subset and fails closed for everything else.
KNOWN_BRAIN_ACTION_KINDS = frozenset({
    "gaze", "gesture", "expression", "speak", "sing", "stop",
    "murmur", "breath", "lamp",
})


_DETAIL_BAD = re.compile(r"[\x00-\x1f\x7f]")


def clean_detail(text: str) -> str:
    """Make a safe, bounded receipt detail (the brain schema allows 120 chars)."""
    text = _DETAIL_BAD.sub(" ", str(text)).strip()
    return text[:120]


def as_float(value: Any, default: float = 0.0) -> float:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return default


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return min(high, max(low, value))
