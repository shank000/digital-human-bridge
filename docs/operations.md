# 运行与排障

## 命令

| 命令 | 用途 | 是否改变身体 |
|---|---|---|
| `dhbridge doctor` | 检查大脑状态端点、身体 MCP、Body API 版本与 Play 状态 | 否 |
| `dhbridge run` | 启动实时桥接循环 | 是，随后续大脑动作 |
| `dhbridge stop` | 调 `/api/stop`，并直接发身体停止命令 | 是 |
| `dhbridge mappings [--json]` | 输出当前 emotion/gesture/gaze 映射与不支持项 | 否 |
| `dhbridge demo [--quiet --json]` | 离线 MCP + SimBody 演示，不需要 UE/Key | 仅模拟器 |

Windows 下 `.venv\Scripts\dhbridge.exe` 与 `python -m dhbridge` 等价。

Windows 快捷脚本：`demo.bat` 创建虚拟环境并运行离线演示；`start_bridge.bat` 创建环境、复制示例配置（若不存在）、执行 `doctor` 后启动；`stop_bridge.bat` 发送人工中断。脚本优先使用 `py -3`，找不到时回退到 `python`。

`doctor` 还会读取已有的 `state_db`（若存在），打印回执总数、done/failed/interrupted/claimed 与未确认 ACK 数，不出声、不消费事件、不写入动作。
运行库中的 `BridgeRuntime.status()` 返回 `body_ready`、`body_version`、当前 in-flight 动作、活动语音、任务数、SQLite counts、未 ACK 数、最近 10 条回执，以及 `body_mcp_session_recoveries`；都是无台词/无凭据的诊断字段。

## 配置

- 默认 `Config()` 指向 `brain_url=http://127.0.0.1:8765`、`body_url=http://127.0.0.1:8000/mcp`，DB 为相对当前目录的 `var/bridge.sqlite3`。
- 若当前目录存在 `dhbridge.toml` 且没传 `--config`，`run/doctor/stop` 会读取它。显式传入的 `--config path.toml` 优先。配置文件里的相对 `state_db` 相对配置文件所在目录解析。
- 也可以使用环境变量覆盖任意字段：`DHBRIDGE_BODY_URL`、`DHBRIDGE_VOICE_ENABLED=false`、`DHBRIDGE_POLL_INTERVAL_SECONDS=0.08` 等。布尔/数值会被校验；未知字段在 TOML 中直接报错，避免拼写错误悄悄生效。
- 配置里不放密钥。大脑/百炼的凭据仍由大脑自己的设置管理。

常见调参：

- `speech_chunk_seconds`：0.1–1.0；MCP 请求过大的话降到 0.2；不要在这个范围外。
- `gesture_timeout_seconds` / `speech_timeout_seconds` / `move_timeout_seconds`：真实 UE 在窗口失焦时可能降低帧率；若机器很慢要让事件等待大于实际。超时会把动作停止并回 failed。
- `gaze_mode`：默认 `ignore`；只有确认身体舞台与大脑房间原点/朝向一致、并接受整身转向时，才设为 `face_target`。
- `voice_id`：默认空＝让大脑按自身配置选默认音色；也可固定 `stella`/`tide`/`lingxin`。固定未配置的音色会让 TTS 报错并在回执里显示。
- `log_level`：`INFO` 默认，`DEBUG` 排查时可临时用。日志不应包含台词原文。

## 日志示例与含义

```text
ack #21 done expression:欣喜->happy
ack #22 done gesture:wave->wave
speech #23 synthesised 1.84s PCM
ack #23 done audio-ended
ack #24 done stop stopped
```

- `ack #N done`：身体真实完成（或显式 no-op），且大脑接受了回执。
- `brain did not need receipt #N again`：大脑已经自己把该动作标为 interrupted/expired；桥接落账为 handled，不会重试。
- `receipt for action #N not delivered yet (...); brain replay will retry`：ACK 网络错误；回执已持久化，等大脑重发同一待执行项时只重发回执，不再执行身体效果。
- `waiting for UE editor Play or Simulate`：MCP 可达但未运行，桥接不会消费动作。
- `refused malformed brain motion frame`：脑端协议不符，当前帧整批拒绝；检查大脑版本。
- `body_gesture_timeout` / `speech_timeout`：等完成事件超时，已尝试 stop 身体并回 failed。

