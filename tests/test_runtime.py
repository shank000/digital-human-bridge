import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import threading
import time

from dhbridge.brain import BrainHTTPError, BrainUnavailable
from dhbridge.config import Config
from dhbridge.contracts import BrainAction, Receipt
from dhbridge.journal import Journal
from dhbridge.mcp import McpBodyClient
from dhbridge.runtime import BridgeRuntime
from dhbridge.sim import FakeMcpBodyServer, InProcessBody, SimBody
from dhbridge.speech import VoiceAudio


class RecordingBrain:
    def __init__(self, *, fail_first_acks: int = 0, voice_error: Exception | None = None):
        self.fail_first_acks = fail_first_acks
        self.voice_error = voice_error
        self.receipts: list[Receipt] = []
        self.accepted: list[int] = []
        self.voice_calls: list[int] = []
        self.gate: threading.Event | None = None
        self.voice_started = threading.Event()

    def ack(self, receipts):
        if self.fail_first_acks:
            self.fail_first_acks -= 1
            raise BrainUnavailable("test ack failure")
        accepted = []
        for receipt in receipts:
            if receipt.action_id not in self.accepted:
                self.accepted.append(receipt.action_id)
                accepted.append(receipt.action_id)
            self.receipts.append(receipt)
        return accepted

    def fetch_voice(self, action):
        self.voice_calls.append(action.id)
        self.voice_started.set()
        if self.gate is not None:
            assert self.gate.wait(2.0)
        if self.voice_error is not None:
            raise self.voice_error
        # 0.25 s of valid 24 kHz s16le mono PCM.
        return VoiceAudio(24000, b"\x10\x00" * 6000)


@asynccontextmanager
async def running(tmp_path, *, duration_scale=0.01, brain=None, wrap_body=None, **overrides):
    sim = SimBody(duration_scale=duration_scale)
    cfg = replace(
        Config(), state_db=str(tmp_path / "bridge.db"),
        poll_interval_seconds=0.004, ready_poll_seconds=0.01,
        body_timeout_seconds=2.0, gesture_timeout_seconds=2.0,
        speech_timeout_seconds=2.0, move_timeout_seconds=1.0, **overrides,
    )
    journal = Journal(cfg.db_path)
    brain = brain or RecordingBrain()
    body = InProcessBody(sim)
    if wrap_body is not None:
        body = wrap_body(body)
    runtime = BridgeRuntime(cfg, body, brain, journal)
    try:
        await runtime.initialize()
        await runtime.wait_body_running(timeout=1.0)
        yield runtime, sim, brain, journal
    finally:
        await runtime.stop()
        journal.close()


async def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition not reached before timeout")


def action(action_id, kind, **args):
    return BrainAction(action_id, kind, args)


def test_emotion_gesture_and_speech_complete_with_receipts(tmp_path):
    async def scenario():
        async with running(tmp_path) as (runtime, sim, brain, journal):
            await runtime.dispatch([
                action(1, "expression", name="欣喜", expression="joy", intensity=0.86),
                action(2, "gesture", name="wave", duration=2.45),
                action(3, "speak", text="你好", delivery={"name": "欣喜", "intensity": 0.86}),
            ])
            await runtime.wait_idle(timeout=3.0)
            by_id = {receipt.action_id: receipt for receipt in brain.receipts}
            assert {key: value.status for key, value in by_id.items()} == {
                1: "done", 2: "done", 3: "done",
            }
            assert by_id[1].detail == "expression:欣喜->happy"
            assert by_id[2].detail == "gesture:wave->wave"
            assert by_id[3].detail == "audio-ended"
            assert sim.emotion == "happy"
            names = [name for name, _ in sim.calls]
            for expected in ("set_emotion", "play_action", "speak_start", "speak_audio", "speak_end"):
                assert expected in names
            assert names.index("set_emotion") < names.index("play_action") < names.index("speak_start")
            assert journal.counts()["acked"] == 3 and journal.counts()["claimed"] == 0
            assert all(row["accepted"] for row in runtime.completed)

    asyncio.run(scenario())


def test_duplicate_action_is_never_executed_twice(tmp_path):
    async def scenario():
        async with running(tmp_path) as (runtime, sim, brain, journal):
            item = action(1, "expression", name="生气", intensity=0.9)
            await runtime.dispatch([item])
            await runtime.dispatch([item])  # in-flight duplicate: filtered synchronously
            await runtime.wait_idle(timeout=2.0)
            await runtime.dispatch([item])  # durable replay after ack: answered from journal
            await runtime.wait_idle(timeout=2.0)
            assert [name for name, _ in sim.calls].count("set_emotion") == 1
            assert brain.accepted == [1] and len(brain.receipts) == 1
            assert journal.get(1)["acked"] == 1

    asyncio.run(scenario())


