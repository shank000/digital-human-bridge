# 本地验证记录（2026-12-18）

环境：Windows，独立的 Python 3.12 虚拟环境。没有安装 Unreal Engine，没有 DeepSeek/百炼 API Key，没有调用真实大模型或云 TTS。

## 1. 桥接器自动测试

```powershell
.\.venv\Scripts\python.exe -m pytest --disable-warnings
```

结果：**72 passed**。覆盖：

- 14 种大脑情绪→6 种身体标签、强度→淡入时长、未知标签兜底与混合元数据；
- 4 种直接手势、4 种显式 no-op、6 种明确 unsupported、可选 gaze 坐标换算；
- 严格动作帧/回执 schema、非法/非 pending/重复 id/超长 detail；
- TTS 请求构造与 NDJSON 解码（24 kHz PCM、截断/缺失 done/错误/超限/坏 base64）；
- `McpBodyClient` 与真实 loopback HTTP MCP stub 的 initialize/session/tools-call 往返、SSE/JSON 回复、命令白名单、过期会话自动重新握手且不重复执行；
- `BrainClient` 与 loopback HTTP stub 的 state/ack/stop/voice 请求，以及与 `websockets` 服务端的动作流；
- SQLite Journal 生命周期、ACK 重试、进程恢复、重置大脑库后的 `(id, at)` 防碰撞；
- `BridgeRuntime` 完整离线闭环、重复动作、重复情绪不重播、停止打断手势/语音、TTS 挂起期间停止、排队中的手势在锁内被 stop 抢占、voice 失败、不支持的动作、可选 face_target、真实 MCP 客户端经 HTTP 会话重启后的自动恢复、运行状态视图；
- CLI `mappings --json`、`demo --json`、错误配置、`run_demo()` 四场景端到端；
- `scripts/upstream_contract_check.py` 的静态期望与映射不变量由下面的人工契约校验复核。

`python -m compileall -q src tests scripts` 通过。

**发布归档干净环境复验**：把 `digital-human-bridge-v0.1.0.zip` 解压到全新目录，用全新的 Python 3.12 虚拟环境做非 editable 的 `pip install '.[dev]'`，再执行完整 pytest（69 passed）和 `python -m dhbridge demo --quiet --json`（exit 0，`ok=true`）。说明发布包不依赖本机源码目录、缓存或已装的桥接包。

**v0.2.0 归档复验**：重新打包后的 v0.2.0 源码 ZIP 再次解压到全新目录，用另一个全新的 Python 3.12 虚拟环境做非 editable 安装；`python -m dhbridge --version` 输出 `dhbridge 0.2.0`，完整 pytest 退出码 0（72 项全部通过），离线 demo 退出码 0（`ok=true`，12/12 acked）。

**v0.2.1 归档复验**：把 `digital-human-bridge-v0.2.1.zip` 解压到全新目录，用全新的 Python 3.12 虚拟环境做非 editable 安装；`python -m dhbridge --version` 输出 `dhbridge 0.2.1`，完整 pytest 退出码 0（72 项全部通过），离线 demo 退出码 0（`ok=true`，12/12 acked）。新增的仅是可选的 `--live-deepseek` 验证入口、文档与版本号，包内离线测试行为不变。

## 2. 离线端到端演示

```powershell
.\.venv\Scripts\python.exe -m dhbridge demo
```

最后输出：

```text
离线演示通过：12/12 个动作完成并回执，身体 API 0.3.0（模拟器）
```

四轮共 12 个动作（每轮 expression + gesture + speak）全部经过真实 loopback HTTP MCP 客户端/服务端，并得到 `done` 回执：

| 场景 | 大脑表达 | 实际发送到模拟身体 |
|---|---|---|
| 开心 | `欣喜 .86` / `wave` / 欣喜说话 | `happy`、`wave`、speech_start→audio→end→speech_finished |
| 难过 | `难过 .78` / `nod` / pace .94 | `sad`、`nod`、合成 PCM 并等播完 |
| 生气 | `生气 .88` / `shake` | `anger`、`shake_head`、语音 |
| 惊讶/惊喜 | `惊讶 .92` / `offer` / 语音 delivery 欣喜 | `surprise`、`offer_hand`、语音 |

