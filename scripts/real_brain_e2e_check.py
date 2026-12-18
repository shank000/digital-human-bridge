"""Loopback-only integration check against a real brain server and simulated body.

No cloud account is needed:
- a deterministic local model returns one decision;
- an in-memory httpx transport answers DeepSeek's /models and /v1/tools/tts calls
  with a short synthetic PCM tone;
- the real, unmodified brain FastAPI service renders that PCM at
  /api/voice/stream, while the bridge uses the real MCP client path and SimBody.

This closes the protocol gap left by scripts/upstream_contract_check.py: the
full success path /api/say -> /ws/motion -> voice synthesis -> speak_audio ->
speech_finished -> /api/ack(done/audio-ended) is exercised over HTTP and WS.

It requires the brain's own requirements and `uvicorn`/`httpx` in the current
environment. It does not run UE and does not prove MetaHuman rendering.

Usage:
    python scripts/real_brain_e2e_check.py --brain-src ../digital-human-brain
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import struct
import sys
import tempfile
import time
from typing import Any


def _tone(rate: int = 24000, seconds: float = 0.32) -> bytes:
    """A deterministic, speech-like amplitude envelope and two tones."""
    samples = []
    for index in range(int(rate * seconds)):
        t = index / rate
        envelope = min(1.0, index / 300.0) * min(1.0, (int(rate * seconds) - index) / 600.0)
        samples.append(int(8000 * envelope * math.sin(2 * math.pi * (330 if t < seconds / 2 else 440) * t)))
    return struct.pack("<%dh" % len(samples), *samples)


async def wait_for(predicate, timeout: float):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.03)
    raise TimeoutError("real-brain e2e condition timed out")


async def run_check(brain_src: Path) -> dict[str, Any]:
    # Import only after putting the requested checkout first on sys.path.
    import uvicorn
    import httpx
    sys.path.insert(0, str(brain_src))
    from linxi.cloud import DeepSeek  # noqa: PLC0415
    from linxi.cognition import Cognition, Decision  # noqa: PLC0415
    from linxi.config import Config as BrainConfig  # noqa: PLC0415
    from linxi.server import create_app  # noqa: PLC0415

    from dhbridge.brain import BrainClient  # noqa: PLC0415
    from dhbridge.config import Config  # noqa: PLC0415
    from dhbridge.journal import Journal  # noqa: PLC0415
    from dhbridge.mcp import McpBodyClient  # noqa: PLC0415
    from dhbridge.runtime import BridgeRuntime  # noqa: PLC0415
    from dhbridge.sim import FakeMcpBodyServer, SimBody  # noqa: PLC0415

    synth = _tone()
    tts_calls: list[dict[str, Any]] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/models":
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
        if request.method == "POST" and path == "/v1/tools/tts":
            tts_calls.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200, content=synth, headers={"content-type": "audio/pcm"},
            )
        return httpx.Response(500, json={"error": {"message": "unexpected fixture call " + path}})

    class ScriptedModel(Cognition):
        async def decide(self, history, situation, proactive=False, delegate=None, **kwargs):
            return Decision(
                say="你好，我在这儿。", look="user", gesture="wave",
                appraisal="good_news", next="share",
            )

    transport = httpx.MockTransport(upstream)
    fixture_key = "fixture-only-not-a-real-api-key"
    with tempfile.TemporaryDirectory(prefix="dhbridge-real-brain-") as temp:
        folder = Path(temp)
        sim = SimBody(duration_scale=0.08)
        body_server = FakeMcpBodyServer(sim).start()
        brain_cfg = replace(
            BrainConfig(db=folder / "brain.sqlite3"), token=fixture_key,
            test_controls=True, idle_seconds=900,
        )
        api = DeepSeek(fixture_key, transport=transport)
        model = ScriptedModel(brain_cfg, api=api)
        app = create_app(brain_cfg, model=model)
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=0, access_log=False, log_level="error",
            timeout_graceful_shutdown=3,
        ))
        server_task = asyncio.create_task(server.serve())
        runtime_task = None
        journal = None
        try:
            await wait_for(lambda: bool(server.started and server.servers), 10)
            port = server.servers[0].sockets[0].getsockname()[1]
            cfg = replace(
                Config(), brain_url=f"http://127.0.0.1:{port}", body_url=body_server.url,
                state_db=str(folder / "bridge.sqlite3"), poll_interval_seconds=0.01,
                ready_poll_seconds=0.05, body_timeout_seconds=3.0,
                brain_timeout_seconds=3.0, voice_timeout_seconds=10.0,
                gesture_timeout_seconds=3.0, speech_timeout_seconds=4.0,
            )
            journal = Journal(cfg.db_path)
            runtime = BridgeRuntime(
                cfg, McpBodyClient(cfg.body_url, timeout=3), BrainClient(cfg), journal,
            )
            runtime_task = asyncio.create_task(runtime.run_forever())
            await wait_for(
                lambda: runtime._events_task is not None and runtime._body_ready.is_set(), 5,
            )
            await asyncio.sleep(0.15)
            response = await asyncio.to_thread(
                BrainClient(cfg)._json, "POST", "/api/say",
                {"text": "你好，林汐。", "id": "real-brain-tts-e2e-1", "modality": "text"},
            )
            if not (isinstance(response, dict) and response.get("accepted")):
                raise AssertionError("brain did not accept the test utterance")

            def speech_done():
                row = journal.db.execute(
                    "SELECT action_id,action_at FROM delivery WHERE receipt_status='done' "
                    "AND receipt_detail='audio-ended' ORDER BY action_id LIMIT 1"
                ).fetchone()
                return dict(row) if row else None

            speech = await wait_for(speech_done, 25)
            # Let the body event consumer finish and brain acknowledge the last
            # receipt before taking the snapshot.
            await asyncio.sleep(0.25)
            await runtime.wait_idle(timeout=3)
            counts = journal.counts()
            completed = list(runtime.completed)
            body_calls = [name for name, _ in sim.calls]
            public_actions = await asyncio.to_thread(
                BrainClient(cfg)._json, "GET", "/api/actions?after=0",
            )
            recorded_speech = next(
                (row for row in public_actions["actions"] if row["kind"] == "speak"
                 and row["id"] == speech["action_id"]), None,
            )
            brain_state = await asyncio.to_thread(BrainClient(cfg).state)
            result: dict[str, Any] = {
                "ok": bool(
                    tts_calls
                    and "speak_start" in body_calls and "speak_audio" in body_calls
                    and "speak_end" in body_calls
                    and recorded_speech is not None
                    and recorded_speech.get("status") == "done"
                    and recorded_speech.get("detail") == "audio-ended"
                    and counts["failed"] == 0 and counts["claimed"] == 0
                    and counts["acked"] == counts["total"]
                    and sim.emotion in {"idle", "happy", "sad", "fear", "surprise", "anger"}
                    and brain_state.get("phase") == "idle"
                ),
                "say_response": response,
                "tts_requests": len(tts_calls),
                "tts_voice_ids": sorted({str(call.get("voice_id")) for call in tts_calls}),
                "journal": counts,
                "speech_action_id": speech["action_id"],
                "speech_receipt": next(
                    (row for row in completed if row["action_id"] == speech["action_id"]), None,
                ),
                "brain_action_status": {
                    "status": recorded_speech.get("status") if recorded_speech else None,
                    "detail": recorded_speech.get("detail") if recorded_speech else None,
                },
                "body_emotion": sim.emotion,
                "body_speech_duration_seconds": sim.last_duration,
                "body_history": body_calls,
                "brain_phase": brain_state.get("phase"),
                "actions": [
                    {"id": row["action_id"], "status": row["status"], "detail": row["detail"]}
                    for row in sorted(completed, key=lambda item: item["action_id"])
                ],
                "fixture_only": True,
            }
            return result
        finally:
            if runtime_task is not None:
                runtime_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await runtime_task
            if journal is not None:
                journal.close()
            body_server.close()
            server.should_exit = True
            with suppress(Exception):
                await asyncio.wait_for(server_task, 8)
            if not server_task.done():
                server_task.cancel()
                with suppress(asyncio.CancelledError):
                    await server_task


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--brain-src", default=os.getenv("BRAIN_SRC", ""))
    args = parser.parse_args()
    if not args.brain_src:
        print("set BRAIN_SRC or pass --brain-src", file=sys.stderr)
        return 2
    src = Path(args.brain_src).resolve()
    if not (src / "linxi" / "server.py").is_file():
        print(f"not a brain checkout: {src}", file=sys.stderr)
        return 2
    result = asyncio.run(run_check(src))
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