def test_repeated_identical_emotion_label_does_not_restart_the_face_animation(tmp_path):
    async def scenario():
        async with running(tmp_path) as (runtime, sim, brain, journal):
            await runtime.dispatch([action(1, "expression", name="欣喜", intensity=0.8)])
            await runtime.wait_idle(timeout=2.0)
            # Brain.say() calls face() again; it emits a new action with the
            # same body label. The bridge asks get_state and skips the repeat.
            await runtime.dispatch([action(2, "expression", name="欣喜", intensity=0.8)])
            await runtime.wait_idle(timeout=2.0)
            assert [name for name, _ in sim.calls].count("set_emotion") == 1
            by_id = {receipt.action_id: receipt for receipt in brain.receipts}
            assert by_id[2].status == "done"
            assert by_id[2].detail == "expression:欣喜->happy | already_active"
            await runtime.dispatch([action(3, "expression", name="难过", intensity=0.8)])
            await runtime.wait_idle(timeout=2.0)
            assert [name for name, _ in sim.calls].count("set_emotion") == 2
            assert sim.emotion == "sad"

    asyncio.run(scenario())


def test_two_identical_expressions_in_one_batch_are_serialized_and_deduplicated(tmp_path):
    async def scenario():
        async with running(tmp_path) as (runtime, sim, brain, journal):
            await runtime.dispatch([
                action(1, "expression", name="亲近", intensity=0.7),
                action(2, "expression", name="亲近", intensity=0.7),
            ])
            await runtime.wait_idle(timeout=2.0)
            assert [name for name, _ in sim.calls].count("set_emotion") == 1
            by_id = {receipt.action_id: receipt for receipt in brain.receipts}
            assert by_id[1].status == "done" and by_id[2].status == "done"
            assert by_id[2].detail.endswith("| already_active")

    asyncio.run(scenario())


def test_stop_action_preempts_speech_and_gesture_and_is_acknowledged(tmp_path):
    async def scenario():
        async with running(tmp_path, duration_scale=1.0) as (runtime, sim, brain, journal):
            await runtime.dispatch([
                action(1, "expression", name="欣喜", intensity=0.8),
                action(2, "gesture", name="wave", duration=2.45),
                action(3, "speak", text="一句还没说完的话", delivery={"name": "欣喜", "intensity": 0.8}),
            ])
            await wait_until(lambda: sim.speech_active and sim.action == "wave", 2.0)
            await runtime.dispatch([action(4, "stop", reason="用户打断")])
            await runtime.wait_idle(timeout=3.0)
            by_id = {receipt.action_id: receipt for receipt in brain.receipts}
            assert by_id[1].status == "done"
            assert by_id[2].status == "interrupted"
            assert by_id[3].status == "interrupted"
            assert by_id[4].status == "done" and by_id[4].detail == "stopped"
            assert sim.speech_active is False and sim.action is None
            assert "stop_speech" in [name for name, _ in sim.calls]
            assert "stop_action" in [name for name, _ in sim.calls]
            assert all(row["accepted"] for row in runtime.completed)

    asyncio.run(scenario())


def test_stop_that_arrives_while_tts_is_pending_prevents_speech_start(tmp_path):
    async def scenario():
        brain = RecordingBrain()
        brain.gate = threading.Event()
        async with running(tmp_path, brain=brain) as (runtime, sim, _brain, journal):
            await runtime.dispatch([
                action(1, "speak", text="迟到的语音", delivery={"name": "平静"}),
            ])
            assert await asyncio.to_thread(brain.voice_started.wait, 1.0)
            await runtime.dispatch([action(2, "stop", reason="插话")])
            await wait_until(lambda: any(name == "stop_speech" for name, _ in sim.calls), 2.0)
            brain.gate.set()
            await runtime.wait_idle(timeout=3.0)
            assert [name for name, _ in sim.calls].count("speak_start") == 0
            by_id = {receipt.action_id: receipt for receipt in brain.receipts}
            assert by_id[1].status == "interrupted"
            assert by_id[2].status == "done"
            assert journal.counts()["acked"] == 2

    asyncio.run(scenario())