这是模拟器的记录，**不是 MetaHuman 渲染验收**。

## 3. 真实大脑源码契约检查

使用未修改的 `shank000/digital-human-brain` @ `ac499962` 源码，不调用云端：

```powershell
.\.venv\Scripts\python.exe scripts\upstream_contract_check.py --brain-src <brain checkout>
```

桥接器导入真实 `digitalhuman.agent.Brain`，用本地确定性的 `QuietModel` 调用它自己的 `say()`，再解析它真实写入 SQLite 的 4 个 pending 动作：

```json
{
  "action_count": 4,
  "kinds": {"gaze": 1, "gesture": 1, "expression": 1, "speak": 1},
  "gaze": {"mode": "ignore"},
  "gesture": {"name": "wave", "mode": "play", "body": "wave"},
  "expression": {"name": "疲倦", "intensity": 0.54, "body": "sad", "fade": 0.411},
  "speak": {"speech_action": 4, "mood": "疲倦", "has_delivery": true, "brain_speech_schema_valid": true}
}
```

其中 `brain_speech_schema_valid` 是把 `build_speech_request()` 的 payload 交给大脑自己的 Pydantic `Speech` 模型验证通过，防止只按文档猜字段。

## 4. 真实大脑服务器联调：无 TTS 凭据的失败路径

用真实未修改的 `Brain`、`create_app()`、FastAPI/Uvicorn、`/api/say`、`/ws/motion`、`/api/ack`、`/api/voice/stream` 与桥接器、模拟 MCP body 跑一轮用户输入。为了不调用云模型，用本地 `FakeModel` 子类覆盖 `Cognition.decide`，并且没有 TTS 凭据（因此唯一预期的失败是语音合成）。

结果：

```text
HTTP /api/say accepted=true
桥接回执 total=7 acked=7 done=6 failed=1
body_emotion=happy
set_emotion 调用次数=1     ← 真实大脑一轮中的重复 expression 被串行查重，没有重播表情
play_action 调用次数=1
最终大脑 phase=idle
```

7 个动作：`gaze` 两个（ignore no-op）、`gesture` 两个（`listen` noop、`nod→nod` 完成）、`expression` 两个（「亲近→happy」一次生效，一次 `already_active`）、`speak` 一个（没有凭据，`failed/voice_unavailable:SpeechDecodeError`，没有假装播完）。

这次 HTTP/WS 实测确认了：大脑 WebSocket 的 Origin/Host 与路径能接受桥接器，动作字段/编号/时间戳匹配，ACK 被实际服务器接收，语音失败没有被伪报成播放完成，状态机最终回到 `idle`。

## 5. 真实大脑服务器联调：成功语音链路（v0.2）

```powershell
.\.venv\Scripts\python.exe scripts\real_brain_e2e_check.py --brain-src <brain checkout>
```

脚本启动真实未修改的大脑 FastAPI 服务（`/api/say`、`/ws/motion`、`/api/ack`、`/api/voice/stream`）。为保持完全离线：

- 模型部分用 `Cognition.decide` 的本地确定性替身，不调用 DeepSeek；
- 通过 `httpx.MockTransport` 给大脑的 `DeepSeek` 客户端提供 `/models` 与 `/v1/tools/tts` 响应，TTS 是 0.32 秒 24 kHz 合成 PCM；
- 语音请求仍然经过**真实大脑的 `render_voice` / `voice.express` / `/api/voice/stream` NDJSON 输出**，由桥接器的 `BrainClient.fetch_voice` 解码；
- 身体仍是 `SimBody`，但走真实 loopback HTTP MCP 客户端/模拟服务器。

实测结果（`ok=true`）：

```text
tts_requests=1, voice_id=stella
journal: total=7 acked=7 done=7 failed=0 interrupted=0 claimed=0
speech_action_id=7
bridge receipt: status=done detail=audio-ended accepted=true
brain recorded action #7: status=done detail=audio-ended
body history: speak_start → speak_audio → speak_end → speech_finished
body_speech_duration=0.326s, body_emotion=happy, brain phase=idle
```

