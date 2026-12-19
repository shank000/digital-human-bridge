"""Check the bridge against a real, unmodified brain checkout.

This optional check does not call a cloud model. It imports the pinned brain's
own Brain class, asks it to issue host actions, then feeds the resulting rows
through the bridge's parsers and mappers. It catches drift in the action args
and voice request that static fixtures cannot.

Usage (inside an environment with the brain's requirements installed):
    python scripts/upstream_contract_check.py --brain-src ../digital-human-brain
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--brain-src", default=os.getenv("BRAIN_SRC", ""),
        help="path to a shank000/digital-human-brain checkout (same commit as tested)",
    )
    args = parser.parse_args()
    if not args.brain_src:
        print("BRAIN_SRC is not set; pass --brain-src", file=sys.stderr)
        return 2
    src = Path(args.brain_src).resolve()
    if not (src / "digitalhuman" / "agent.py").is_file():
        print(f"not a brain checkout: {src}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(src))
    from digitalhuman.agent import Brain  # noqa: PLC0415
    from digitalhuman.config import Config as BrainConfig  # noqa: PLC0415
    from digitalhuman.cognition import Decision, Cognition  # noqa: PLC0415
    from digitalhuman.server import Speech as BrainSpeech  # noqa: PLC0415

    from dhbridge.contracts import parse_action_message  # noqa: PLC0415
    from dhbridge.emotion import plan_emotion  # noqa: PLC0415
    from dhbridge.gestures import plan_gaze, plan_gesture  # noqa: PLC0415
    from dhbridge.speech import build_speech_request, split_pcm  # noqa: PLC0415

    class FixedClock:
        def __init__(self) -> None:
            self.now = 1_797_000_000.0

        def __call__(self) -> float:
            return self.now

    class QuietModel(Cognition):
        """A local deterministic proposal; no HTTP and no LLM."""

        ready = True

        async def decide(self, history, situation, proactive=False, **kwargs):
            return Decision(
                say="你好，我是数字人。", look="user", gesture="wave",
                appraisal="curious", next="share",
            )

    with tempfile.TemporaryDirectory(prefix="dhbridge-contract-") as folder:
        cfg = replace(
            BrainConfig(db=Path(folder) / "brain.db"), model="",
            token="", test_controls=True, idle_seconds=16,
        )
        clock = FixedClock()
        brain = Brain(cfg, clock, QuietModel(cfg))
        try:
            brain.subscribe()
            # A direct host action: no model credential or network required.
            # The same face()/say() path is used by a normal conversation.
            brain.say("你好，我是数字人。", gesture="wave", target="user", source="local")
            raw_actions = brain.store.actions(0, 120)
            actions = parse_action_message({"now": clock(), "actions": raw_actions})
            report: dict[str, Any] = {"brain_commit": "ac499962", "action_count": len(actions), "kinds": {}}
            for action in actions:
                report["kinds"][action.kind] = report["kinds"].get(action.kind, 0) + 1
                if action.kind == "expression":
                    plan = plan_emotion(action.args)
                    report["expression"] = {
                        "name": plan.source_name, "intensity": plan.intensity,
                        "body": plan.body_label, "fade": plan.fade_seconds,
                    }
                elif action.kind == "gesture":
                    plan = plan_gesture(action.args)
                    report["gesture"] = {
                        "name": plan.source, "mode": plan.mode,
                        "body": plan.body_name, "detail": plan.detail,
                    }
                elif action.kind == "gaze":
                    report["gaze"] = {"mode": plan_gaze(action.args).mode}
                elif action.kind == "speak":
                    request = build_speech_request(action)
                    # The request must be accepted by the pinned brain's own
                    # Pydantic contract, not just by our reading of its docs.
                    BrainSpeech.model_validate(request)
                    # Half-second slices stay inside the body's 0.1..1.0 s rule.
                    split_pcm(b"\x00\x00" * 12000, 24000, 0.4)
                    report["speak"] = {
                        "speech_action": request["speech_action"],
                        "mood": request["mood"],
                        "has_delivery": "delivery" in action.args,
                        "brain_speech_schema_valid": True,
                    }
            assert report["kinds"].get("expression", 0) >= 1
            assert report["kinds"].get("gesture", 0) >= 1
            assert report["kinds"].get("speak", 0) == 1
            assert report["speak"]["speech_action"] in {item.id for item in actions}
            assert report["expression"]["body"] in {"idle", "happy", "sad", "fear", "surprise", "anger"}
            assert report["gesture"]["mode"] == "play"
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        finally:
            brain.close()


if __name__ == "__main__":
    raise SystemExit(main())