def test_older_gesture_queued_behind_a_body_call_cannot_start_after_stop(tmp_path):
    class BlockingBody:
        """Hold the body lock inside the first expression until stop is queued."""

        def __init__(self, inner):
            self.inner = inner
            self.entered = threading.Event()
            self.gate = threading.Event()
            self._blocked = False

        def initialize(self, *args, **kwargs):
            return self.inner.initialize(*args, **kwargs)

        def check_compatibility(self):
            return self.inner.check_compatibility()

        def call(self, command, **arguments):
            if command == "set_emotion" and not self._blocked:
                self._blocked = True
                self.entered.set()
                assert self.gate.wait(2.0)
            return self.inner.call(command, **arguments)

    async def scenario():
        holder = {}

        def wrap(inner):
            body = BlockingBody(inner)
            holder["body"] = body
            return body

        async with running(tmp_path, wrap_body=wrap) as (runtime, sim, brain, journal):
            holder["body"].gate.clear()
            await runtime.dispatch([
                action(1, "expression", name="欣喜", intensity=0.8),
                action(2, "gesture", name="wave", duration=2.45),
            ])
            assert await asyncio.to_thread(holder["body"].entered.wait, 1.0)
            # Both expression and gesture tasks are now queued at the body lock.
            await wait_until(lambda: bool(runtime._gesture_waiters.get("wave")), 1.0)
            await runtime.dispatch([action(3, "stop", reason="抢话")])
            await asyncio.sleep(0.02)
            holder["body"].gate.set()
            await runtime.wait_idle(timeout=3.0)
            names = [name for name, _ in sim.calls]
            assert "play_action" not in names
            by_id = {receipt.action_id: receipt for receipt in brain.receipts}
            assert by_id[1].status == "done"
            assert by_id[2].status == "interrupted"
            assert by_id[3].status == "done"

    asyncio.run(scenario())


def test_restart_turns_an_unfinished_claim_into_failed_not_a_second_effect(tmp_path):
    async def scenario():
        async with running(tmp_path) as (runtime, sim, brain, journal):
            item = action(8, "expression", name="难过", intensity=0.7)
            # Simulate the previous bridge process dying between reception and effect.
            old = journal.claim(item)
            assert old.fresh
            await runtime.dispatch([item])
            await runtime.wait_idle(timeout=2.0)
            assert [name for name, _ in sim.calls].count("set_emotion") == 0
            receipt = brain.receipts[0]
            assert receipt.action_id == 8 and receipt.status == "failed"
            assert receipt.detail == "bridge_restarted_before_completion"
            assert journal.get(8)["acked"] == 1

    asyncio.run(scenario())


def test_a_failed_ack_is_retried_without_reexecuting_the_body_action(tmp_path):
    async def scenario():
        brain = RecordingBrain(fail_first_acks=1)
        async with running(tmp_path, brain=brain) as (runtime, sim, _brain, journal):
            item = action(11, "expression", name="欣喜", intensity=0.8)
            await runtime.dispatch([item])
            await runtime.wait_idle(timeout=2.0)
            assert journal.get(11)["acked"] == 0
            assert journal.get(11)["receipt_status"] == "done"
            assert _brain.accepted == []
            assert [name for name, _ in sim.calls].count("set_emotion") == 1
            await runtime.dispatch([item])  # WebSocket reconnect replays the same pending row
            await runtime.wait_idle(timeout=2.0)
            assert journal.get(11)["acked"] == 1
            assert _brain.accepted == [11]
            assert [name for name, _ in sim.calls].count("set_emotion") == 1

    asyncio.run(scenario())


def test_unsupported_actions_and_noop_gestures_have_honest_receipts(tmp_path):
    async def scenario():
        async with running(tmp_path) as (runtime, sim, brain, journal):
            await runtime.dispatch([
                action(1, "gesture", name="listen"),
                action(2, "gesture", name="heart"),
                action(3, "sing", text="歌词"),
                action(4, "lamp", value="dim"),
                action(5, "gaze", target="user"),
            ])
            await runtime.wait_idle(timeout=2.0)
            by_id = {receipt.action_id: receipt for receipt in brain.receipts}
            assert by_id[1].status == "done" and by_id[1].detail == "noop:listen"
            assert by_id[2].status == "failed" and "unsupported_gesture:heart" in by_id[2].detail
            assert by_id[3].status == "failed" and by_id[3].detail == "unsupported_sing_in_bridge_v1"
            assert by_id[4].status == "failed" and by_id[4].detail == "unsupported_action:lamp"
            assert by_id[5].status == "done" and by_id[5].detail == "noop:gaze:user"
            names = [name for name, _ in sim.calls]
            assert "play_action" not in names and "speak_start" not in names
            assert journal.counts()["acked"] == 5

    asyncio.run(scenario())


def test_action_does_not_stay_claimed_forever_when_body_is_not_running(tmp_path):
    async def scenario():
        async with running(tmp_path, body_ready_timeout_seconds=0.05) as (runtime, sim, brain, journal):
            sim.running = False
            runtime._body_ready.clear()
            await runtime.dispatch([action(1, "gesture", name="nod")])
            await runtime.wait_idle(timeout=1.0)
            receipt = brain.receipts[0]
            assert receipt.status == "failed"
            assert receipt.detail == "body_not_running_timeout"
            assert runtime._inflight == set()
            assert journal.counts()["claimed"] == 0

    asyncio.run(scenario())