完整动作序列为：`gaze` no-op、`gesture` listen no-op、`expression` 亲近→happy、`gaze` no-op、`gesture` nod→nod、`expression` 亲近→happy `already_active`、`speak` audio-ended。成功语音链路闭合，说明 `/api/voice/stream` 的请求、NDJSON 解码、身体分块、完成事件和 ACK 在真实大脑服务端上工作。它仍使用本地假 TTS 与模拟身体，不等于云 TTS 音质或 UE 真机播放验收。

## 6. 真实 DeepSeek 推理 + 本地假 TTS（v0.2.1）

拿到测试凭据后，用新加的 `--live-deepseek` 模式实际调用了一次 DeepSeek API。运行方式仍是 `scripts/real_brain_e2e_check.py --brain-src <checkout> --live-deepseek`；密钥只从进程环境变量 `DEEPSEEK_API_KEY` 读取，不进入脚本、数据库、输出 JSON 或仓库。

- **真实部分**：真实 DeepSeek HTTPS `/models` 与 `/chat/completions` 请求（`deepseek-flash`、思考与 `reasoning_effort=max` 由原大脑代码发出）、真实未修改的 FastAPI 大脑服务、真实 `/ws/motion` 与 `/api/ack`、真实 `/api/voice/stream`。
- **本地替代部分**：只覆盖了大脑 `DeepSeek` 客户端的 `speech()` 输出为 0.32 秒 24 kHz 合成 PCM；`streaming_voice` 与 `harness_enabled` 在此次验证中关闭，因此不会连接 Qwen 实时通道，也不会触发官方 DSH 工具调用。

实测输入：`你好，数字人！今天第一次见面，请用一两句自然的话跟我打个招呼。`

```text
model_mode = live DeepSeek API
tts_mode = synthetic local PCM
model = deepseek-flash, status=在线, error 为空
真实回复 = “你好，我是数字人。第一次见面，今天过得怎么样？”
journal: total=8 acked=8 done=7 failed=1 interrupted=0 claimed=0
speech #8: 桥接 done/audio-ended；brain recorded action done/audio-ended
body 收到 speak_start → speak_audio → speak_end → speech_finished
body_speech_duration=0.320s, brain phase=idle
```

真实模型这一轮选择的表情/手势序列：

```text
#1 gaze noop:gaze:user
#2 gesture noop:listen
#3 expression 亲近→happy
#4 expression 亲近→happy | already_active
#5 gaze noop:gaze:user
#6 gesture failed unsupported_gesture:smile ...
#7 expression 平静→idle
#8 speak done audio-ended
```

这里唯一的 `failed` 是预期且有价值的：真实模型选择了大脑手势词表中的 `smile`，而身体 0.3.0 没有独立微笑手势；桥接器按设计明确回失败，不伪造身体完成，同时语音链路正常闭合。脚本的 `ok` 判据不把这种已声明的能力差距当成协议失败；离线固定场景仍要求 7/7 全部 done。

## 7. 没有验证的部分

- **未安装/运行 Unreal Engine 5.8.4**：没有真实 MetaHuman 表情/挥手/声音渲染，没有真实 MCP `execute_python` 插件的端到端，也没有 8000 端口真机连接；
- **未调用真实百炼 / 云 TTS**：真实 TTS 音色、网络延迟与成功响应没有在本机验证；已用真实大脑 TTS 渲染路径加本地 PCM 替身走通，已验证合成失败会被诚实回执。真实 DeepSeek 只做了一轮固定输入验证（见 §6），不代表全面对话质量评估；
- 未有真实麦克风、扬声器、浏览器画室或 VR 设备参与；
- **未在真实 UnrealMCPToolkit 上验证会话过期返回码**：自动重新握手通过模拟 MCP 的 400/404 行为测得，现场需按 [`ue-setup.md`](ue-setup.md) 确认；
- 因此不能把本文称为真实数字人整机验收。请按 [`ue-setup.md`](ue-setup.md) 在 UE 电脑上完成剩余人工验收。
