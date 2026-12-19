"""HTTP and WebSocket client for the brain's external-embodiment protocol."""

from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, AsyncIterator

from .config import Config
from .contracts import BrainAction, Receipt, clean_detail, parse_action_message
from .speech import VoiceAudio, build_speech_request, decode_voice_ndjson


class BrainUnavailable(RuntimeError):
    """The brain's loopback service cannot be reached."""


class BrainHTTPError(RuntimeError):
    """The brain returned a non-2xx response; its detail is safe to log."""

    def __init__(self, status: int, detail: str = ""):
        self.status = status
        self.detail = detail[:300]
        super().__init__(f"brain HTTP {status}: {self.detail}")


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class BrainClient:
    """Blocking REST calls plus an async WebSocket action stream."""

    def __init__(self, config: Config):
        self.config = config
        self.base = config.brain_url.rstrip("/")
        self._opener = _opener()

    def _request(
        self, method: str, path: str, payload: Any | None = None, *,
        timeout: float | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        url = self.base + path
        headers = {"Accept": "application/json", "User-Agent": "digitalhuman-body-bridge/0.1"}
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=timeout or self.config.brain_timeout_seconds) as response:
                return response.read(), {key.lower(): value for key, value in response.headers.items()}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                raw = exc.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                detail = str(parsed.get("detail", raw)) if isinstance(parsed, dict) else raw
            except (OSError, ValueError, TypeError):
                pass
            raise BrainHTTPError(exc.code, clean_detail(detail)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BrainUnavailable(f"brain unreachable: {exc}") from exc

    def _json(self, method: str, path: str, payload: Any | None = None) -> Any:
        raw, _headers = self._request(method, path, payload)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BrainUnavailable("brain returned non-JSON") from exc

    def state(self) -> dict[str, Any]:
        state = self._json("GET", "/api/state")
        if not isinstance(state, dict) or "emotion" not in state:
            raise BrainUnavailable("service at brain_url is not DigitalHuman (missing emotion)")
        return state

    def ack(self, receipts: list[Receipt]) -> list[int]:
        if not receipts:
            return []
        if len(receipts) > 64:
            raise ValueError("a batch may carry at most 64 receipts")
        result = self._json("POST", "/api/ack", [receipt.to_json() for receipt in receipts])
        if not isinstance(result, dict) or not isinstance(result.get("accepted"), list):
            raise BrainUnavailable("brain /api/ack returned an unexpected shape")
        return [value for value in result["accepted"] if type(value) is int]

    def stop(self) -> bool:
        result = self._json("POST", "/api/stop", None)
        return bool(isinstance(result, dict) and result.get("interrupted"))

    def fetch_voice(self, action: BrainAction) -> VoiceAudio:
        request = build_speech_request(action, voice_id=self.config.voice_id)
        raw, headers = self._request(
            "POST", "/api/voice/stream", request,
            timeout=self.config.voice_timeout_seconds,
        )
        try:
            rate = int(headers.get("x-pcm-rate", "24000"))
        except ValueError:
            rate = 24000
        return decode_voice_ndjson(
            raw.decode("utf-8", errors="replace").splitlines(), sample_rate=rate,
        )

    async def iter_motion(self) -> AsyncIterator[list[BrainAction]]:
        """Yield pending-action batches until the socket closes.

        This opens one upstream WebSocket. Reconnection and backoff belong to the
        runtime. `proxy=None` is important on a desktop with an unrelated system
        HTTP proxy: both ends of this channel are loopback.
        """
        try:
            from websockets.asyncio.client import connect
        except ImportError as exc:  # pragma: no cover - exercised by packaging
            raise RuntimeError("websockets>=15 is required for the live stream") from exc
        kwargs: dict[str, Any] = {
            "open_timeout": self.config.brain_timeout_seconds,
            "ping_interval": 20, "ping_timeout": 20, "max_size": 4 * 1024 * 1024,
        }
        try:
            import inspect
            if "proxy" in inspect.signature(connect).parameters:
                kwargs["proxy"] = None
        except (TypeError, ValueError):
            pass
        async with connect(self.config.motion_ws_url, **kwargs) as socket:
            async for raw in socket:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                try:
                    payload = json.loads(raw)
                except (TypeError, json.JSONDecodeError) as exc:
                    from .contracts import ContractError
                    raise ContractError("brain WebSocket frame is not JSON") from exc
                yield parse_action_message(payload)

    def check(self) -> tuple[bool, str]:
        try:
            state = self.state()
        except (BrainUnavailable, BrainHTTPError) as exc:
            return False, str(exc)
        model = state.get("model") if isinstance(state.get("model"), dict) else {}
        return True, (
            f"brain reachable; model={model.get('name', '?')} "
            f"status={model.get('status', '?')} phase={state.get('phase', '?')}"
        )


async def ack_receipts(client: BrainClient, receipts: list[Receipt]) -> list[int]:
    """Async convenience wrapper used by the runtime."""
    return await asyncio.to_thread(client.ack, receipts)


class ExponentialBackoff:
    """Small deterministic sleep bound for brain WebSocket reconnect loops."""

    def __init__(self, minimum: float, maximum: float):
        self.minimum = minimum
        self.maximum = maximum
        self._next = minimum

    def reset(self) -> None:
        self._next = self.minimum

    async def wait(self) -> None:
        delay = self._next
        self._next = min(self.maximum, self._next * 2)
        await asyncio.sleep(delay)