## 回执数据库

位置由 `state_db` 指定，默认 `var/bridge.sqlite3`。SQLite WAL 可能同时有 `-wal`、`-shm` 文件。查看：

```powershell
.\.venv\Scripts\python.exe -c "from dhbridge.journal import Journal; from dhbridge.config import Config; j=Journal(Config.from_toml('dhbridge.toml').db_path); print(j.counts()); print(j.pending_ack()); j.close()"
```

不要手工改 receipt 来让一个失败的动作重跑；如果需要重新尝试，用大脑自己的正常交互重新发起，这样会产生新的 action id。

## 常见故障

| 现象 | 原因/处理 |
|---|---|
| 启动就退出 `不需要 UE` | `doctor` 确认 body MCP 可连接；`run` 会先等 Play/Simulate，如果编辑器没开不会打印“已连接” |
| 日志 `brain motion stream unavailable (ConnectionClosed)` | 大脑没启动/重启/端口错；桥接会自动退避重连。确认 `brain_url` 的 `/api/state` 可用 |
| 桥接能连但对话不动 | 检查大脑动作日志：是否有 pending `gesture/expression/speak`，是否在 `brain` 里模型未配置导致没有动作；桥接只响应大脑输出 |
| `failed/unsupported_sing...` | 该轮大脑选了清唱；v1 不支持，不会朗读歌词假装唱了 |
| 字符乱码/控制台编码 | Windows 下使用 `-X utf8` 或 `$env:PYTHONUTF8=1`；日志与文件均为 UTF-8 |
| 重启 UE 的 Play 会话后 | 桥接器检测 MCP 会话被拒（HTTP 400/404）后会自动 `initialize` 并重试一次；运行中可用 `runtime.status()["body_mcp_session_recoveries"]` 核对恢复次数。真实插件的会话失效状态码仍需在 UE 机验收；如插件不按该方式拒绝，重启桥接器即可 |
| 崩溃后同一动作显示 failed | 可能身体已经做完但桥接没来得及记录；这是防重复策略。人工确认后再发起新动作 |
| 两个客户端/工具抢动作事件 | 不要与上游 `brain_client_stage1.py` 同时运行；它也会清空 `poll_events` |

## 升级核对

升级任一边前先看它有没有改：

- 大脑 `/ws/motion` 字段、`action.kind`/args（尤其 `expression.name`、`speak.delivery`）、`/api/voice/stream` NDJSON 与 `Speech` 字段、`/api/ack` 回执约束、stop 编号顺序；
- 身体 MCP 工具名（`execute_python`/参数 `python`）、`DH_API` 行、Body API 版本与 `get_state/poll_events` 事件字段；
- 身体的 `set_emotion` 是否新增强度/混合、`speak_*` 是否改流式/口型、`play_action` 名称/时长/并发是否变化。

升级后先跑：

1. `python -m pytest`
2. `python -m dhbridge demo`
3. `python -m dhbridge doctor`（如安装了上游依赖）
4. `python scripts/upstream_contract_check.py --brain-src ...`
5. UE 人工验收清单（docs/ue-setup.md）

版本不满足时 `McpBodyClient.check_compatibility` 会拒绝启动。不要通过删除检查来“先跑起来”：例如旧身体没有 `face_target/stop_move` 或语音命令，会破坏回执/中断保证。

## 发布检查

仓库上传 GitHub 前应确认：

- 没有 `var/`、`.venv/`、`__pycache__/`、个人对话/音频/凭据；
- 没有复制身体仓库的 MetaHuman 资产或大脑仓库的源码/权重；
- 当前 `README`、版本号、测试数和提交哈希与快照一致；
- 上游仓库的新提交是否改变上述契约（本次仅按所列 commit 验证）。
