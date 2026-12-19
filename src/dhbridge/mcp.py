"""Client for the Unreal editor body MCP, plus the typed-body command allowlist."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import threading
import urllib.error
import urllib.request
from typing import Any

from . import __version__


# These are the reviewed body API 0.3.0 commands the bridge may send. Kept
# deliberately smaller than the upstream command list: no raw rig control and
# no arbitrary Python command from the brain crosses this boundary.
BODY_COMMANDS = frozenset({
    "get_version", "get_state", "poll_events",
    "set_mode", "set_emotion",
    "play_action", "stop_action", "move_to", "stop_move", "face_target",
    "speak_start", "speak_audio", "speak_end", "stop_speech", "stand",
})
REQUIRED_BODY_COMMANDS = (
    "get_version", "get_state", "poll_events", "set_emotion",
    "play_action", "stop_action", "speak_start", "speak_audio",
    "speak_end", "stop_speech", "face_target", "stop_move",
)


class BodyUnavailable(RuntimeError):
    """The editor/MCP endpoint cannot be reached."""


class BodySessionExpired(BodyUnavailable):
    """The MCP server rejected our session before running the tool call."""


class BodyProtocolError(RuntimeError):
    """The MCP endpoint replied with something outside the reviewed protocol."""


@dataclass(frozen=True)
class BodyResult:
    command: str
    ok: bool
    error_code: str = ""
    error_message: str = ""
    warnings: tuple[str, ...] = ()
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, command: str, payload: Any) -> "BodyResult":
        if not isinstance(payload, dict):
            raise BodyProtocolError("DH_API payload must be an object")
        if payload.get("command") != command or not isinstance(payload.get("ok"), bool):
            raise BodyProtocolError("DH_API payload has the wrong command/envelope")
        error = payload.get("error")
        code = message = ""
        if isinstance(error, dict):
            code = str(error.get("code", ""))
            message = str(error.get("message", ""))
        warnings = payload.get("warnings", [])
        if not isinstance(warnings, list):
            warnings = []
        data = {
            key: value for key, value in payload.items()
            if key not in {"ok", "command", "error", "warnings"}
        }
        return cls(
            command=command, ok=payload["ok"], error_code=code,
            error_message=message, warnings=tuple(str(value) for value in warnings),
            data=data,
        )


def _reject_proxies() -> urllib.request.OpenerDirector:
    # Both upstream services are loopback-only. A broken desktop HTTP proxy
    # must not intercept health checks or action acknowledgements.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class McpBodyClient:
    """Synchronous MCP Streamable-HTTP client using only the Python stdlib.

    Each call uses the upstream body's documented `execute_python` tool. The
    command allowlist and JSON payload are base64-encoded so brain-provided text
    is always data, never pasted into the Python program as source.
    """

    def __init__(self, url: str = "http://127.0.0.1:8000/mcp", *, timeout: float = 15.0):
        self.url = url
        self.timeout = timeout
        self.session: str | None = None
        self._next_id = 0
        self._opener = _reject_proxies()
        self._lock = threading.RLock()
        self.server_info: dict[str, Any] = {}
        self._initialized = False
        self.session_recoveries = 0

    def initialize(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._initialized and not force:
                return self.server_info
            self.session = None
            self._initialized = False
            self._next_id = 0
            reply = self._post({
                "jsonrpc": "2.0", "id": self._id(), "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26", "capabilities": {},
                    "clientInfo": {"name": "digitalhuman-body-bridge", "version": __version__},
                },
            })
            if not isinstance(reply, dict) or not isinstance(reply.get("result"), dict):
                raise BodyProtocolError("MCP initialize returned no result")
            self._post(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}, has_body=False,
            )
            self.server_info = dict(reply["result"].get("serverInfo", {}))
            self._initialized = True
            return self.server_info

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _post(self, payload: dict, *, has_body: bool = True) -> Any:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "digitalhuman-body-bridge/0.1",
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self.session = session
                text = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except OSError:
                pass
            message = f"body MCP HTTP {exc.code}: {detail}"
            if exc.code in (400, 404) and payload.get("method") == "tools/call":
                # A response from the HTTP layer before tools/call returns is a
                # rejected request, not a tool execution. A 400/404 there is
                # typically a stale `Mcp-Session-Id` after the UE editor
                # restarted. call() re-initializes and retries this once.
                raise BodySessionExpired(message) from exc
            raise BodyUnavailable(message) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BodyUnavailable(f"body MCP unreachable: {exc}") from exc
        data = self._decode_reply(text)
        if not has_body:
            return data
        if data is None:
            raise BodyProtocolError("empty MCP reply")
        if not isinstance(data, dict):
            raise BodyProtocolError("MCP reply must be an object")
        if data.get("error"):
            raise BodyProtocolError(f"MCP transport error: {str(data['error'])[:200]}")
        return data

    @staticmethod
    def _decode_reply(text: str) -> Any:
        data = None
        # The upstream accepts either a plain JSON response or SSE frames.
        for line in text.splitlines():
            if line.startswith("data:"):
                try:
                    data = json.loads(line[5:].strip())
                except json.JSONDecodeError as exc:
                    raise BodyProtocolError("MCP SSE data is not JSON") from exc
        if data is None and text.strip().startswith("{"):
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise BodyProtocolError("MCP JSON reply is malformed") from exc
        return data

    def call(self, command: str, **arguments: Any) -> BodyResult:
        if command not in BODY_COMMANDS:
            raise ValueError(f"body command not in bridge allowlist: {command}")
        with self._lock:
            if not self._initialized:
                self.initialize()
            try:
                return self._call_once(command, arguments)
            except BodySessionExpired:
                # UE editor Play/Simulate can restart the MCP tool session.
                # The previous request was refused at the HTTP session layer
                # and never reached execute_python, so one retry after a fresh
                # initialize is safe even for play_action/speak_*.
                self.session_recoveries += 1
                self.initialize(force=True)
                return self._call_once(command, arguments)

    def _call_once(self, command: str, arguments: dict[str, Any]) -> BodyResult:
        """Send one tools/call through the reviewed execute_python envelope."""
        inner = base64.b64encode(json.dumps(
            {"command": command, "args": arguments},
            ensure_ascii=False, allow_nan=False, separators=(",", ":"),
        ).encode("utf-8")).decode("ascii")
        source = (
            "import base64,json\n"
            f"request=json.loads(base64.b64decode({inner!r}))\n"
            "import digital_human_api as api\n"
            "print(api.report(api.call(request['command'], **request['args'])))\n"
        )
        wrapped = base64.b64encode(source.encode("utf-8")).decode("ascii")
        code = f"import base64;exec(base64.b64decode({wrapped!r}))"
        reply = self._post({
            "jsonrpc": "2.0", "id": self._id(), "method": "tools/call",
            "params": {"name": "execute_python", "arguments": {"python": code}},
        })
        result = reply.get("result") if isinstance(reply, dict) else None
        if not isinstance(result, dict):
            raise BodyProtocolError("MCP tools/call returned no result")
        text = "".join(
            part.get("text", "") for part in result.get("content", [])
            if isinstance(part, dict)
        )
        if result.get("isError"):
            raise BodyProtocolError("body tool error: " + text[-300:])
        payload = None
        for line in text.splitlines():
            if line.startswith("DH_API "):
                try:
                    payload = json.loads(line[len("DH_API "):])
                except json.JSONDecodeError as exc:
                    raise BodyProtocolError("DH_API line is malformed") from exc
        if payload is None:
            raise BodyProtocolError("body reply has no DH_API result: " + text[-300:])
        return BodyResult.from_payload(command, payload)

    def get_version(self) -> BodyResult:
        return self.call("get_version")

    def check_compatibility(self) -> tuple[bool, str, BodyResult]:
        """Check the body version and the commands the bridge depends on."""
        result = self.get_version()
        if not result.ok:
            return False, f"get_version refused: {result.error_message}", result
        version = str(result.data.get("api", ""))
        implemented = set(result.data.get("implemented") or [])
        missing = sorted(set(REQUIRED_BODY_COMMANDS) - implemented)
        if missing:
            return False, f"body API {version} lacks commands: {', '.join(missing)}", result
        try:
            parts = [int(part) for part in version.split(".")]
        except ValueError:
            return False, f"body returned an unparseable API version: {version!r}", result
        if len(parts) < 2 or parts[0] != 0 or parts[1] < 3:
            return False, f"body API {version} is older than required 0.3.x", result
        return True, f"body API {version}", result
