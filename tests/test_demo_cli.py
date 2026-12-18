import asyncio
import json

from dhbridge.cli import main
from dhbridge.contracts import Receipt
from dhbridge.demo import SCENES, ScriptedBrain, run_demo


def test_offline_demo_runs_all_scenes_through_mcp_and_receipts():
    result = asyncio.run(run_demo(quiet=True))
    assert result["ok"] is True and result["simulated"] is True
    assert result["actions"] == 12 and result["acked"] == 12
    assert result["journal"]["done"] == 12 and result["journal"]["acked"] == 12
    assert len(result["scenes"]) == 4
    assert [scene["emotion"] for scene in result["scenes"]] == ["happy", "sad", "anger", "surprise"]
    assert result["body_history"].count("set_emotion") == 4
    assert result["body_history"].count("play_action") == 4
    assert result["body_history"].count("speak_start") == 4
    assert result["voice_calls"] == [
        {"id": action_id, "text_length": len(scene["text"]), "mood": scene["delivery"]["name"]}
        for scene, action_id in zip(SCENES, (3, 6, 9, 12))
    ]


def test_scripted_brain_rejects_unknown_ids_and_duplicate_ack():
    brain = ScriptedBrain([{**dict(scene), "actions": [], "delivery": dict(scene["delivery"])} for scene in SCENES])
    actual = [action for scene in brain.scenes for action in scene["actions"]]
    assert [action.id for action in actual] == list(range(1, 13))
    # Three actions per turn: expression, gesture, speak; ids are globally monotonic.
    assert [action.kind for action in actual[:3]] == ["expression", "gesture", "speak"]
    assert brain.ack([Receipt(1, "done", "x")]) == [1]
    assert brain.ack([Receipt(1, "done", "x")]) == []
    assert brain.ack([Receipt(999, "done", "x")]) == []


def test_cli_mappings_and_demo_json(capsys):
    assert main(["mappings", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["brain_emotion_to_body"]["欣喜"] == "happy"
    assert output["gesture_direct"]["shake"] == "shake_head"
    assert "unsupported" in output["sing"]
    assert main(["demo", "--quiet", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is True and output["acked"] == 12


def test_cli_help_and_bad_config(tmp_path, capsys, monkeypatch):
    try:
        main(["--help"])
    except SystemExit as exc:
        assert exc.code == 0
    text = capsys.readouterr().out
    assert "doctor" in text and "demo" in text
    bad = tmp_path / "bad.toml"
    bad.write_text("[bridge]\nnot_a_key=1\n", "utf-8")
    assert main(["doctor", "--config", str(bad)]) == 2
    assert "unknown config keys" in capsys.readouterr().err
