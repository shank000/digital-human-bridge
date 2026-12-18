import threading
import time

import pytest

from dhbridge.mcp import (
    BODY_COMMANDS, BodyProtocolError, BodyUnavailable, McpBodyClient,
)
from dhbridge.sim import FakeMcpBodyServer, SimBody, decode_bridge_program


def test_real_loopback_mcp_roundtrip_and_session_are_used():
    sim = SimBody(duration_scale=0.02)
    with FakeMcpBodyServer(sim) as server:
        client = McpBodyClient(server.url, timeout=3)
        info = client.initialize()
        assert info["name"] == "simulated-digital-human"
        assert client.session == "sim-session-1"
        compatible, message, version = client.check_compatibility()
        assert compatible and "0.3.0" in message
        assert version.data["api"] == "0.3.0"
        assert server.posts >= 3  # initialize, initialized notification, version
        result = client.call("set_emotion", label="happy", fade_seconds=0.3)
        assert result.ok and result.data["emotion"] == "happy"
        state = client.call("get_state")
        assert state.ok and state.data["emotion"] == "happy"
        assert client.call("play_action", name="wave").ok
        assert client.call("speak_start", sample_rate=24000).ok
        assert client.call("speak_audio", audio_base64="AAA=").ok
        assert client.call("speak_end").ok
        client._initialized = False  # reconnect handshake gets a fresh JSON-RPC id sequence
        client.initialize()
        assert client.session == "sim-session-1"


def test_mcp_program_is_data_not_source_and_payload_is_allowlisted():
    sim = SimBody()
    with FakeMcpBodyServer(sim) as server:
        client = McpBodyClient(server.url, timeout=3)
        # A hostile string stays a JSON string decoded inside the approved body
        # API; it cannot add a Python statement or read another command.
        hostile = "happy'); __import__('os').system('echo PWNED'); ('"
        result = client.call("set_emotion", label=hostile)
        assert not result.ok and result.error_code == "invalid_argument"
        assert [name for name, _args in sim.calls] == ["set_emotion"]
        with pytest.raises(ValueError, match="allowlist"):
            client.call("set_control", part="body", name="head_ctrl")
        with pytest.raises(ValueError, match="allowlist"):
            client.call("execute_python")
        with pytest.raises(ValueError):
            client.call("__import__('os').system('whoami')")
        # The simulator's decoder is intentionally just a JSON reader, never eval.
        with pytest.raises(ValueError):
            decode_bridge_program("print('not a bridge envelope')")


def test_sse_and_json_response_parsing():
    assert McpBodyClient._decode_reply('{"jsonrpc":"2.0","id":1,"result":{}}')["id"] == 1
    assert McpBodyClient._decode_reply(
        'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"ok":true}}\n\n'
    )["result"]["ok"] is True
    with pytest.raises(BodyProtocolError):
        McpBodyClient._decode_reply("data: not-json\n")
    with pytest.raises(BodyProtocolError):
        McpBodyClient._decode_reply("{bad json")


def test_transport_failure_and_protocol_error_are_distinct():
    client = McpBodyClient("http://127.0.0.1:1/mcp", timeout=0.3)
    with pytest.raises(BodyUnavailable):
        client.initialize()


def test_client_reports_tool_error_when_server_sends_bad_envelope():
    class BadClient(McpBodyClient):
        def _post(self, payload, *, has_body=True):
            if payload.get("method") == "initialize":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": {"serverInfo": {"name": "bad"}}}
            if payload.get("method") == "notifications/initialized":
                return None
            return {"jsonrpc": "2.0", "id": payload["id"], "result": {
                "isError": False, "content": [{"type": "text", "text": "hello but no DH_API"}]}}

    client = BadClient("http://unused.invalid/mcp")
    client.initialize()
    with pytest.raises(BodyProtocolError, match="no DH_API"):
        client.call("get_version")


def test_sim_body_reported_warnings_are_preserved():
    sim = SimBody()
    with FakeMcpBodyServer(sim) as server:
        client = McpBodyClient(server.url, timeout=3)
        result = client.call("set_emotion", label="happy", fade_seconds=0.3, intensity=0.4)
        assert result.ok and result.warnings
        assert "intensity was ignored" in " ".join(result.warnings)
