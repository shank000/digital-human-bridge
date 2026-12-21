"""The receipt-driven runtime that joins brain actions to UE body commands."""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from contextlib import suppress
from dataclasses import dataclass
import logging
from typing import Any, Iterable

from .brain import BrainUnavailable, BrainHTTPError
from .config import Config
from .contracts import (
    BrainAction, ContractError, Receipt, clean_detail, parse_action_message,
)
from .emotion import BODY_EMOTIONS, plan_emotion
from .gestures import plan_gaze, plan_gesture
from .journal import Journal
from .mcp import BodyProtocolError, BodyResult, BodyUnavailable
from .speech import SpeechDecodeError, split_pcm

log = logging.getLogger("dhbridge")


class BridgeStartError(RuntimeError):
    """The configured body cannot satisfy the bridge contract."""


class _Preempted(Exception):
    """A later stop action was accepted before this action's next body call."""


@dataclass
class _SpeechState:
    action_id: int
    future: asyncio.Future[bool]
    cancel: asyncio.Event
    awaiting_end: bool = False


class BridgeRuntime:
    """One brain action stream, one body connection, one durable journal.

    Brain actions are persisted before any external effect. A retransmitted
    action is answered from the journal, never executed twice. Gesture, gaze
    and speech wait for the body's own completion events; acceptance of a
    command is never mistaken for a completed action.
    """

    def __init__(
        self, config: Config, body: Any, brain: Any, journal: Journal, *,
        loop: asyncio.AbstractEventLoop | None = None,
    ):
        self.config = config
        self.body = body
        self.brain = brain
        self.journal = journal
        self.loop = loop
        self._body_lock = asyncio.Lock()
        self._expression_lock = asyncio.Lock()
        self._body_warmup_lock = asyncio.Lock()
        self._closing = asyncio.Event()
        self._body_ready = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._inflight: set[int] = set()
        self._tasks: set[asyncio.Task] = set()
        self._gesture_waiters: dict[str, deque[asyncio.Future[bool]]] = defaultdict(deque)
        self._move_waiter: asyncio.Future[bool] | None = None
        self._active_speech: _SpeechState | None = None
        self._last_body_emotion: str | None = None
        self._events_task: asyncio.Task | None = None
        self._cancelled_before = 0
        self._runner_task: asyncio.Task | None = None
        # Bounded recent history for diagnostics/tests, not a second action log.
        self.completed: deque[dict[str, Any]] = deque(maxlen=512)
        self._body_version = ""

    def status(self) -> dict[str, Any]:
        """Cheap in-process snapshot for an operator/logging hook.

        It contains no dialogue text, credential, or TTS bytes. `journal` is
        read from SQLite, so calling this concurrently with the runtime is safe.
        """
        speech = self._active_speech
        return {
            "body_ready": self._body_ready.is_set(),
            "body_version": self._body_version,
            "body_mcp_session_recoveries": int(getattr(self.body, "session_recoveries", 0)),
            "inflight_action_ids": sorted(self._inflight),
            "active_speech_action_id": speech.action_id if speech is not None else None,
            "pending_tasks": len(self._tasks),
            "closing": self._closing.is_set(),
            "journal": self.journal.counts(),
            "unacked_receipts": len(self.journal.pending_ack()),
            "recent_receipts": list(self.completed)[-10:],
        }

    # ------------------------------------------------------------------ lifecycle
    async def initialize(self) -> None:
        """Initialize MCP, require a compatible body, and start event polling."""
        try:
            await asyncio.to_thread(self.body.initialize)
            ok, message, _result = await asyncio.to_thread(self.body.check_compatibility)
        except BodyUnavailable as exc:
            raise BridgeStartError(str(exc)) from exc
        if not ok:
            raise BridgeStartError(message)
        self._body_version = message
        if self._events_task is None or self._events_task.done():
            self._events_task = asyncio.create_task(self._poll_events_loop(), name="dhbridge-events")

    async def stop(self) -> None:
        self._closing.set()
        if self._events_task:
            self._events_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._events_task
            self._events_task = None
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # A speech/gesture task cancelled here leaves its journal claim open.
        # The next process will turn that claim into an explicit failed receipt.
        self._cancel_body_waiters("bridge_stopped")

    async def run_forever(self) -> None:
        """Live loop: wait for the UE play session, consume brain actions, reconnect."""
        from .brain import ExponentialBackoff

        try:
            await self.initialize()
            await self.wait_body_running()
            backoff = ExponentialBackoff(
                self.config.reconnect_min_seconds, self.config.reconnect_max_seconds,
            )
            while not self._closing.is_set():
                try:
                    async for actions in self.brain.iter_motion():
                        backoff.reset()
                        await self.dispatch(actions)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if self._closing.is_set():
                        break
                    log.warning("brain motion stream unavailable (%s); retrying", type(exc).__name__)
                if self._closing.is_set():
                    break
                await backoff.wait()
        finally:
            await self.stop()

    # ------------------------------------------------------------------ body readiness
    async def _call_body(self, command: str, **arguments: Any) -> BodyResult:
        async with self._body_lock:
            return await asyncio.to_thread(self.body.call, command, **arguments)

    async def _call_body_for(self, action: BrainAction, command: str, **arguments: Any) -> BodyResult:
        """Make the stop-preemption check atomic with taking the body lock.

        A handler can be queued behind another body call when a later `stop`
        arrives. Checking only at task start would then let it issue a new
        gesture or utterance after the stop cleanup. This helper closes that
        race: once the lock is ours, an action older than the latest stop is
        never sent to the body.
        """
        async with self._body_lock:
            if self._preempted(action):
                raise _Preempted
            return await asyncio.to_thread(self.body.call, command, **arguments)

    async def wait_body_running(self, timeout: float | None = None) -> None:
        """Wait until editor Play/Simulate is running, not merely MCP reachable."""
        if self._body_ready.is_set():
            return
        deadline = None if timeout is None else (self.loop or asyncio.get_running_loop()).time() + timeout
        warned = False
        while not self._closing.is_set():
            try:
                result = await self._call_body("get_state")
            except (BodyUnavailable, BodyProtocolError) as exc:
                if not warned:
                    log.info("waiting for UE body MCP at %s (%s)", self.config.body_url, type(exc).__name__)
                    warned = True
            else:
                if result.ok and result.data.get("running"):
                    if not self.config.warm_up_body or await self._warm_up_body():
                        self._body_ready.set()
                        if warned:
                            log.info("UE body is running")
                        return
                if not warned:
                    log.info("waiting for UE editor Play or Simulate (body API is reachable, running=false)")
                    warned = True
            if deadline is not None and (self.loop or asyncio.get_running_loop()).time() >= deadline:
                raise TimeoutError("UE body did not enter Play/Simulate in time")
            await asyncio.sleep(self.config.ready_poll_seconds)
        raise asyncio.CancelledError

    async def _warm_up_body(self) -> bool:
        """Prepare a fresh Simulate world for the first action.

        The upstream body starts in its editor rest pose and with no emotion
        until a command arrives.  In-place mode attaches the body control rig
        and stands it naturally; an idle face starts the blink cycle.  This is
        deliberately opt-in because the original bridge contract's tests use a
        small simulator without every UI preparation command.
        """
        async with self._body_warmup_lock:
            if self._body_ready.is_set():
                return True
            try:
                mode = await self._call_body("set_mode", mode="in_place")
                if not mode.ok:
                    log.warning("body warm-up set_mode failed: %s", mode.error_code or "unknown")
                    return False
                stand = await self._call_body("stand")
                if not stand.ok:
                    log.warning("body warm-up stand failed: %s", stand.error_code or "unknown")
                    return False
                state = await self._call_body("get_state")
                if state.ok and state.data.get("running"):
                    emotion = state.data.get("emotion")
                    if emotion in BODY_EMOTIONS:
                        self._last_body_emotion = emotion
                    elif emotion is None:
                        idle = await self._call_body("set_emotion", label="idle", fade_seconds=0.0)
                        if idle.ok:
                            self._last_body_emotion = "idle"
                log.info("body warm-up: in_place stance ready")
                return True
            except (BodyUnavailable, BodyProtocolError) as exc:
                log.info("body warm-up unavailable (%s); will retry", type(exc).__name__)
                return False

    # ------------------------------------------------------------------ dispatch and journal
    def _track(self, task: asyncio.Task) -> None:
        self._tasks.add(task)
        self._idle.clear()

        def done(completed: asyncio.Task) -> None:
            self._tasks.discard(completed)
            if not completed.cancelled():
                exc = completed.exception()
                if exc is not None:
                    log.error("bridge background task failed: %s", type(exc).__name__)
            self._update_idle()

        task.add_done_callback(done)

    def _update_idle(self) -> None:
        if not self._inflight and not self._tasks:
            self._idle.set()

    async def wait_idle(self, timeout: float | None = None) -> None:
        await asyncio.wait_for(self._idle.wait(), timeout=timeout)

    async def on_message(self, payload: Any) -> None:
        try:
            actions = parse_action_message(payload)
        except ContractError as exc:
            log.error("refused malformed brain motion frame: %s", exc)
            return
        await self.dispatch(actions)

    async def dispatch(self, actions: Iterable[BrainAction]) -> None:
        for action in sorted(actions, key=lambda item: item.id):
            if action.id in self._inflight:
                continue
            claim = self.journal.claim(action)
            if claim.acked:
                continue
            if claim.receipt is not None:
                # The side effect already happened (or a previous process died);
                # only the receipt delivery remains.
                self._track(asyncio.create_task(self._send_receipt(claim.receipt, action.at)))
                continue
            self._inflight.add(action.id)
            self._idle.clear()
            self._track(asyncio.create_task(self._execute_claimed(action), name=f"dhbridge-action-{action.id}"))

    async def _execute_claimed(self, action: BrainAction) -> None:
        try:
            try:
                await self.wait_body_running(timeout=self.config.body_ready_timeout_seconds)
            except TimeoutError:
                await self._finish(action, "failed", "body_not_running_timeout")
                return
            if self._preempted(action):
                await self._finish(action, "interrupted", "stopped_before_start")
                return
            if action.kind == "expression":
                await self._handle_expression(action)
            elif action.kind == "gesture":
                await self._handle_gesture(action)
            elif action.kind in ("speak", "sing"):
                await self._handle_speech(action)
            elif action.kind == "gaze":
                await self._handle_gaze(action)
            elif action.kind == "stop":
                await self._handle_stop(action)
            else:
                await self._finish(action, "failed", f"unsupported_action:{action.kind}")
        except asyncio.CancelledError:
            raise
        except _Preempted:
            await self._finish(action, "interrupted", "stopped_by_later_stop")
        except Exception as exc:  # keep the receipt contract even on bridge bugs
            log.exception("internal error while handling action %s", action.id)
            await self._finish(action, "failed", f"bridge_error:{type(exc).__name__}")
        finally:
            self._inflight.discard(action.id)
            self._update_idle()

    async def _finish(self, action: BrainAction, status: str, detail: str) -> Receipt | None:
        try:
            receipt = self.journal.finish(action, status, detail)
        except Exception:
            log.exception("could not persist receipt for action %s", action.id)
            return None
        await self._send_receipt(receipt, action.at)
        return receipt

    async def _send_receipt(self, receipt: Receipt, action_at: float) -> None:
        try:
            accepted = await asyncio.to_thread(self.brain.ack, [receipt])
        except Exception as exc:
            log.warning("receipt for action %s not delivered yet (%s); brain replay will retry",
                        receipt.action_id, type(exc).__name__)
            return
        try:
            self.journal.mark_acked(receipt.action_id, action_at)
        except Exception:
            log.exception("could not mark action %s as acked", receipt.action_id)
            return
        self.completed.append({
            "action_id": receipt.action_id, "status": receipt.status,
            "detail": receipt.detail, "accepted": receipt.action_id in accepted,
            "action_at": action_at,
        })
        if receipt.action_id not in accepted:
            # Brain may already have marked it interrupted itself (stop path) or
            # expired it. Replaying cannot help; our durable record says handled.
            log.info("brain did not need receipt #%s again (%s)", receipt.action_id, receipt.status)
        else:
            log.info("ack #%s %s %s", receipt.action_id, receipt.status, receipt.detail)

    def _preempted(self, action: BrainAction) -> bool:
        return action.id < self._cancelled_before

    # ------------------------------------------------------------------ expression
    async def _handle_expression(self, action: BrainAction) -> None:
        # Two copies of the same expression often arrive in one brain batch
        # (face() before say(), then face() again inside say()). Serialize the
        # check-and-set so both cannot observe the old cache concurrently.
        async with self._expression_lock:
            await self._handle_expression_locked(action)

    async def _handle_expression_locked(self, action: BrainAction) -> None:
        plan = plan_emotion(
            action.args, fade_min=self.config.emotion_fade_min,
            fade_max=self.config.emotion_fade_max,
        )
        if plan.fallback:
            log.info("expression #%s unknown label; safe fallback idle", action.id)
        # Brain.say() calls face() before emitting the speak action, so a turn
        # often contains the same expression action twice. Body 0.3.0 restarts
        # the animation from the beginning on a repeated label; skip only when
        # the body itself confirms that label is already current.
        if self._last_body_emotion == plan.body_label:
            try:
                current = await self._call_body_for(action, "get_state")
            except (BodyUnavailable, BodyProtocolError):
                current = None
            if (current is not None and current.ok and current.data.get("running")
                    and current.data.get("emotion") == plan.body_label):
                log.info("expression #%s %s -> %s already active", action.id,
                         plan.source_name or "?", plan.body_label)
                await self._finish(action, "done", plan.detail() + " | already_active")
                return
        try:
            result = await self._call_body_for(
                action,
                "set_emotion", label=plan.body_label, fade_seconds=plan.fade_seconds,
            )
        except (BodyUnavailable, BodyProtocolError) as exc:
            await self._finish(action, "failed", f"body_unavailable:{type(exc).__name__}")
            return
        if not result.ok:
            await self._finish(action, "failed", f"body_error:{result.error_code or 'unknown'}")
            return
        self._last_body_emotion = plan.body_label
        detail = plan.detail()
        if result.warnings:
            detail += " | " + " ".join(result.warnings)
        log.info(
            "expression #%s %s %.2f -> %s (fade %.2fs)", action.id,
            plan.source_name or plan.source_expression or "?", plan.intensity,
            plan.body_label, plan.fade_seconds,
        )
        await self._finish(action, "done", detail)

    # ------------------------------------------------------------------ gesture
    def _resolve_gesture(self, name: str, success: bool) -> None:
        queue = self._gesture_waiters.get(name)
        while queue:
            future = queue.popleft()
            if not future.done():
                future.set_result(success)
                break

    def _remove_gesture_waiter(self, name: str, future: asyncio.Future[bool]) -> None:
        queue = self._gesture_waiters.get(name)
        if queue and future in queue:
            queue.remove(future)

    async def _handle_gesture(self, action: BrainAction) -> None:
        plan = plan_gesture(action.args, speed=self.config.gesture_speed)
        if plan.mode == "noop":
            await self._finish(action, "done", plan.detail)
            return
        if plan.mode == "unsupported":
            log.info("gesture #%s %s", action.id, plan.detail)
            await self._finish(action, "failed", plan.detail)
            return
        loop = self.loop or asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        self._gesture_waiters[plan.body_name].append(future)
        try:
            result = await self._call_body_for(
                action,
                "play_action", name=plan.body_name, speed=self.config.gesture_speed,
            )
        except (BodyUnavailable, BodyProtocolError) as exc:
            self._remove_gesture_waiter(plan.body_name, future)
            await self._finish(action, "failed", f"body_unavailable:{type(exc).__name__}")
            return
        if not result.ok:
            self._remove_gesture_waiter(plan.body_name, future)
            await self._finish(action, "failed", f"body_error:{result.error_code or 'unknown'}")
            return
        try:
            success = await asyncio.wait_for(future, timeout=self.config.gesture_timeout_seconds)
        except TimeoutError:
            self._remove_gesture_waiter(plan.body_name, future)
            await self._safe_body("stop_action")
            await self._finish(action, "failed", "body_gesture_timeout")
            return
        except asyncio.CancelledError:
            self._remove_gesture_waiter(plan.body_name, future)
            raise
        if success:
            await self._finish(action, "done", plan.detail)
        else:
            await self._finish(action, "interrupted", f"body_action_superseded:{plan.body_name}")

    # ------------------------------------------------------------------ gaze (optional)
    async def _handle_gaze(self, action: BrainAction) -> None:
        plan = plan_gaze(action.args, mode=self.config.gaze_mode)
        if plan.mode == "ignore":
            await self._finish(action, "done", plan.detail)
            return
        if self._preempted(action):
            await self._finish(action, "interrupted", "stopped_before_start")
            return
        loop = self.loop or asyncio.get_running_loop()
        if self._move_waiter is not None and not self._move_waiter.done():
            self._move_waiter.set_result(False)
        future: asyncio.Future[bool] = loop.create_future()
        self._move_waiter = future
        try:
            result = await self._call_body_for(action, "face_target", x=plan.x_cm, y=plan.y_cm)
        except (BodyUnavailable, BodyProtocolError) as exc:
            if self._move_waiter is future:
                self._move_waiter = None
            await self._finish(action, "failed", f"body_unavailable:{type(exc).__name__}")
            return
        if not result.ok:
            if self._move_waiter is future:
                self._move_waiter = None
            await self._finish(action, "failed", f"body_error:{result.error_code or 'unknown'}")
            return
        try:
            success = await asyncio.wait_for(future, timeout=self.config.move_timeout_seconds)
        except TimeoutError:
            await self._safe_body("stop_move")
            await self._finish(action, "failed", "body_move_timeout")
            return
        finally:
            if self._move_waiter is future:
                self._move_waiter = None
        await self._finish(action, "done" if success else "interrupted", plan.detail if success else "body_move_superseded")

    # ------------------------------------------------------------------ speech
    async def _safe_body(self, command: str, **arguments: Any) -> bool:
        try:
            return (await self._call_body(command, **arguments)).ok
        except (BodyUnavailable, BodyProtocolError):
            return False

    async def _handle_speech(self, action: BrainAction) -> None:
        if action.kind == "sing":
            await self._finish(action, "failed", "unsupported_sing_in_bridge_v1")
            return
        if not self.config.voice_enabled:
            await self._finish(action, "failed", "voice_disabled")
            return
        loop = self.loop or asyncio.get_running_loop()
        if self._active_speech is not None:
            await self._finish(action, "failed", "body_speech_already_active")
            return
        state = _SpeechState(action.id, loop.create_future(), asyncio.Event())
        self._active_speech = state
        try:
            try:
                audio = await asyncio.to_thread(self.brain.fetch_voice, action)
            except BrainHTTPError as exc:
                await self._finish(action, "failed", f"voice_http_{exc.status}:{exc.detail}")
                return
            except (BrainUnavailable, SpeechDecodeError, ValueError) as exc:
                log.warning("voice #%s unavailable: %s", action.id, type(exc).__name__)
                await self._finish(action, "failed", f"voice_unavailable:{type(exc).__name__}")
                return
            if state.cancel.is_set() or self._preempted(action):
                await self._finish(action, "interrupted", "stopped_before_speech")
                return
            log.info("speech #%s synthesised %.2fs PCM", action.id, audio.seconds)
            try:
                start = await self._call_body_for(
                    action,
                    "speak_start", sample_rate=audio.sample_rate, channels=1, encoding="pcm_s16le",
                )
            except (BodyUnavailable, BodyProtocolError) as exc:
                await self._finish(action, "failed", f"body_unavailable:{type(exc).__name__}")
                return
            if not start.ok:
                await self._finish(action, "failed", f"body_error:{start.error_code or 'unknown'}")
                return
            chunks = split_pcm(audio.pcm, audio.sample_rate, self.config.speech_chunk_seconds)
            for chunk in chunks:
                if state.cancel.is_set() or self._preempted(action):
                    await self._finish(action, "interrupted", "stopped_during_speech")
                    return
                try:
                    fed = await self._call_body_for(action, "speak_audio", audio_base64=chunk)
                except (BodyUnavailable, BodyProtocolError) as exc:
                    await self._safe_body("stop_speech")
                    await self._finish(action, "failed", f"body_unavailable:{type(exc).__name__}")
                    return
                if not fed.ok:
                    await self._safe_body("stop_speech")
                    await self._finish(action, "failed", f"body_error:{fed.error_code or 'unknown'}")
                    return
            if state.cancel.is_set() or self._preempted(action):
                await self._finish(action, "interrupted", "stopped_during_speech")
                return
            # Any speech_finished already sitting in the queue came from an
            # earlier utterance. From this point on the next one belongs here.
            state.awaiting_end = True
            try:
                end = await self._call_body_for(action, "speak_end")
            except (BodyUnavailable, BodyProtocolError) as exc:
                await self._finish(action, "failed", f"body_unavailable:{type(exc).__name__}")
                return
            if not end.ok:
                state.awaiting_end = False
                await self._finish(action, "failed", f"body_error:{end.error_code or 'unknown'}")
                return
            try:
                finished = await asyncio.wait_for(state.future, timeout=self.config.speech_timeout_seconds)
            except TimeoutError:
                await self._safe_body("stop_speech")
                await self._finish(action, "failed", "speech_timeout")
                return
            if finished:
                await self._finish(action, "done", "audio-ended")
            else:
                await self._finish(action, "interrupted", "speech_stopped")
        finally:
            if self._active_speech is state:
                self._active_speech = None

    # ------------------------------------------------------------------ stop / interrupt
    def _cancel_body_waiters(self, detail: str) -> None:
        for queue in self._gesture_waiters.values():
            while queue:
                future = queue.popleft()
                if not future.done():
                    future.set_result(False)
        waiter, self._move_waiter = self._move_waiter, None
        if waiter is not None and not waiter.done():
            waiter.set_result(False)

    async def interrupt(self) -> bool:
        """Ask the brain to interrupt and immediately silence the body.

        The normal live stop arrives as a brain `stop` action after /api/stop.
        This method is used by the CLI shortcut when the bridge is running as a
        library rather than while an action stream is attached.
        """
        state = self._active_speech
        if state is not None:
            state.cancel.set()
            if not state.future.done():
                state.future.set_result(False)
        self._cancel_body_waiters("interrupted_by_operator")
        for command in ("stop_speech", "stop_action", "stop_move"):
            await self._safe_body(command)
        try:
            return await asyncio.to_thread(self.brain.stop)
        except (BrainUnavailable, BrainHTTPError):
            return False

    async def _handle_stop(self, action: BrainAction) -> None:
        # The brain assigns monotonically increasing action ids. Any older
        # action that has been received but not yet started must not begin now.
        self._cancelled_before = max(self._cancelled_before, action.id)
        # Keep the active speech slot until its worker observes cancellation;
        # this prevents a second speech from overtaking the stop cleanup.
        state = self._active_speech
        if state is not None:
            state.cancel.set()
            if not state.future.done():
                state.future.set_result(False)
        self._cancel_body_waiters("body_stopped")
        failures: list[str] = []
        for command in ("stop_speech", "stop_action", "stop_move"):
            try:
                result = await self._call_body(command)
            except (BodyUnavailable, BodyProtocolError) as exc:
                failures.append(f"{command}:{type(exc).__name__}")
                continue
            if not result.ok and result.error_code != "not_running":
                failures.append(f"{command}:{result.error_code or 'unknown'}")
        if failures:
            await self._finish(action, "failed", "stop_partial " + " ".join(failures))
        else:
            await self._finish(action, "done", "stopped")

    # ------------------------------------------------------------------ body events
    def _dispatch_events(self, events: Iterable[Any]) -> None:
        for event in events:
            if not isinstance(event, dict):
                continue
            name = event.get("event")
            if name == "action_finished":
                action_name = event.get("action")
                if isinstance(action_name, str):
                    self._resolve_gesture(action_name, bool(event.get("success")))
            elif name == "move_finished":
                waiter = self._move_waiter
                if waiter is not None and not waiter.done():
                    waiter.set_result(bool(event.get("success")))
            elif name in ("speech_finished", "speech_stopped"):
                state = self._active_speech
                if state is not None and state.awaiting_end and not state.future.done():
                    state.future.set_result(name == "speech_finished")
            # emotion_changed, mode_changed and unknown future events are
            # harmless diagnostics. poll_events already consumed them.

    async def _poll_events_loop(self) -> None:
        state_check_countdown = 10
        while not self._closing.is_set():
            try:
                result = await self._call_body("poll_events")
            except asyncio.CancelledError:
                raise
            except (BodyUnavailable, BodyProtocolError):
                self._body_ready.clear()
                self._last_body_emotion = None
            else:
                if result.ok:
                    events = result.data.get("events", [])
                    if isinstance(events, list):
                        self._dispatch_events(events)
                    # get_state remains the authority for Play/Simulate; a
                    # queued event alone cannot establish body readiness.
                elif result.error_code == "not_running":
                    self._body_ready.clear()
                    self._last_body_emotion = None
            # Upstream poll_events() succeeds even after Play stops. Periodically
            # ask get_state so a restarted Simulate starts with a fresh warm-up
            # instead of leaving _body_ready stale from the old world.
            if self.config.warm_up_body and self._body_ready.is_set():
                state_check_countdown -= 1
                if state_check_countdown <= 0:
                    state_check_countdown = 10
                    try:
                        state = await self._call_body("get_state")
                    except (BodyUnavailable, BodyProtocolError):
                        pass
                    else:
                        if state.ok and not state.data.get("running"):
                            self._body_ready.clear()
                            self._last_body_emotion = None
                            log.info("UE body left Play/Simulate; waiting for the next session")
            try:
                await asyncio.sleep(self.config.poll_interval_seconds)
            except asyncio.CancelledError:
                raise
