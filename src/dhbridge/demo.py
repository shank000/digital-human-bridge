"""Offline end-to-end demo: real MCP wire path, simulated body, scripted brain."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import math
from pathlib import Path
import struct
import tempfile
import time
from typing import Any

from .config import Config
from .contracts import BrainAction, Receipt
from .journal import Journal
from .mcp import McpBodyClient
from .runtime import BridgeRuntime
from .sim import FakeMcpBodyServer, SimBody
from .speech import VoiceAudio


SCENES = [
    {
        "title": "开心 · 挥手 · 出声",
        "expression": {"name": "欣喜", "expression": "joy", "intensity": 0.86},
        "gesture": {"name": "wave", "label": "挥手", "duration": 2.45},
        "text": "你好，我是数字人。今天见到你，我很开心。",
        "delivery": {"name": "欣喜", "expression": "joy", "intensity": 0.86},
    },
    {
        "title": "难过 · 点头 · 放慢声音",
        "expression": {"name": "难过", "expression": "sad", "intensity": 0.78},
        "gesture": {"name": "nod", "label": "点头", "duration": 0.8},
        "text": "我听见了。难过的时候不用急着说清楚，我先陪你坐一会儿。",
        "delivery": {"name": "难过", "expression": "sad", "intensity": 0.78, "pace": 0.94},
    },
    {
        "title": "生气 · 摇头 · 表明边界",
        "expression": {"name": "生气", "expression": "firm", "intensity": 0.88},
        "gesture": {"name": "shake", "label": "摇头", "duration": 1.3},
        "text": "这件事我不能答应。不是故意和你作对，是我真的不愿意。",
        "delivery": {"name": "生气", "expression": "firm", "intensity": 0.88},
    },
    {
        "title": "惊讶 · 伸手 · 惊喜回应",
        "expression": {"name": "惊讶", "expression": "surprise", "intensity": 0.92},
        "gesture": {"name": "offer", "label": "摊掌", "duration": 2.1},
        "text": "真的吗？那太好了，快让我听听后来发生了什么。",
        "delivery": {"name": "欣喜", "expression": "joy", "intensity": 0.9},
    },
]


class ScriptedBrain:
    """In-memory implementation of the three brain client calls used by the runtime."""

    def __init__(self, scenes: list[dict[str, Any]]):
        self.scenes = scenes
        self.actions: list[BrainAction] = []
        self.receipts: dict[int, Receipt] = {}
        self.acked: list[int] = []
        self.voice_calls: list[dict[str, Any]] = []
        next_id = 1
        for scene in scenes:
            expression = BrainAction(next_id, "expression", dict(scene["expression"]), at=time.time())
            next_id += 1
            gesture = BrainAction(next_id, "gesture", dict(scene["gesture"]), at=time.time())
            next_id += 1
            speak = BrainAction(next_id, "speak", {
                "message": next_id, "text": scene["text"],
                "delivery": dict(scene["delivery"]),
            }, at=time.time())
            next_id += 1
            scene["actions"] = [expression, gesture, speak]
            self.actions.extend(scene["actions"])

    def ack(self, receipts: list[Receipt]) -> list[int]:
        accepted: list[int] = []
        known = {action.id for action in self.actions}
        for receipt in receipts:
            if receipt.action_id in known and receipt.action_id not in self.acked:
                self.receipts[receipt.action_id] = receipt
                self.acked.append(receipt.action_id)
                accepted.append(receipt.action_id)
        return accepted

    def fetch_voice(self, action: BrainAction) -> VoiceAudio:
        text = action.args.get("text", "")
        delivery = action.args.get("delivery") or {}
        self.voice_calls.append({"id": action.id, "text_length": len(text), "mood": delivery.get("name")})
        rate = 24000
        seconds = min(0.75, max(0.28, 0.16 + 0.012 * len(text)))
        # A short, quiet two-note synthetic utterance: proves the PCM path
        # without calling or imitating any real voice service.
        mood = delivery.get("name", "")
        root = {
            "欣喜": 330.0, "难过": 196.0, "生气": 247.0, "惊讶": 392.0,
        }.get(mood, 262.0)
        samples = []
        for index in range(int(rate * seconds)):
            t = index / rate
            frequency = root if t < seconds / 2 else root * 1.25
            envelope = min(1.0, index / 240.0) * min(1.0, (int(rate * seconds) - index) / 480.0)
            samples.append(int(3500 * envelope * math.sin(2 * math.pi * frequency * t)))
        return VoiceAudio(rate, struct.pack("<%dh" % len(samples), *samples))


async def run_demo(*, quiet: bool = False) -> dict[str, Any]:
    """Run four emotional turns through a real loopback MCP client and SimBody."""
    with tempfile.TemporaryDirectory(prefix="dhbridge-demo-") as temp:
        sim = SimBody(duration_scale=0.035)
        body_server = FakeMcpBodyServer(sim).start()
        cfg = replace(
            Config(), state_db=str(Path(temp) / "bridge.sqlite3"),
            body_url=body_server.url, poll_interval_seconds=0.012,
            ready_poll_seconds=0.05, body_timeout_seconds=5.0,
        )
        journal = Journal(cfg.db_path)
        body = McpBodyClient(body_server.url, timeout=5.0)
        brain = ScriptedBrain([{**scene, "actions": [], "delivery": dict(scene["delivery"])} for scene in SCENES])
        runtime = BridgeRuntime(cfg, body, brain, journal)
        snapshots: list[dict[str, Any]] = []
        try:
            await runtime.initialize()
            await runtime.wait_body_running(timeout=5.0)
            for scene in brain.scenes:
                ids = [action.id for action in scene["actions"]]
                await runtime.dispatch(scene["actions"])
                await runtime.wait_idle(timeout=12.0)
                state = sim.get_state()
                snapshots.append({
                    "title": scene["title"],
                    "action_ids": ids,
                    "receipts": [
                        {"id": action.id, "status": brain.receipts[action.id].status,
                         "detail": brain.receipts[action.id].detail}
                        for action in scene["actions"]
                    ],
                    "emotion": state.get("emotion"),
                    "speaking": state.get("speaking"),
                })
                if not quiet:
                    print(f"\n场景 {len(snapshots)}：{scene['title']}")
                    for row in snapshots[-1]["receipts"]:
                        print(f"  #{row['id']} {row['status']:<11} {row['detail']}")
                    print(f"  身体当前表情：{snapshots[-1]['emotion']}")
            expected = {action.id for action in brain.actions}
            missing = sorted(expected - set(brain.acked))
            failed = sorted(
                action.id for action in brain.actions
                if brain.receipts.get(action.id) is None
                or brain.receipts[action.id].status != "done"
            )
            counts = journal.counts()
            ok = not missing and not failed and counts["done"] == len(expected) and counts["acked"] == len(expected)
            result = {
                "ok": ok, "scenes": snapshots,
                "actions": len(expected), "acked": len(brain.acked),
                "journal": counts, "body_history": [name for name, _ in sim.calls],
                "voice_calls": brain.voice_calls,
                "simulated": True,
            }
            if not quiet:
                version = await asyncio.to_thread(body.get_version)
                print(
                    f"\n离线演示{'通过' if ok else '未通过'}："
                    f"{len(brain.acked)}/{len(expected)} 个动作完成并回执，"
                    f"身体 API {version.data.get('api', '?')}（模拟器）"
                )
                print("注意：这是协议与状态机演示，表情由 SimBody 记录，不是 MetaHuman 渲染。")
            return result
        finally:
            await runtime.stop()
            journal.close()
            body_server.close()
