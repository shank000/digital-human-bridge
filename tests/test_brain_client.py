import asyncio
from dataclasses import replace
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest

from dhbridge.brain import BrainClient, BrainHTTPError
from dhbridge.config import Config
from dhbridge.contracts import BrainAction, Receipt


class BrainHTTPServer:
    def __init__(self):
        self.requests = []
        self.payloads = {}
        self.received = {}

        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status, payload):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                owner.requests.append(("GET", self.path))
                if self.path == "/api/state":
                    self._json(200, {
                        "emotion": {"name": "欣喜"}, "phase": "idle", "revision": 3,
                        "model": {"name": "deepseek-flash", "status": "已连接"},
                    })
                else:
                    self._json(404, {"detail": "not found"})

            def do_POST(self):  # noqa: N802
                owner.requests.append(("POST", self.path))
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b""
                if self.path == "/api/ack":
                    receipts = json.loads(raw) if raw else []
                    owner.received.setdefault("acks", []).extend(receipts)
                    self._json(200, {"accepted": [r["action_id"] for r in receipts]})
                elif self.path == "/api/stop":
                    self._json(200, {"interrupted": True})
                elif self.path == "/api/voice/stream":
                    request = json.loads(raw)
                    owner.payloads["voice"] = request
                    if request.get("text") == "bad":
                        self._json(409, {"detail": "语音服务未配置 " + "x" * 200})
                        return
                    pcm = b"\x01\x00" * 240
                    body = (
                        json.dumps({"cue": {"kind": "boundary"}}) + "\n" +
                        json.dumps({"pcm": __import__("base64").b64encode(pcm).decode()}) + "\n" +
                        json.dumps({"done": True}) + "\n"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.send_header("X-PCM-Rate", "24000")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self._json(404, {"detail": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def test_brain_http_state_ack_stop_and_voice_payload():
    with BrainHTTPServer() as server:
        cfg = replace(Config(), brain_url=server.url, voice_id="tide")
        client = BrainClient(cfg)
        ok, message = client.check()
        assert ok and "deepseek-flash" in message and "欣喜" not in message
        assert client.state()["emotion"]["name"] == "欣喜"
        receipt = Receipt(22, "done", "audio-ended")
        assert client.ack([receipt]) == [22]
        assert server.received["acks"] == [receipt.to_json()]
        assert client.stop() is True
        action = BrainAction(23, "speak", {
            "text": "你好", "delivery": {"name": "欣喜", "intensity": 0.8, "rests": [1]},
        })
        audio = client.fetch_voice(action)
        assert audio.sample_rate == 24000 and audio.pcm == b"\x01\x00" * 240
        voice = server.payloads["voice"]
        assert voice["speech_action"] == 23 and voice["mood"] == "欣喜"
        assert voice["voice_id"] == "tide" and voice["text"] == "你好"
        assert voice["rests"] == [1] and voice["cues"] is False
        assert ("POST", "/api/ack") in server.requests
        assert ("POST", "/api/stop") in server.requests


def test_brain_error_detail_is_bounded_and_status_preserved():
    with BrainHTTPServer() as server:
        client = BrainClient(replace(Config(), brain_url=server.url))
        with pytest.raises(BrainHTTPError) as caught:
            client.fetch_voice(BrainAction(9, "speak", {"text": "bad"}))
        assert caught.value.status == 409
        assert len(caught.value.detail) <= 120
        assert "语音服务未配置" in caught.value.detail


def test_non_digitalhuman_or_bad_service_fails_check(monkeypatch):
    client = BrainClient(Config(brain_url="http://127.0.0.1:1"))
    assert client.check()[0] is False


def test_brain_motion_websocket_yields_typed_actions():
    from websockets.asyncio.server import serve

    async def handler(websocket):
        await websocket.send(json.dumps({"now": 1.0, "actions": [
            {"id": 5, "at": 0.1, "kind": "gesture", "args": {"name": "wave"}, "status": "pending"},
        ]}))
        await asyncio.sleep(0.1)
        await websocket.close()

    async def scenario():
        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = replace(
                Config(), brain_url=f"http://127.0.0.1:{port}",
                brain_ws_url=f"ws://127.0.0.1:{port}/ws/motion",
                brain_timeout_seconds=2.0,
            )
            client = BrainClient(cfg)
            batches = [batch async for batch in client.iter_motion()]
            return batches

    batches = asyncio.run(scenario())
    assert len(batches) == 1 and isinstance(batches[0][0], BrainAction)
    assert batches[0][0].kind == "gesture" and batches[0][0].args["name"] == "wave"
