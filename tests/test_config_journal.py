from pathlib import Path

import pytest

from dhbridge.config import Config, ConfigError
from dhbridge.contracts import BrainAction
from dhbridge.journal import Journal


def test_config_defaults_live_on_loopback():
    cfg = Config()
    assert cfg.brain_url.startswith("http://127.0.0.1")
    assert cfg.body_url.startswith("http://127.0.0.1")
    assert cfg.motion_ws_url == "ws://127.0.0.1:8765/ws/motion"
    assert cfg.gaze_mode == "ignore" and cfg.voice_enabled


def test_toml_path_is_relative_to_file_and_unknown_keys_are_refused(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    file = tmp_path / "sub" / "bridge.toml"
    file.write_text(
        '[bridge]\nstate_db="var/state.sqlite3"\nvoice_enabled=true\n'
        'poll_interval_seconds=0.05\ngesture_speed=0.8\n', "utf-8",
    )
    cfg = Config.from_toml(file)
    assert cfg.db_path == (tmp_path / "sub" / "var" / "state.sqlite3").resolve()
    assert cfg.poll_interval_seconds == 0.05 and cfg.gesture_speed == 0.8
    assert cfg.brain_url == Config().brain_url
    file.write_text("[bridge]\nunknown_thing=1\n", "utf-8")
    with pytest.raises(ConfigError, match="unknown"):
        Config.from_toml(file)


def test_environment_overrides_have_types(monkeypatch):
    monkeypatch.setenv("DHBRIDGE_VOICE_ENABLED", "false")
    monkeypatch.setenv("DHBRIDGE_SPEECH_CHUNK_SECONDS", "0.3")
    monkeypatch.setenv("DHBRIDGE_BRAIN_URL", "http://127.0.0.1:9000")
    cfg = Config.from_toml(None)
    assert cfg.voice_enabled is False
    assert cfg.speech_chunk_seconds == 0.3
    assert cfg.brain_url == "http://127.0.0.1:9000"
    monkeypatch.setenv("DHBRIDGE_VOICE_ENABLED", "sometimes")
    with pytest.raises(ConfigError, match="boolean"):
        Config.from_toml(None)


@pytest.mark.parametrize("kwargs", [
    {"brain_url": "ws://localhost:8765"}, {"body_url": "ftp://x"},
    {"voice_id": "evil"}, {"gaze_mode": "eyes"},
    {"emotion_fade_min": 0.8, "emotion_fade_max": 0.3},
    {"speech_chunk_seconds": 0}, {"gesture_speed": 0},
    {"reconnect_min_seconds": 5, "reconnect_max_seconds": 2},
])
def test_invalid_config_is_rejected(kwargs):
    with pytest.raises(ConfigError):
        Config(**kwargs)


def test_journal_claim_finish_ack_lifecycle(tmp_path):
    journal = Journal(tmp_path / "state.db")
    action = BrainAction(4, "expression", {"name": "欣喜"})
    first = journal.claim(action)
    assert first.fresh and first.receipt is None and not first.acked
    # A replay while the same process is still alive is filtered by runtime's
    # inflight set, not by claim(). A later claim means the old owner vanished.
    recovered = journal.claim(action)
    assert not recovered.fresh and recovered.receipt.status == "failed"
    assert recovered.receipt.detail == "bridge_restarted_before_completion"
    assert journal.finish(action, "done", "should-not-replace").status == "failed"
    assert journal.pending_ack() == [(action.at, recovered.receipt)]
    journal.mark_acked(4, action.at)
    assert journal.pending_ack() == []
    assert journal.claim(action).acked
    assert journal.counts() == {"total": 1, "acked": 1, "done": 0, "failed": 1, "interrupted": 0, "claimed": 0}
    journal.close()
    # Durable across reopen.
    reopened = Journal(tmp_path / "state.db")
    assert reopened.claim(action).acked
    reopened.close()


def test_journal_finish_is_idempotent_and_ack_survives_reopen(tmp_path):
    journal = Journal(tmp_path / "state.db")
    action = BrainAction(7, "gesture", {"name": "wave"})
    journal.claim(action)
    receipt = journal.finish(action, "done", "gesture:wave->wave")
    assert receipt.status == "done" and receipt.detail == "gesture:wave->wave"
    assert journal.finish(action, "failed", "late").status == "done"
    journal.close()
    reopened = Journal(tmp_path / "state.db")
    second = reopened.claim(action)
    assert not second.fresh and second.receipt == receipt
    assert reopened.pending_ack() == [(action.at, receipt)]
    reopened.close()


def test_same_action_id_from_a_fresh_brain_database_is_not_considered_acked(tmp_path):
    journal = Journal(tmp_path / "state.db")
    old = BrainAction(1, "expression", {"name": "欣喜"}, at=100.0)
    journal.claim(old)
    journal.finish(old, "done", "old")
    journal.mark_acked(1, old.at)
    assert journal.claim(old).acked
    # Resetting the brain's SQLite makes AUTOINCREMENT restart at 1. Its `at`
    # is new, so the bridge must execute the new action rather than answering
    # it with the old database's receipt.
    new = BrainAction(1, "expression", {"name": "难过"}, at=200.0)
    fresh = journal.claim(new)
    assert fresh.fresh and not fresh.acked and fresh.receipt is None
    assert journal.claim(old).acked
    assert journal.get(1, old.at)["acked"] == 1
    assert journal.get(1, new.at)["acked"] == 0
    journal.close()
