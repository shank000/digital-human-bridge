import base64
import json
import math

import pytest

from dhbridge.contracts import BrainAction
from dhbridge.speech import (
    SpeechDecodeError, build_speech_request, decode_voice_ndjson, split_pcm,
)


def speak_action(**args):
    base = {"text": "你好，我是数字人。", "delivery": {"name": "欣喜", "intensity": 0.8}}
    base.update(args)
    return BrainAction(9, "speak", base)


def frames(*objects):
    return [json.dumps(obj, ensure_ascii=False) for obj in objects]


def test_request_binds_action_id_and_uses_delivery_not_arbitrary_fields():
    request = build_speech_request(speak_action(delivery={
        "name": "难过", "intensity": 0.83, "rests": [2, 8, 500, "x"],
        "color": "轻声", "strength": 99, "pace": 0.95, "beat": {"cut": 3, "seconds": 0.5},
        "unknown": "not copied",
    }))
    assert request["text"] == "你好，我是数字人。"
    assert request["mood"] == "难过" and request["speech_action"] == 9
    assert request["intensity"] == 0.83 and request["rests"] == [2, 8]
    assert request["strength"] == 1.3 and request["pace"] == 0.95
    assert "unknown" not in request and "voice_id" not in request
    assert build_speech_request(speak_action(), voice_id="tide")["voice_id"] == "tide"


def test_request_rejects_wrong_kind_empty_or_too_long_text():
    with pytest.raises(ValueError):
        build_speech_request(BrainAction(1, "sing", {"text": "x"}))
    with pytest.raises(ValueError):
        build_speech_request(speak_action(text=" "))
    with pytest.raises(ValueError):
        build_speech_request(speak_action(text="x" * 421))


def test_decode_ndjson_accumulates_pcm_ignores_cues_and_requires_done():
    pcm = b"\x01\x00" * 200 + b"\x02\x00" * 200
    lines = frames(
        {"cue": {"kind": "boundary"}},
        {"pcm": base64.b64encode(pcm[:200]).decode(), "ends": [1, 2]},
        {"pcm": base64.b64encode(pcm[200:]).decode()},
        {"done": True},
    )
    audio = decode_voice_ndjson(lines, sample_rate=24000)
    assert audio.pcm == pcm and audio.seconds == pytest.approx(len(pcm) / 48000)


def test_decode_refuses_errors_truncation_bad_base64_and_empty_pcm():
    for lines in (
        frames({"error": "语音服务失败"}),
        frames({"pcm": base64.b64encode(b"\x01\x00").decode()}),  # missing done
        frames({"pcm": "!!!!"}, {"done": True}),
        frames({"pcm": base64.b64encode(b"x").decode()}, {"done": True}),
        frames({"done": True}),
        frames({"not": "a frame"}, {"done": True}),
    ):
        with pytest.raises(SpeechDecodeError):
            decode_voice_ndjson(lines)
    with pytest.raises(SpeechDecodeError):
        decode_voice_ndjson(frames({"pcm": "AQ==", "done": True}), sample_rate=100)


def test_decode_enforces_body_120_second_limit():
    too_long = b"\x00\x00" * (24000 * 121)
    lines = frames({"pcm": base64.b64encode(too_long).decode(), "done": True})
    with pytest.raises(SpeechDecodeError, match="120"):
        decode_voice_ndjson(lines, sample_rate=24000)


def test_split_pcm_keeps_every_sample_and_respects_chunk_bounds():
    pcm = bytes(range(256)) * 30
    chunks = split_pcm(pcm, 24000, 0.4)
    joined = b"".join(base64.b64decode(chunk) for chunk in chunks)
    assert joined == pcm
    assert all(len(base64.b64decode(chunk)) % 2 == 0 for chunk in chunks)
    assert all(len(base64.b64decode(chunk)) <= int(24000 * 0.4) * 2 for chunk in chunks)
    assert len(split_pcm(b"\x00\x00" * 4800, 24000, 0.1)) == 2
    for bad in (b"", b"x", b"\x00\x00" * 10):
        with pytest.raises(ValueError):
            split_pcm(bad, 24000, 2.0 if bad else 0.4)
