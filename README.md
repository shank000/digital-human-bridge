# 数字人数字人 · Body Bridge

**把大脑的情绪、表情、肢体动作和语音，可靠地送到 Unreal Engine 的 MetaHuman 身体上。**

这是初代数字人系统的**独立集成仓库**：不修改、不复制两个上游仓库，通过它们公开的控制协议完成端到端接线。

| 部分 | 上游 | 本桥接器用到的能力 |
|---|---|---|
| 大脑 | [shank000/digital-human-brain](https://github.com/shank000/digital-human-brain) `ac499962` | `/ws/motion` 动作流、`/api/ack` 回执、`/api/voice/stream` 神经语音、`/api/stop` |
| 身体 | [zangyegui/digital-human](https://github.com/zangyegui/digital-human) `0dcd2ca8` | UE 5.8.4 工程、MetaHuman、`http://127.0.0.1:8000/mcp` → Body API 0.3.0 |
| 本仓库 | `digitalhuman-body-bridge 0.2.1` | 情绪/动作映射、语音 PCM 转发、回执状态机、去重、中断、MCP 会话自恢复、诊断、离线演示、真实 DeepSeek 验证入口 |

> 状态：**初代 v0.2.1，可离线完整验证协议与状态机，并已用真实 DeepSeek 推理 + 本地假 TTS 跑通服务端闭环；真实 UE 编辑器联调步骤已给出，但本仓库的自动化验证不包含真实 MetaHuman 渲染。**

## 它解决什么问题

两边原来的接口并不相同：

- 大脑输出的是**角色意图**：`expression(name=欣喜, intensity=.86)`、`gesture(wave)`、`speak(text, delivery)`，并等待动作编号的回执；
- 身体暴露的是**具象命令**：`set_emotion(label="happy")`、`play_action(name="wave")`、流式 PCM 的 `speak_start/speak_audio/speak_end`，完成后通过 `poll_events` 发事件。

桥接器负责把它们可靠地接起来：

```text
           ┌────────────── 大脑 DigitalHuman（本机 8765）──────────────┐
           │ 情绪状态 → gaze / gesture / expression / speak / stop │
           └───────────────┬──────────────────────▲──────────────┘
                           │ /ws/motion 待执行动作  │ /api/ack 真实回执
                           ▼                      │
             ┌──────────────────────────────────────────┐
             │        dhbridge · 单用户本机桥接器        │
             │ 契约解析 → 映射 → SQLite 去重日志 → 执行  │
             │ 语音：/api/voice/stream → PCM → 分块      │
             │ 事件轮询：poll_events → 完成/中断回执     │
             └───────────────┬──────────────────────┬───┘
                             │ /api/voice/stream     │ MCP execute_python
                             ▼                       ▼
                     大脑的云端语音服务      UE 编辑器 127.0.0.1:8000/mcp
                                               └─ Body API 0.3.0
                                                  MetaHuman 表情 / 手臂 / 下巴 / 声音
```

核心原则只有一句：**身体命令被接受 ≠ 动作已经完成。** 桥接器等到身体自己的 `action_finished / speech_finished / speech_stopped` 事件后，才向大脑回执；模型生成文字、请求合成、UE 收到命令、声音真正播完，是四个不同的阶段。

## 当前能力

| 大脑输出 | 身体 0.3.0 | v0.2 处理 |
|---|---|---|
| `expression`：14 种中文心境 + 强度 + 混合感受 | 六种离散表情 `idle/happy/sad/fear/surprise/anger`，强度参数尚不生效 | **已接入**：显式的有损映射；用强度调节淡入时长，原强度与混合感受保留在日志/回执 |
| `gesture`：点头、摇头、挥手、摊手/伸手等 | `nod / shake_head / wave / offer_hand` 等 | **已接入 4 个**：`nod→nod`、`shake→shake_head`、`wave→wave`、`offer→offer_hand`；其余明确失败或显式无动作 |
| `speak`：文本、情绪、重音、停顿等 Delivery | `speak_start → speak_audio → speak_end`；先收齐后播放，下巴按音量张合 | **已接入**：调用大脑的语音合成流，校验完整 PCM 后分块发送；等 `speech_finished` 才回 `done/audio-ended` |
| `stop`：大脑打断后生成 | `stop_speech + stop_action + stop_move` | **已接入**：立刻取消等待中的语音/手势，按顺序停止身体，再回执 |
| `gaze` | 没有只动眼睛/头的视线命令，`face_target` 会转整个身体 | **默认显式忽略**；`gaze_mode="face_target"` 可开启近似，默认不擅自把人转走 |
| `sing / murmur / breath / lamp` | 无对应已审阅接口 | **明确回 `failed/unsupported...`**，不假装完成（v0.2 不支持清唱） |

完整表和理由见 [`dhbridge mappings`](docs/architecture.md)。

## 无需 UE、无需 API Key：先看离线演示

需要 Python 3.11+。在仓库根目录：

Windows 可直接双击 [`demo.bat`](demo.bat)；它会用 `py -3`（或 `python`）建立项目内虚拟环境、安装依赖并运行演示。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m dhbridge demo
```

演示会启动一个真实的本机 MCP HTTP 服务（`SimBody` 模拟器的传输层），走和 UE 完全相同的客户端代码，跑完四轮：

```text
场景 1：开心 · 挥手 · 出声
  #1 done  expression:欣喜->happy
  #2 done  gesture:wave->wave
  #3 done  audio-ended
...
离线演示通过：12/12 个动作完成并回执，身体 API 0.3.0（模拟器）
```

它验证的是**动作/回执协议与桥接状态机**；`SimBody` 只记录 `emotion="happy"`、手势和合成 PCM 的时长，不渲染 MetaHuman。没有 API Key 时大脑不会生成对话，因此演示使用脚本化的 `ScriptedBrain`。

## 接入真实的大脑与 UE 身体

### 1. 准备两个上游

1. 按[大脑的环境配置](https://github.com/shank000/digital-human-brain/blob/main/docs/04-环境配置.md)把大脑跑在 `http://127.0.0.1:8765`，至少先让文字对话可用。配置密钥后，大脑会把情绪传给 `expression`、把回复交给 `speak`。
2. 按[身体的环境配置](https://github.com/zangyegui/digital-human/blob/main/docs/04-%E7%8E%AF%E5%A2%83%E9%85%8D%E7%BD%AE.md)安装 **Unreal Engine 5.8.4**，克隆身体仓库（含 Git LFS 的约 115 MB 文件），打开 `DigitalHuman.uproject`，等首次着色器编译完成，然后进入 **模拟 / 播放**。工程的 `UnrealMCPToolkit` 会在 `http://127.0.0.1:8000/mcp` 提供本机通道（仅限编辑器阶段一，不能用于发布）。

更细的检查点见 [`docs/ue-setup.md`](docs/ue-setup.md)。

### 2. 配置并检查

```powershell
Copy-Item config.example.toml dhbridge.toml
# 如果端口/路径不同，编辑 dhbridge.toml
.\.venv\Scripts\python.exe -m dhbridge doctor
```

`doctor` 只做只读检查：大脑 `/api/state` 是否可读、身体 MCP 是否应答、`get_version` 是否包含必需的 0.3.x 命令、UE 是否已在 Play/Simulate 中。它不会向身体发情绪或动作命令。

### 3. 启动桥接

```powershell
.\.venv\Scripts\python.exe -m dhbridge run
```

随后照常使用大脑画室聊天。大脑发 `expression`，MetaHuman 切表情；发 `gesture`，执行手势；发 `speak`，桥接器取到语音 PCM 后发到 UE 播放；播完才向大脑回执。日志中的 `#id` 就是大脑的 `action.id`。

人工打断：

```powershell
.\.venv\Scripts\python.exe -m dhbridge stop
```

它会调用大脑 `/api/stop` 并直接停止身体的语音、动作和移动。通过大脑画室中断也会生成 `stop` 动作，由正在运行的桥接器执行同样的停止流程。

## 可靠性设计

- **动作编号幂等**：每个大脑动作的 `(action.id, action.at)` 在 `var/bridge.sqlite3` 中先登记再执行。重复的 WebSocket 帧、重连后的待执行列表、ACK 失败后的重放，都不会让同一动作再执行一次；即使重置大脑数据库导致 `id` 从 1 重新开始，新时间戳也不会被旧回执误吞。
- **进程崩溃不重放**：进程如果在“已登记、未收到完成事件”时退出，下次会把该动作回执为 `failed/bridge_restarted_before_completion`，而不是在新进程里重做一遍。
- **不是收到命令就回成功**：表情立即被接受可回 `done`；手势要等 `action_finished`；语音要等 `speech_finished`；移动/视线要等 `move_finished`。
- **停止优先**：`stop` 的编号大于此前所有待执行动作；桥接器把此前未开始的动作标为中断，取消正在等待的事件，并尽快停止身体。停止后再来的新动作（编号更大）不受影响。
- **UE 重启自恢复**：UE 的 MCP 会话失效（`tools/call` 收到 HTTP 400/404）时，桥接器自动重新 `initialize` 并只重试这一次；请求尚未进入身体执行，所以不会重复副作用。运行中可用 `runtime.status()` 查看恢复次数；`doctor` 与 `runtime.status()` 可查看回执统计。
- **输入是数据不是代码**：只允许白名单里的身体命令；所有参数经 JSON → base64 传递，不会被拼成 UE 侧 Python 源码。模型的文本永远不会成为骨骼控制命令。
- **可核对而非假装**：身体不支持的 `sing / heart / lamp ...` 明确回失败；不支持的静默提示 `listen/blink/pause/look` 回 `done/noop:...`，日志和回执都写明没有物理动作。

详细状态机见 [`docs/architecture.md`](docs/architecture.md)。

## 已知限制（初代系统必须知道）

1. **表情表达能力受身体 0.3.0 限制**：只有六种离散预设，`intensity` 不生效，没有两种表情的交叉或混合。桥接器用淡入时长近似强度，但例如“难过中带着一点亲近”只能显示成 `sad`。这不是大脑情绪系统的完整保真投影。
2. **语音不是流式起播**：UE 0.3.0 的 `speak_end` 之前必须收齐 PCM；口型由音量驱动，不是音素口型；说话时表情动画暂停，说完后恢复。桥接器会先等待大脑整段语音流结束再送身体。
3. **UE 真实渲染未在本环境自动验收**：本仓库的离线测试验证了 MCP 线协议、映射、回执和中断；`SimBody` 不渲染 MetaHuman。需要按 [`docs/ue-setup.md`](docs/ue-setup.md) 在你的 UE 机器上完成人工检查。
4. **依赖云服务**：大脑需要 DeepSeek 凭据；语音还需要 DeepSeek TTS 或百炼凭据。`speak` 合成失败会明确回 `failed/voice_http_*`，不会假装说过话。
5. **只支持本机单用户**：没有鉴权、多租户或远程网络加固；沿用两个上游的环回地址与本机信任边界，不要把端口暴露公网。
6. **v0.2 不支持的通道**：清唱 `sing`、思考短音 `murmur`、呼吸 `breath`、虚拟台灯 `lamp`、自定义表情骨架控制、VR 运行版本。默认不处理 `gaze`（可显式开启 `face_target` 近似）。

更多见 [`docs/limitations.md`](docs/limitations.md)。

## 测试与工具

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m dhbridge mappings
.\.venv\Scripts\python.exe -m dhbridge mappings --json
```

当前 72 项测试全部不需要 UE、云端模型或 API Key：覆盖情绪/手势映射、请求格式、NDJSON PCM 解码、MCP 客户端与模拟 MCP 服务器、MCP 会话过期自动重握手、运行状态快照、SQLite 回执日志、完整离线演示、重复执行、ACK 失败重试、重启恢复、语音进行中打断、TTS 挂起期间打断、任务被新动作取代等。

如果本机有大脑源码及它的依赖，还可用 [`scripts/real_brain_e2e_check.py`](scripts/real_brain_e2e_check.py) 跑**成功语音**的真实服务端闭环（本地假模型 + 本地假 TTS，协议和 HTTP/WS 路径都是真的，不调用云、不运行 UE）。真实 UE 的现场验收仍需按 [`docs/ue-setup.md`](docs/ue-setup.md) 进行。

如本机有大脑源码 checkout 和它的 Python 依赖，可运行两项针对真实未修改大脑源码的检查：

```powershell
$env:BRAIN_SRC = "D:\path\to\digital-human-brain"
.\.venv\Scripts\python.exe scripts\upstream_contract_check.py
.\.venv\Scripts\python.exe scripts\real_brain_e2e_check.py
```

后者会启动真实的大脑 FastAPI 服务、真实 WebSocket/ACK 路径、真实 TTS NDJSON 渲染与真实 MCP 客户端（身体为模拟器）；完全离线，不调用 DeepSeek/百炼，也不包含 UE 渲染。

要让这个检查调用**真实 DeepSeek 模型**而仍然使用本地假 TTS，显式加上 `--live-deepseek`：

```powershell
$env:DEEPSEEK_API_KEY = "<你的 DeepSeek 密钥>"   # 仅进程环境变量，不写入仓库或日志
.\.venv\Scripts\python.exe scripts\real_brain_e2e_check.py --brain-src <brain checkout> --live-deepseek
```

不加该参数时不会发任何外部模型请求；加了之后只调用 DeepSeek API（实际产生费用），Qwen/云语音仍被本地合成 PCM 替代。密钥不会出现在输出 JSON、回执记录或文档中。

## 上游分析与仓库结构

- [`docs/upstream-analysis.md`](docs/upstream-analysis.md)：两个原始仓库的定位、架构、接口差异与风险分析；
- [`docs/architecture.md`](docs/architecture.md)：桥接流程、状态机、事件/中断和语音顺序；
- [`docs/ue-setup.md`](docs/ue-setup.md)：UE 工程的现场准备与人工验收；
- [`docs/limitations.md`](docs/limitations.md)：已知边界与下一步；
- [`docs/operations.md`](docs/operations.md)：运行、排障、数据路径和版本升级。
- [`docs/validation.md`](docs/validation.md)：本次自动测试、离线演示和真实大脑服务端联调的实测记录。

```text
src/dhbridge/
  config.py      配置、合理性检查、TOML/环境变量
  contracts.py   动作帧与回执契约、输入校验
  emotion.py     大脑情绪→身体六种预设的有损映射
  gestures.py    手势映射、显式 no-op、可选视线近似
  speech.py      /api/voice/stream 请求构造与 PCM/NDJSON 解码
  brain.py       大脑 HTTP + WebSocket 客户端
  mcp.py         UE 身体 MCP 客户端与命令白名单
  journal.py     SQLite 回执/幂等日志
  runtime.py     事件轮询、并发协调、中断与回执状态机
  sim.py         仅用于离线演示/测试的 SimBody + 模拟 MCP 服务
  demo.py        脚本化大脑 + 模拟身体的完整离线演示
  cli.py         run / doctor / stop / mappings / demo
```

根目录的 [`demo.bat`](demo.bat)、[`start_bridge.bat`](start_bridge.bat)、[`stop_bridge.bat`](stop_bridge.bat) 是 Windows 一键入口；`scripts/upstream_contract_check.py` 与 `scripts/real_brain_e2e_check.py` 是对真实大脑源码的可选契约/端到端检查。

## 授权

本仓库原创代码采用 [MIT License](LICENSE)。两个上游仓库均未在本仓库内再分发；它们的代码、MetaHuman 素材、Unreal 插件和第三方数据各有自己的条款，详见 [NOTICE.md](NOTICE.md)。本仓库不声称拥有上游许可，也不把 MetaHuman 素材纳入 MIT 授权。
