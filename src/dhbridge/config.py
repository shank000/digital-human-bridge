"""Configuration for the bridge. No secrets belong in this file."""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path
import os
import tomllib


class ConfigError(ValueError):
    """The bridge configuration is missing or invalid."""


@dataclass(frozen=True)
class Config:
    brain_url: str = "http://127.0.0.1:8765"
    # Optional override. Empty means derive ws://.../ws/motion from brain_url.
    brain_ws_url: str = ""
    body_url: str = "http://127.0.0.1:8000/mcp"
    state_db: str = "var/bridge.sqlite3"

    voice_id: str = ""  # empty lets the brain choose its configured default voice
    voice_enabled: bool = True
    voice_timeout_seconds: float = 120.0
    speech_timeout_seconds: float = 180.0
    speech_chunk_seconds: float = 0.4

    gesture_speed: float = 1.0
    gesture_timeout_seconds: float = 30.0
    # When a Play/Simulate session starts, put the UI body into its natural
    # stance and idle face before delivering actions. Off by default so the
    # existing bridge contract/tests stay unchanged; enable in dhbridge.toml
    # when driving the real digital-human-body project.
    warm_up_body: bool = False
    # "ignore" (v1 default) or "face_target". face_target turns the whole body
    # using world.look()'s xyz = [right, up, forward] metres, not eye-only gaze.
    gaze_mode: str = "ignore"
    move_timeout_seconds: float = 15.0

    emotion_fade_min: float = 0.25
    emotion_fade_max: float = 0.60
    poll_interval_seconds: float = 0.12
    body_timeout_seconds: float = 15.0
    brain_timeout_seconds: float = 10.0
    reconnect_min_seconds: float = 1.0
    reconnect_max_seconds: float = 15.0
    ready_poll_seconds: float = 2.0
    # An action must not stay claimed forever when UE is closed or not in
    # Play/Simulate. After this many seconds waiting for a running body, close
    # the receipt as failed instead of accumulating tasks/journal claims.
    body_ready_timeout_seconds: float = 30.0
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if not self.brain_url.startswith(("http://", "https://")):
            raise ConfigError("brain_url must start with http:// or https://")
        if self.brain_ws_url and not self.brain_ws_url.startswith(("ws://", "wss://")):
            raise ConfigError("brain_ws_url must start with ws:// or wss://")
        if not self.body_url.startswith(("http://", "https://")):
            raise ConfigError("body_url must start with http:// or https://")
        if self.voice_id not in ("", "stella", "tide", "lingxin"):
            raise ConfigError("voice_id must be empty, stella, tide or lingxin")
        if not 0.0 <= self.emotion_fade_min <= self.emotion_fade_max <= 10.0:
            raise ConfigError("emotion fade bounds must satisfy 0 <= min <= max <= 10")
        if not 0.1 <= self.speech_chunk_seconds <= 1.0:
            raise ConfigError("speech_chunk_seconds must be between 0.1 and 1.0")
        if self.gesture_speed <= 0:
            raise ConfigError("gesture_speed must be greater than zero")
        if self.gaze_mode not in ("ignore", "face_target"):
            raise ConfigError("gaze_mode must be ignore or face_target")
        for name in (
            "voice_timeout_seconds", "speech_timeout_seconds",
            "gesture_timeout_seconds", "move_timeout_seconds",
            "body_timeout_seconds", "brain_timeout_seconds",
            "reconnect_min_seconds", "reconnect_max_seconds",
            "poll_interval_seconds", "ready_poll_seconds", "body_ready_timeout_seconds",
        ):
            if getattr(self, name) <= 0:
                raise ConfigError(f"{name} must be greater than zero")
        if self.reconnect_max_seconds < self.reconnect_min_seconds:
            raise ConfigError("reconnect_max_seconds must be >= reconnect_min_seconds")

    @property
    def motion_ws_url(self) -> str:
        if self.brain_ws_url:
            return self.brain_ws_url
        base = self.brain_url.rstrip("/")
        if base.startswith("https://"):
            base = "wss://" + base[len("https://"):]
        elif base.startswith("http://"):
            base = "ws://" + base[len("http://"):]
        return base + "/ws/motion"

    @property
    def db_path(self) -> Path:
        return Path(self.state_db).expanduser()

    @classmethod
    def from_toml(cls, path: str | os.PathLike[str] | None) -> "Config":
        if path is None:
            raw: dict = {}
            base = Path.cwd()
        else:
            config_path = Path(path).expanduser().resolve()
            try:
                raw = tomllib.loads(config_path.read_text("utf-8"))
            except FileNotFoundError as exc:
                raise ConfigError(f"config file not found: {config_path}") from exc
            except tomllib.TOMLDecodeError as exc:
                raise ConfigError(f"invalid TOML in {config_path}: {exc}") from exc
            base = config_path.parent
        if "bridge" in raw:
            values = raw["bridge"]
            if not isinstance(values, dict):
                raise ConfigError("[bridge] must be a TOML table")
        else:
            values = raw
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(values) - known)
        if unknown:
            raise ConfigError("unknown config keys: " + ", ".join(unknown))
        values = dict(values)
        # Environment variables make a service wrapper or a test harness simpler.
        for key in known:
            env = os.getenv("DHBRIDGE_" + key.upper())
            if env is not None:
                default = next(f.default for f in fields(cls) if f.name == key)
                if isinstance(default, bool):
                    lowered = env.strip().lower()
                    if lowered not in ("1", "0", "true", "false", "yes", "no"):
                        raise ConfigError(f"DHBRIDGE_{key.upper()} must be a boolean")
                    values[key] = lowered in ("1", "true", "yes")
                elif isinstance(default, (int, float)):
                    try:
                        values[key] = type(default)(env)
                    except ValueError as exc:
                        raise ConfigError(f"DHBRIDGE_{key.upper()} must be numeric") from exc
                else:
                    values[key] = env
        if "state_db" in values and not Path(values["state_db"]).is_absolute():
            # A relative path in a config file is relative to that file, not to
            # whichever directory happens to launch the command.
            values["state_db"] = str((base / values["state_db"]).resolve())
        cfg = cls(**values)
        return cfg

    def public_dict(self) -> dict:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        # Kept for symmetry with future settings. Never add credentials here.
        return data
