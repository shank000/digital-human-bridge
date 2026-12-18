"""Build a brain TTS request and decode its NDJSON PCM stream for the body."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import json
from typing import Any, Iterable

from .contracts import BrainAction, as_float, clamp


DEFAULT_RATE = 24000
MAX_BODY_SECONDS = 120.0


class SpeechDecodeError(ValueError):
    """The brain's voice stream was incomplete or invalid."""


@dataclass(frozen=True)
class VoiceAudio:
    sample_rate: int
    pcm: bytes

    @property
    def seconds(self) -> float:
        return len(self.pcm) / (2.0 * self.sample_rate)


_COPY_FIELDS = (
    "rests", "color", "rhythm", "beat", "accent", "accent_width", "hold",
    "blend", "nuance", "reserved", "strength", "pace", "drowsiness",
    "settle", "schedule_pause",
)


def _finite(value: Any) -> bool:
    return type(value) in (int, float) and abs(value) != float("inf") and value == value


def build_speech_request(action: BrainAction, *, voice_id: str = "") -> dict[str, Any]:
    """Return the documented /api/voice/stream payload for a `speak` action.

    Only delivery metadata with the known meaning is copied. The action id is
    the authority binding: the brain refuses to synthesize this line after the
    speech action is no longer current.
    """
    if action.kind != "speak":
        raise ValueError("only speak actions carry a non-performance voice request")
    text = action.args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("speak action has no text")
    if len(text) > 420:
        raise ValueError("speak action text exceeds the brain voice contract")
    delivery = action.args.get("delivery")
    delivery = delivery if isinstance(delivery, dict) else {}
    mood = delivery.get("name", action.args.get("mood", "平静"))
    mood = mood.strip()[:12] if isinstance(mood, str) else "平静"
    request: dict[str, Any] = {
        "text": text,
        "mood": mood or "平静",
        "intensity": round(clamp(as_float(delivery.get("intensity"), 0.0)), 3),
        "speech_action": action.id,
        "cues": False,
        "timing": False,
    }
    for key in _COPY_FIELDS:
        if key in delivery and delivery[key] is not None:
            request[key] = delivery[key]
    # Guard the two fields that could make Pydantic reject the whole request.
    if "beat" in request and not isinstance(request["beat"], dict):
        request.pop("beat", None)
    if "rests" in request:
        request["rests"] = [
            value for value in request["rests"][:3]
            if type(value) is int and 0 <= value <= 419
        ] if isinstance(request["rests"], list) else []
    if "strength" in request:
        request["strength"] = round(clamp(as_float(request["strength"], 1.0), 0.0, 1.3), 3)
    if "intensity" in request and not _finite(delivery.get("intensity", 0.0)):
        request["intensity"] = 0.0
    if voice_id:
        request["voice_id"] = voice_id
    return request


def decode_voice_ndjson(
    lines: Iterable[str], *, sample_rate: int = DEFAULT_RATE,
) -> VoiceAudio:
    """Accumulate the brain's `{"pcm": base64}` NDJSON frames.

    The endpoint's final `{"done": true}` is mandatory: a dropped connection is
    not a successful utterance. Optional cue frames and timing marks are ignored
    by this v1 body because Unreal receives audio, not the browser animation data.
    """
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 48000:
        raise SpeechDecodeError("sample rate outside the body's 8000..48000 contract")
    pcm = bytearray()
    done = False
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        try:
            frame = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SpeechDecodeError("voice stream is not valid NDJSON") from exc
        if not isinstance(frame, dict):
            raise SpeechDecodeError("voice stream frame must be an object")
        if frame.get("error"):
            raise SpeechDecodeError(str(frame["error"])[:200])
        if "pcm" in frame:
            try:
                chunk = base64.b64decode(frame["pcm"], validate=True)
            except (binascii.Error, ValueError, TypeError) as exc:
                raise SpeechDecodeError("voice stream contains invalid base64 PCM") from exc
            if not chunk or len(chunk) % 2:
                raise SpeechDecodeError("voice stream contains empty or odd-sized PCM")
            pcm += chunk
        if frame.get("done") is True:
            done = True
    if not done:
        raise SpeechDecodeError("voice stream ended without done:true")
    if not pcm:
        raise SpeechDecodeError("voice stream contained no audio")
    if len(pcm) > int(MAX_BODY_SECONDS * sample_rate * 2):
        raise SpeechDecodeError("voice stream exceeds the body's 120 second limit")
    return VoiceAudio(sample_rate=sample_rate, pcm=bytes(pcm))


def split_pcm(pcm: bytes, sample_rate: int, chunk_seconds: float = 0.4) -> list[str]:
    """Return non-empty, whole-sample-aligned base64 chunks for speak_audio."""
    if not pcm or len(pcm) % 2:
        raise ValueError("PCM must be non-empty and contain whole 16-bit samples")
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 48000:
        raise ValueError("sample rate outside the body contract")
    if not 0.1 <= chunk_seconds <= 1.0:
        raise ValueError("chunk_seconds must be in 0.1..1.0")
    size = max(2, int(int(sample_rate * chunk_seconds) * 2 / 2) * 2)
    return [
        base64.b64encode(pcm[start:start + size]).decode("ascii")
        for start in range(0, len(pcm), size)
    ]
