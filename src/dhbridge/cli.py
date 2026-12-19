"""Command line entry points for DigitalHuman Body Bridge."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

from . import __version__
from .brain import BrainClient, BrainHTTPError, BrainUnavailable
from .config import Config, ConfigError
from .demo import run_demo
from .emotion import BY_EXPRESSION, BY_NAME
from .gestures import DIRECT, NOOP, UNSUPPORTED
from .journal import Journal
from .mcp import BodyProtocolError, BodyUnavailable, McpBodyClient
from .runtime import BridgeRuntime, BridgeStartError


def _config(args: argparse.Namespace) -> Config:
    return Config.from_toml(getattr(args, "config", None))


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


async def _run(cfg: Config) -> None:
    journal = Journal(cfg.db_path)
    body = McpBodyClient(cfg.body_url, timeout=cfg.body_timeout_seconds)
    brain = BrainClient(cfg)
    runtime = BridgeRuntime(cfg, body, brain, journal)
    try:
        await runtime.run_forever()
    finally:
        journal.close()


def cmd_run(args: argparse.Namespace) -> int:
    try:
        cfg = _config(args)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    _configure_logging(cfg.log_level)
    print("DigitalHuman Body Bridge")
    print(f"  brain : {cfg.brain_url}  ({cfg.motion_ws_url})")
    print(f"  body  : {cfg.body_url}")
    print(f"  state : {cfg.db_path}")
    print("等待大脑动作；Ctrl+C 退出（Ctrl+C 本身不会替大脑调用 /api/stop）。")
    try:
        asyncio.run(_run(cfg))
    except BridgeStartError as exc:
        print(f"身体接口不兼容或不可用：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已停止桥接。")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    try:
        cfg = _config(args)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    report: dict[str, Any] = {"bridge_version": __version__, "config": cfg.public_dict()}
    good = True
    print("DigitalHuman Body Bridge 医生")
    print(f"  bridge={__version__}  state_db={cfg.db_path}")
    print(f"  brain={cfg.brain_url}  body={cfg.body_url}")
    brain = BrainClient(cfg)
    okay, detail = brain.check()
    good &= okay
    report["brain"] = {"ok": okay, "detail": detail}
    print(f"[{'OK' if okay else 'FAIL'}] brain: {detail}")

    body = McpBodyClient(cfg.body_url, timeout=cfg.body_timeout_seconds)
    body_report: dict[str, Any] = {}
    try:
        info = body.initialize()
        compatible, message, version = body.check_compatibility()
        state = body.call("get_state")
        running = bool(state.ok and state.data.get("running"))
        good &= compatible and running
        body_report = {
            "ok": compatible and running, "server": info, "compatibility": message,
            "running": running, "state_ok": state.ok,
            "error": state.error_message if not state.ok else "",
        }
        print(f"[{'OK' if compatible else 'FAIL'}] body MCP: {message}")
        if not compatible:
            print(f"       必选命令或版本不满足：{message}")
        print(f"[{'OK' if running else 'FAIL'}] body Play/Simulate: {'running' if running else 'not running'}")
        if not running:
            print("       在 UE 编辑器打开 DigitalHuman.uproject，点“模拟/播放”后再试。")
        print(f"       MCP server={info.get('name', '?')} {info.get('version', '')}")
    except (BodyUnavailable, BodyProtocolError) as exc:
        good = False
        body_report = {"ok": False, "error": str(exc)}
        print(f"[FAIL] body MCP: {exc}")
        print("       确认 UE 工程正在运行、UnrealMCPToolkit 已加载，地址是 http://127.0.0.1:8000/mcp。")
    report["body"] = body_report
    journal_report: dict[str, Any]
    if cfg.db_path.is_file():
        try:
            journal = Journal(cfg.db_path)
            counts = journal.counts()
            unacked = len(journal.pending_ack())
            journal.close()
            journal_report = {"exists": True, "counts": counts, "unacked_receipts": unacked}
            print(
                f"[INFO] 桥接回执库: total={counts['total']} acked={counts['acked']} "
                f"done={counts['done']} failed={counts['failed']} "
                f"interrupted={counts['interrupted']} claimed={counts['claimed']} "
                f"unacked={unacked}"
            )
        except Exception as exc:
            journal_report = {"exists": True, "error": type(exc).__name__}
            print(f"[WARN] 桥接回执库无法读取: {type(exc).__name__}")
    else:
        journal_report = {"exists": False}
        print("[INFO] 桥接回执库尚未创建（首次 run 时创建）")
    report["journal"] = journal_report
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    print("结论：" + ("桥接前置条件满足。" if good else "仍有前置条件未满足。"))
    return 0 if good else 1


def cmd_mappings(args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps({
            "brain_emotion_to_body": BY_NAME,
            "brain_expression_fallback_to_body": BY_EXPRESSION,
            "gesture_direct": DIRECT,
            "gesture_noop": sorted(NOOP),
            "gesture_unsupported": UNSUPPORTED,
            "gaze_default": "ignore",
            "gaze_optional": "face_target (turns whole body; opt-in only)",
            "sing": "unsupported in bridge v1",
        }, ensure_ascii=False, indent=2))
        return 0
    print("大脑情绪/表达 → UE 身体六种表情（有损投影，强度由淡入时长近似）")
    for name, body in BY_NAME.items():
        print(f"  {name:<4} -> {body}")
    print("  fallback expression: " + ", ".join(f"{key}->{value}" for key, value in BY_EXPRESSION.items()))
    print("\n大脑手势 → body play_action")
    for name, body in DIRECT.items():
        print(f"  {name:<10} -> {body}")
    print("  有意的无动作：" + ", ".join(sorted(NOOP)))
    print("  暂不支持：" + ", ".join(sorted(UNSUPPORTED)))
    print("\n语音：speak -> brain /api/voice/stream -> PCM -> speak_start/audio/end")
    print("停止：stop -> stop_speech + stop_action + stop_move；sing/murmur/breath/lamp 暂不支持")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    try:
        cfg = _config(args)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    brain = BrainClient(cfg)
    interrupted = False
    try:
        interrupted = brain.stop()
        print(f"brain /api/stop: interrupted={interrupted}")
    except (BrainUnavailable, BrainHTTPError) as exc:
        print(f"brain /api/stop 失败：{exc}", file=sys.stderr)
    body = McpBodyClient(cfg.body_url, timeout=cfg.body_timeout_seconds)
    try:
        body.initialize()
        for command in ("stop_speech", "stop_action", "stop_move"):
            result = body.call(command)
            print(f"body {command}: ok={result.ok} code={result.error_code or '-'}")
    except (BodyUnavailable, BodyProtocolError) as exc:
        print(f"body stop 失败：{exc}", file=sys.stderr)
    return 0 if interrupted else 1


def cmd_demo(args: argparse.Namespace) -> int:
    result = asyncio.run(run_demo(quiet=args.quiet))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dhbridge",
        description="数字人大脑 ↔ Unreal 身体：可验证的情绪、表情、动作与语音桥接器",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="运行实时桥接器")
    run.add_argument("--config", default=None, help="TOML 配置；默认读取 dhbridge.toml 若存在")
    run.set_defaults(func=cmd_run)
    doctor = sub.add_parser("doctor", help="只读检查两个上游是否具备接入条件")
    doctor.add_argument("--config", default=None)
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)
    mapping = sub.add_parser("mappings", help="打印大脑到身体的映射和降级规则")
    mapping.add_argument("--json", action="store_true")
    mapping.set_defaults(func=cmd_mappings)
    stop = sub.add_parser("stop", help="人工打断：通知大脑并立即停止身体")
    stop.add_argument("--config", default=None)
    stop.set_defaults(func=cmd_stop)
    demo = sub.add_parser("demo", help="无需 UE / API key 的离线端到端演示")
    demo.add_argument("--quiet", action="store_true")
    demo.add_argument("--json", action="store_true")
    demo.set_defaults(func=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "config", None) is None and args.command in ("run", "doctor", "stop"):
        # Convenient project convention: an explicit --config wins; otherwise
        # use ./dhbridge.toml when present, else dataclass defaults.
        from pathlib import Path
        candidate = Path.cwd() / "dhbridge.toml"
        if candidate.is_file():
            args.config = str(candidate)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
