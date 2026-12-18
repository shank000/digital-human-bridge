"""A small offline stand-in for the UE body, used by the demo and tests only.

It speaks the same MCP envelope and the subset of Body API 0.3.0 the bridge
uses. It is deliberately not a physics or MetaHuman renderer: it proves the
message path and completion-event ordering without requiring Unreal Engine.
"""

from __future__ import annotations

import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import threading
import time
from typing import Any

from .contracts import Receipt, clamp
from .mcp import BodyResult, REQUIRED_BODY_COMMANDS


ALL_COMMANDS = (
    "get_version", "get_state", "poll_events", "set_mode", "set_emotion",
    "speak_start", "speak_audio", "speak_end", "stop_speech",
    "play_action", "stop_action", "move_to", "stop_move", "face_target",
    "stand",
)
ACTION_DURATIONS = {
    "nod": 0.8, "shake_head": 1.3, "wave": 2.2,
    "point": 1.2, "offer_hand": 1.5, "custom": 1.0,
}
EMOTIONS = ("idle", "happy", "sad", "fear", "surprise", "anger")


class SimBody:
    def __init__(self, duration_scale: float = 1.0):
        self.duration_scale = duration_scale
        self.lock = threading.RLock()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.running = True
        self.mode = "in_place"
        self.emotion: str | None = None
        self.action: str | None = None
        self.action_until = 0.0
        self.moving: str | None = None
        self.move_until = 0.0
        self.emotion_fading = False
        self.fade_until = 0.0
        self.speech_active = False
        self.speech_until = 0.0
        self.speech_buffer: bytearray | None = None
        self.speech_rate = 24000
        self.last_duration = 0.0
        self.events: list[dict[str, Any]] = []

    # ---- event clock -------------------------------------------------
    def _advance(self, now: float) -> None:
        if self.action and now >= self.action_until:
            name, self.action, self.action_until = self.action, None, 0.0
            self.events.append({"event": "action_finished", "action": name, "success": True})
        if self.emotion_fading and now >= self.fade_until:
            self.emotion_fading = False
        if self.speech_active and now >= self.speech_until:
            self.speech_active = False
            self.events.append({"event": "speech_finished", "duration": self.last_duration})
        if self.moving and now >= self.move_until:
            self.moving = None
            self.events.append({"event": "move_finished", "success": True})

    def _ok(self, command: str, **fields: Any) -> dict[str, Any]:
        return {"ok": True, "command": command, "error": None, "warnings": [], **fields}

    def _err(self, command: str, code: str, message: str) -> dict[str, Any]:
        return {"ok": False, "command": command, "error": {"code": code, "message": message}, "warnings": []}

    def _cancel_action(self) -> None:
        if self.action:
            name, self.action, self.action_until = self.action, None, 0.0
            self.events.append({"event": "action_finished", "action": name, "success": False})

    def _stop_move(self, success: bool = False) -> bool:
        if self.moving:
            self.moving = None
            self.events.append({"event": "move_finished", "success": success})
            return True
        return False

    # ---- API ---------------------------------------------------------
    def get_version(self) -> dict[str, Any]:
        return self._ok("get_version", api="0.3.0", commands=list(ALL_COMMANDS), implemented=sorted(ALL_COMMANDS))

    def get_state(self) -> dict[str, Any]:
        with self.lock:
            now = time.monotonic()
            self._advance(now)
            if not self.running:
                return self._ok(
                    "get_state", running=False, mode=self.mode, emotion=None,
                    speaking=False, action=None, moving=None, position=None,
                    yaw=None, expression_fading=False,
                )
            return self._ok(
                "get_state", running=True, mode=self.mode, emotion=self.emotion,
                speaking=self.speech_active, action=self.action, moving=self.moving,
                position=[0.0, 0.0], yaw=0.0, expression_fading=self.emotion_fading,
                body={"driver": "rig" if self.action else "none", "clip": None, "face_rig": self.speech_active},
            )

    def poll_events(self) -> dict[str, Any]:
        with self.lock:
            self._advance(time.monotonic())
            events, self.events[:] = list(self.events), []
            return self._ok("poll_events", events=events)

    def set_mode(self, mode: str = "in_place") -> dict[str, Any]:
        with self.lock:
            if mode not in ("in_place", "interactive"):
                return self._err("set_mode", "invalid_argument", "unknown mode")
            if mode != self.mode:
                self.mode = mode
                self.events.append({"event": "mode_changed", "mode": mode})
            return self._ok("set_mode", mode=mode)

    def set_emotion(self, label: str = "idle", fade_seconds: float = 0.0, intensity: float = 1.0) -> dict[str, Any]:
        with self.lock:
            if label not in EMOTIONS:
                return self._err("set_emotion", "invalid_argument", "unknown emotion label")
            if not self.running:
                return self._err("set_emotion", "not_running", "not running")
            if type(fade_seconds) not in (int, float) or fade_seconds < 0:
                return self._err("set_emotion", "invalid_argument", "fade_seconds must be >= 0")
            previous, self.emotion = self.emotion, label
            warnings = []
            if fade_seconds > 0:
                self.emotion_fading = True
                self.fade_until = time.monotonic() + fade_seconds * self.duration_scale
            if self.speech_active:
                warnings.append("applied when the speech ends: the face is busy moving the jaw")
            if intensity != 1.0:
                warnings.append("intensity was ignored: every expression plays at full strength for now")
            if previous != label:
                self.events.append({"event": "emotion_changed", "emotion": label})
            return self._ok(
                "set_emotion", emotion=label, fade_applied=fade_seconds > 0,
                intensity_applied=intensity == 1.0, warnings=warnings,
            )

    def play_action(self, name: str = "nod", speed: float = 1.0, direction: Any = None, phases: Any = None) -> dict[str, Any]:
        with self.lock:
            if name not in ACTION_DURATIONS:
                return self._err("play_action", "invalid_argument", "unknown action")
            if type(speed) not in (int, float) or speed <= 0:
                return self._err("play_action", "invalid_argument", "speed must be > 0")
            if not self.running:
                return self._err("play_action", "not_running", "not running")
            if self.moving:
                self._stop_move(False)
            self._cancel_action()
            now = time.monotonic()
            duration = ACTION_DURATIONS[name] / speed
            self.action = name
            self.action_until = now + duration * self.duration_scale
            return self._ok("play_action", action=name, duration=round(duration, 2))

    def stop_action(self) -> dict[str, Any]:
        with self.lock:
            if not self.running:
                return self._err("stop_action", "not_running", "not running")
            stopped = self.action is not None
            self._cancel_action()
            return self._ok("stop_action", stopped=stopped)

    def face_target(self, x: float = 0.0, y: float = 0.0) -> dict[str, Any]:
        with self.lock:
            if type(x) not in (int, float) or type(y) not in (int, float):
                return self._err("face_target", "invalid_argument", "x and y must be numbers")
            if not self.running:
                return self._err("face_target", "not_running", "not running")
            self._cancel_action()
            self._stop_move(False)
            self.moving = "turning"
            estimate = 0.8
            self.move_until = time.monotonic() + estimate * self.duration_scale
            return self._ok("face_target", yaw_deg=0.0, estimate=estimate, target=[x, y])

    def stop_move(self) -> dict[str, Any]:
        with self.lock:
            stopped = self._stop_move(False)
            return self._ok("stop_move", stopped=stopped)

    def speak_start(self, sample_rate: int = 16000, channels: int = 1, encoding: str = "pcm_s16le") -> dict[str, Any]:
        with self.lock:
            if not self.running:
                return self._err("speak_start", "not_running", "not running")
            if self.speech_active:
                return self._err("speak_start", "invalid_state", "still speaking")
            if type(sample_rate) is not int or not 8000 <= sample_rate <= 48000:
                return self._err("speak_start", "invalid_argument", "bad sample_rate")
            if channels != 1 or encoding != "pcm_s16le":
                return self._err("speak_start", "invalid_argument", "only mono pcm_s16le")
            self.speech_rate = sample_rate
            self.speech_buffer = bytearray()
            return self._ok("speak_start", sample_rate=sample_rate, channels=1, encoding=encoding, buffered=0.0)

    def speak_audio(self, audio_base64: str = "") -> dict[str, Any]:
        with self.lock:
            if self.speech_buffer is None:
                return self._err("speak_audio", "invalid_state", "speak_start was not called")
            try:
                chunk = base64.b64decode(audio_base64, validate=True)
            except Exception:
                return self._err("speak_audio", "invalid_argument", "invalid base64")
            if not chunk or len(chunk) % 2:
                return self._err("speak_audio", "invalid_argument", "chunk cuts a 16-bit sample")
            if len(self.speech_buffer) + len(chunk) > self.speech_rate * 2 * 120:
                return self._err("speak_audio", "invalid_argument", "utterance exceeds 120 seconds")
            self.speech_buffer += chunk
            return self._ok("speak_audio", buffered=round(len(self.speech_buffer) / (2 * self.speech_rate), 3))

    def speak_end(self) -> dict[str, Any]:
        with self.lock:
            if self.speech_buffer is None or not self.speech_buffer:
                return self._err("speak_end", "invalid_state", "no audio was sent")
            duration = len(self.speech_buffer) / (2 * self.speech_rate)
            self.speech_buffer = None
            self.last_duration = duration
            self.speech_active = True
            # Keep tiny durations observable for accelerated tests/demo.
            self.speech_until = time.monotonic() + max(duration * self.duration_scale, 0.001)
            return self._ok("speak_end", duration=round(duration, 3))

    def stop_speech(self) -> dict[str, Any]:
        with self.lock:
            if not self.running:
                return self._err("stop_speech", "not_running", "not running")
            stopped = self.speech_active
            self.speech_active = False
            self.speech_buffer = None
            if stopped:
                self.events.append({"event": "speech_stopped"})
            return self._ok("stop_speech", stopped=stopped)

    def call(self, command: str, **arguments: Any) -> BodyResult:
        with self.lock:
            visible = {
                key: ("<audio %d chars>" % len(value) if key == "audio_base64" else value)
                for key, value in arguments.items()
            }
            self.calls.append((command, visible))
            if command not in ALL_COMMANDS:
                payload = self._err(str(command), "unknown_command", "unknown command")
            else:
                try:
                    payload = getattr(self, command)(**arguments)
                except TypeError as exc:
                    payload = self._err(command, "invalid_argument", str(exc))
        return BodyResult.from_payload(command, payload)