def test_voice_http_error_becomes_failed_receipt_without_talking_to_body(tmp_path):
    async def scenario():
        brain = RecordingBrain(voice_error=BrainHTTPError(409, "语音服务未配置"))
        async with running(tmp_path, brain=brain) as (runtime, sim, _brain, journal):
            await runtime.dispatch([action(3, "speak", text="你好")])
            await runtime.wait_idle(timeout=2.0)
            receipt = _brain.receipts[0]
            assert receipt.status == "failed" and "voice_http_409" in receipt.detail
            assert "speak_start" not in [name for name, _ in sim.calls]
            assert journal.get(3)["acked"] == 1

    asyncio.run(scenario())


def test_malformed_frames_and_body_not_running_do_not_cause_side_effects(tmp_path):
    async def scenario():
        async with running(tmp_path) as (runtime, sim, brain, journal):
            await runtime.on_message({"actions": [{"id": "bad", "kind": "wave"}]})
            await runtime.on_message({"not_actions": []})
            await runtime.wait_idle(timeout=0.2)
            assert journal.counts()["total"] == 0 and brain.receipts == []

        sim = SimBody()
        sim.running = False
        cfg = replace(
            Config(), state_db=str(tmp_path / "notrunning.db"),
            ready_poll_seconds=0.01, poll_interval_seconds=0.01,
        )
        journal = Journal(cfg.db_path)
        runtime = BridgeRuntime(cfg, InProcessBody(sim), RecordingBrain(), journal)
        try:
            await runtime.initialize()
            try:
                await runtime.wait_body_running(timeout=0.04)
            except TimeoutError:
                pass
            else:
                raise AssertionError("should have timed out while the body is not in Play/Simulate")
        finally:
            await runtime.stop()
            journal.close()

    asyncio.run(scenario())


def test_optional_face_target_gaze_waits_for_move_finished(tmp_path):
    async def scenario():
        async with running(tmp_path, gaze_mode="face_target", duration_scale=0.01) as (
            runtime, sim, brain, journal,
        ):
            await runtime.dispatch([
                action(1, "gaze", target="object", xyz=[0.3, 0.95, 0.91], yaw=18.2),
            ])
            await runtime.wait_idle(timeout=2.0)
            assert brain.receipts[0].status == "done"
            assert brain.receipts[0].detail == "gaze:object->face_target"
            face_calls = [args for name, args in sim.calls if name == "face_target"]
            assert face_calls == [{"x": 91.0, "y": 30.0}]

    asyncio.run(scenario())


def test_live_mcp_session_can_recover_after_ue_restart_and_status_is_visible(tmp_path):
    async def scenario():
        sim = SimBody(duration_scale=0.01)
        server = FakeMcpBodyServer(sim).start()
        cfg = replace(
            Config(), state_db=str(tmp_path / "bridge.db"), body_url=server.url,
            poll_interval_seconds=0.005, ready_poll_seconds=0.01,
            body_timeout_seconds=2.0, gesture_timeout_seconds=2.0, speech_timeout_seconds=2.0,
        )
        journal = Journal(cfg.db_path)
        brain = RecordingBrain()
        body = McpBodyClient(server.url, timeout=2)
        runtime = BridgeRuntime(cfg, body, brain, journal)
        try:
            await runtime.initialize()
            await runtime.wait_body_running(timeout=2.0)
            await runtime.dispatch([action(1, "expression", name="欣喜", intensity=0.8)])
            await runtime.wait_idle(timeout=3.0)
            first = runtime.status()
            assert first["body_ready"] is True and first["journal"]["acked"] == 1
            assert first["body_mcp_session_recoveries"] == 0 and first["unacked_receipts"] == 0
            old_session = body.session
            new_session = server.invalidate_session()
            await runtime.dispatch([action(2, "expression", name="难过", intensity=0.8)])
            await runtime.wait_idle(timeout=3.0)
            latest = runtime.status()
            assert body.session == new_session != old_session
            assert latest["body_ready"] is True
            assert latest["body_mcp_session_recoveries"] >= 1
            assert latest["journal"]["acked"] == 2 and latest["journal"]["failed"] == 0
            assert {row["action_id"] for row in latest["recent_receipts"]} == {1, 2}
            assert sim.emotion == "sad"
        finally:
            await runtime.stop()
            journal.close()
            server.close()

    asyncio.run(scenario())