class InProcessBody:
    """Synchronous client with the same methods as McpBodyClient for fast tests."""

    def __init__(self, sim: SimBody):
        self.sim = sim
        self.initialized = False

    def initialize(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.initialized = True
        return {"name": "sim-body", "version": "0.3.0"}

    def check_compatibility(self) -> tuple[bool, str, BodyResult]:
        result = self.sim.call("get_version")
        implemented = set(result.data.get("implemented") or [])
        missing = sorted(set(REQUIRED_BODY_COMMANDS) - implemented)
        return (not missing, "body API 0.3.0 (simulated)" if not missing else "missing commands", result)

    def call(self, command: str, **arguments: Any) -> BodyResult:
        return self.sim.call(command, **arguments)


_INNER_RE = re.compile(r"base64\.b64decode\((['\"])([A-Za-z0-9+/=]+)\1\)")


def decode_bridge_program(code: str) -> tuple[str, dict[str, Any]]:
    """Decode only the bridge's own two-layer base64 JSON envelope.

    The simulator never executes supplied code. It understands the one wire
    shape emitted by McpBodyClient and returns an invalid-argument error for
    anything else.
    """
    outer = _INNER_RE.search(code)
    if not outer:
        raise ValueError("not a bridge execute_python envelope")
    source = base64.b64decode(outer.group(2)).decode("utf-8")
    inner = _INNER_RE.search(source)
    if not inner:
        raise ValueError("missing bridge payload")
    request = json.loads(base64.b64decode(inner.group(2)).decode("utf-8"))
    if not isinstance(request, dict) or not isinstance(request.get("args"), dict):
        raise ValueError("malformed bridge payload")
    return str(request["command"]), request["args"]


class FakeMcpBodyServer:
    """Loopback MCP shim around SimBody for wire-level tests and the offline demo."""

    def __init__(self, sim: SimBody | None = None):
        self.sim = sim or SimBody()
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.url = ""
        self.posts = 0
        self.session_epoch = 1
        self.session_id = "sim-session-1"

    def invalidate_session(self) -> str:
        """Simulate an editor/MCP restart: old session ids are now rejected."""
        self.session_epoch += 1
        self.session_id = f"sim-session-{self.session_epoch}"
        return self.session_id

    def start(self) -> "FakeMcpBodyServer":
        sim = self.sim

        class Handler(BaseHTTPRequestHandler):
            server_version = "SimulatedBody/0.3"

            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, status: int, payload: Any | None = None) -> None:
                owner = self.server.owner  # type: ignore[attr-defined]
                data = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Mcp-Session-Id", owner.session_id)
                if payload is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if data:
                    self.wfile.write(data)

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                owner = self.server.owner  # type: ignore[attr-defined]
                owner.posts += 1
                length = int(self.headers.get("Content-Length", "0"))
                try:
                    request = json.loads(self.rfile.read(length))
                except (ValueError, UnicodeDecodeError):
                    self._send(400, {"error": "bad json"})
                    return
                method = request.get("method")
                if method != "initialize" and self.headers.get("Mcp-Session-Id") != owner.session_id:
                    self._send(404, {"error": "session not found"})
                    return
                if method == "initialize":
                    self._send(200, {"jsonrpc": "2.0", "id": request.get("id"), "result": {
                        "protocolVersion": "2025-03-26",
                        "serverInfo": {"name": "simulated-digital-human", "version": "0.3.0"},
                        "capabilities": {"tools": {}},
                    }})
                elif method == "notifications/initialized":
                    self._send(202)
                elif method == "tools/call":
                    params = request.get("params") or {}
                    try:
                        if params.get("name") != "execute_python":
                            raise ValueError("unknown tool")
                        code = (params.get("arguments") or {}).get("python", "")
                        command, args = decode_bridge_program(code)
                    except (ValueError, TypeError, KeyError, UnicodeDecodeError) as exc:
                        self._send(200, {"jsonrpc": "2.0", "id": request.get("id"), "result": {
                            "isError": True, "content": [{"type": "text", "text": str(exc)}],
                        }})
                        return
                    result = owner.sim.call(command, **args)
                    payload: dict[str, Any] = {
                        "ok": result.ok, "command": result.command,
                        "error": ({"code": result.error_code, "message": result.error_message}
                                  if not result.ok else None),
                        "warnings": list(result.warnings), **result.data,
                    }
                    self._send(200, {"jsonrpc": "2.0", "id": request.get("id"), "result": {
                        "isError": False, "content": [{"type": "text", "text": "DH_API " + json.dumps(payload, ensure_ascii=False)}],
                    }})
                else:
                    self._send(200, {"jsonrpc": "2.0", "id": request.get("id"), "error": {"message": "method not found"}})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.owner = self  # type: ignore[attr-defined]
        self.server = server
        self.thread = threading.Thread(target=server.serve_forever, daemon=True, name="sim-body-mcp")
        self.thread.start()
        self.url = f"http://127.0.0.1:{server.server_port}/mcp"
        return self

    def close(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread:
            self.thread.join(timeout=2)
            self.thread = None

    def __enter__(self) -> "FakeMcpBodyServer":
        return self.start()

    def __exit__(self, *args: Any) -> None:
        self.close()
