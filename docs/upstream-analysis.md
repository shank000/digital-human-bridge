# 上游分析：大脑与身体

核对日期：2026-12-18。分析对象是两个公开仓库的当前 `main`，没有把任何上游源码复制进本仓库。

| | 大脑 | 身体 |
|---|---|---|
| 仓库 | [shank000/digital-human-brain](https://github.com/shank000/digital-human-brain) | [zangyegui/digital-human](https://github.com/zangyegui/digital-human) |
| 本次核对提交 | `ac499962079e71de1117a7a331bdcdb4c592aba6` | `0dcd2ca89c72192a07ac2e3dbb88e80d16751637` |
| 公开历史 | 2 个提交，最新提交时间 2026-12-17 UTC；仓库创建于同一天 | 9 个提交，2026-12-11 至 2026-12-16 |
| 规模/语言 | 675 个文件；Python 约 3.4 MB，另有 JS/Java 等；核心 `digitalhuman/` 约 3.48 万行 Python | GitHub 元数据约 382 MB；主体是 UE `Content/`，含 MetaHuman 资产；控制代码为 Python，文档为中文 |
| 定位 | 数字人“大脑”：云端大模型驱动的角色、对话、情绪、记忆、语音与行为调度 | 数字人“身体”：UE 5.8.4 工程，MetaHuman 角色、舞台、表情/手势/走动与说话接口 |
| 控制版本 | 文档版本 3.25.2 | Body API 0.3.0 |
| 项目级 LICENSE | 无（GitHub `license: null`）；有第三方许可 | 无项目级许可（`license: null`）；MetaHuman/UE 归 Epic 条款，MCP 插件为第三方 MIT |

## 1. 大脑：一个受约束的角色智能体运行时

### 1.1 架构与数据流

大脑是单用户的本机 FastAPI/Uvicorn 服务，默认 `127.0.0.1:8765`。`Brain` 是核心单写入者，后台时钟约 250 ms tick；`create_app` 的生命周期还启动口语复盘、练习、自主追求、备份和安卓监视等 worker。

一次对话的大致链路：

1. 浏览器或外部入口提交文字/语音/观察；
2. `Brain._think` 选择近期上下文、长期记忆、情绪、关系、未完成意图和技能卡；
3. `Harness.prepare` 决定本轮能力与权限，必要时通过官方 DeepSeek Harness SDK 做多步只读查证或安卓操作；
4. `Cognition.decide` 让 `deepseek-flash` 在思考模式下输出严格 JSON；
5. 宿主机用 Pydantic、事实核对、证据约束、行为规则审查模型提案；
6. 通过后，宿主机把 `gaze / gesture / expression / speak / stop` 等动作插入 SQLite `action` 表并 `publish()`；
7. 外部执行端执行并交回回执，状态再影响下一轮。

关键点：**模型只提议，宿主机决定和执行。** 模型不会直接操作骨骼。对话/情绪/记忆都归 Python 服务；没有本地权重、没有向量数据库、没有模型训练。长期检索以 SQLite FTS5、词项和规则为主。

### 1.2 外部执行协议

- `WS /ws/motion`：只发送 `status="pending"` 的动作，每条为 `{id, at, kind, args, status, detail}`，按 id 升序。`args` 是 JSON 对象。连接建立时 cursor 从 0 开始，可能重发仍然 pending 的旧动作；因此**外部执行端必须按 `id` 做幂等**。
- `POST /api/ack`：提交 `[{action_id, status, detail?, playback?}]`，`status ∈ done/failed/interrupted/deferred`；单批最多 64。只有 `pending` 的动作第一次 ACK 会被接受。`detail` 最长 120 字符。`/api/ack` 返回 `{"accepted":[id,...]}`。
- `POST /api/voice/stream`：请求体为 `Speech` JSON（`text`、`speech_action`、`mood`、`intensity`、口播 delivery 字段等），返回 NDJSON：`{"pcm":"<base64 24 kHz mono s16le>"}` / 可选 cue / `{"done":true}` / `{"error":"..."}`。`speech_action` 必须仍等于大脑当前 `speaking` 动作。
- `POST /api/stop`：中断当前一轮并生成一个待执行的 `stop` 动作；大脑自己会把正在说的 `speak` 标为 `interrupted`，外部端执行完身体停止后再对 `stop` 回 ACK。
- 动作类型：`gaze`（target/xyz/yaw/pitch/duration）、`gesture`（name/label/duration 等）、`expression`（`mind.outward`：中文 `name`、`tone`、英文 `expression`、`intensity`、`background`、可能的 `blend`/`coexisting`）、`speak`（message/text/tone/delivery/gesture_id/...）、`sing`、`stop`，另有内部/辅助型的 `murmur/breath/lamp`。

### 1.3 情绪与表达

`mind.EMOTION` 有 14 个中文核心词：

`平静、亲近、欣喜、好奇、担心、难过、困惑、不耐烦、生气、惊讶、不安、疲倦、慌张、害怕`

每个词还映射到语气/英文表达码：

`soft, warm, joy, curious, concern, sad, puzzled, impatient, firm, surprise, concern, rest, startle, fear`

`mind.outward` 还会附上 `affect.performance` 的结果：`blend`（各情绪通道的混合强度）、`reserved`、`shade`、`nuance`、`pride`、`hesitation`、`timid`。它用于声音、表情和节制，不等于身体能一比一复现的情绪。项目自己在 `affect.py` 说这些是角色设计，不是心理测量；也不能作为机器具有主观意识的证据。

### 1.4 优点与风险

**强项**

- 权限边界清晰：模型提案、宿主提交；工具是本轮白名单；官方 DSH overlay 禁 shell 和文件工具；安卓页面有隐私过滤。
- 回执意识强：说着、字幕显示、播完、手机真的打开页面是不同状态。
- 交互细节丰富：主动发言冷却、停顿、打断、播放进度、忙碌/免打扰、长期记忆更正、情绪余波。
- 测试与文档很重：66 个 Python 测试文件、901 个测试函数（含参数化）、约 1.95 万行 Python 测试；很多测试用 `MockTransport` 和本地桩，不需要真实云模型。

**风险/限制**

- 巨型核心：`Brain` 类约 4,148 行、`create_app` 778 行、`Cognition.decide` 551 行、`Brain._complete` 465 行；核心目录约 1,469 处正则调用，规则/提示词耦合高。
- 效果主要是作者自测/回放；测试和文档里的延迟不能当成真实设备或独立基准。
- 强依赖云端 DeepSeek/千问和具体预览模型，模型升级、提示变更会影响行为；所有决策用 MAX 思考，费用和延迟不低。
- 默认长期记忆、主动性和后台生活开启；关网页不等于停费。
- 安卓 UI 文本、Activity 名、敏感页过滤都依赖具体 App 版本；UE/VR 尚未端到端验收。
- 公开历史只有两天内的 2 个提交，无 CI 配置，无项目级 LICENSE，部分素材是非商用/ShareAlike；不是可直接商用的开源库。

## 2. 身体：UE MetaHuman 前端

### 2.1 资产与工程

仓库是 UE 5.8.4 工程，包含 MetaHuman 角色、舞台、六种表情、控制绑定、动作、走路/转向、语音播放和 VR 配置。`Content/MetaHumans` 和 `Content/Characters` 是绝大部分体积；部分角色源文件走 Git LFS（README 提到约 115 MB 的 LFS 文件）。

外部控制的传输是：

```text
Python 客户端
  → HTTP POST http://127.0.0.1:8000/mcp（MCP JSON-RPC，可能是 JSON 或 SSE 回复）
  → tools/call: execute_python {python: "<base64 包裹的代码>"}
  → print(api.report(api.call("command", **args)))
  → 工具返回文本中含 "DH_API {json}" 行
```

编辑器 MCP 只能在本机使用，而且 `execute_python` 本身能在编辑器里执行任意 Python；**绝不可暴露公网**。本桥接器只把经过允许的命令和 JSON 参数 Base64 后交给它，模型文本不会成为源码。

### 2.2 Body API 0.3.0 命令（与本系统相关）

| 类别 | 命令 | 关键语义 |
|---|---|---|
| 查询 | `get_version`, `get_state`, `poll_events` | `get_version` 不要求运行中；`get_state` 有 `running`、`emotion`、`speaking`、`action`、`moving`、`expression_fading`、`body`；**`poll_events` 会清空事件队列，只能有一个消费者** |
| 模式/表情 | `set_mode`, `set_emotion(label,intensity=1,fade_seconds=0)` | 六种 `idle/happy/sad/fear/surprise/anger`；`intensity` 仅校验、不生效；`fade_seconds>0` 是淡到中性再淡入，非真正的双表情交叉；说话期间设置会延后到说完 |
| 手势 | `play_action(name,direction?,speed,phases?)`, `stop_action` | `wave/nod/shake_head/point/offer_hand/custom`；立即返回 `ok,duration`，完成发 `action_finished{action,success}`；新动作/走开会取消旧手势（旧事件 `success=false`） |
| 走动/朝向 | `move_to`, `stop_move`, `turn_to`, `face_target` | 舞台坐标：原点为本次运行初始站立点，`+X` 初始朝向、`+Y` 右手、单位厘米、yaw 度正向右；完成发 `move_finished{success}` |
| 语音 | `speak_start(sample_rate,channels,encoding)`, `speak_audio(audio_base64)`, `speak_end`, `stop_speech` | 仅 16-bit PCM、单声道、8000–48000 Hz；每块 0.1–1 秒且不能切样本；**先收齐再播放**；最长 120 秒；完成后 `speech_finished{duration}`；中断 `speech_stopped` |
| 底层骨架/控制器 | `get_skeleton/get_controls/get_control/set_control/turn_control/aim_control/reset_controls/stand` | 160 身体控制、175 脸部控制，头部等可调；该组属于手工/高级调试，本桥接器 **不暴露**给大脑动作流 |

坐标说明：大脑 `world.look()` 的 `xyz` 是 `[右 x, 上 y, 前 z]` 米（`yaw=atan2(x,z)`、pitch 以 1.56 m 眼高计算）；身体 `face_target` 是舞台 `[X 前, Y 右]` 厘米。二者**仅在原点、初始朝向一致的假设下**可换为 `X=100*z, Y=100*x`。因此本仓库默认不映射 gaze，`face_target` 只是显式 opt-in 的近似。

### 2.3 优点与限制

**强项**

- 接口按“意图”设计，返回结构统一 `{ok,command,error,warnings,...}`，支持动作完成事件，适合做回执。
- 文档坦诚写清：强度无效、先收齐后播、按音量张嘴、说话暂停表情、未在 Quest 3 真机验证。
- 全控制器可读写，后续可扩展更丰富表情/动作；6 种预设 + 淡入已足以做初代表情情绪表达。
- 身体 README 和脚本都提醒 MetaHuman/UE 授权边界；角色是原创虚构成年人。

**限制/风险**

- 0.3.0 的表情预设只有 6 种，无法直接表达大脑全部 14 种情绪或混合/强度；不提供只动眼的 gaze，而是 `face_target` 转身。
- `play_action` 是控制绑定摆出来的简单手势，不是动捕动画；没有独立 face-only 表情手势，`blink/listen/smile` 等没有对应 motor command。
- 说话必须整段缓冲后播放，TTS 慢则首声慢；口型是按音量开合，不是音素/Viseme。
- `poll_events` 破坏性消费；多客户端/多消费者可能丢事件。本桥接器是唯一消费者。
- 编辑器 MCP 仅用于开发；没有发布版传输（VR 阶段仍是文档计划）；没有寻路/避障；没有在头显验过混合现实。
- 无项目级 LICENSE，资产只能依 Epic 条款与 UE 使用。

## 3. 两边为何不能“直连”

| 差异 | 大脑 | 身体 | 桥接器处理 |
|---|---|---|---|
| 传输 | WS `/ws/motion` + HTTP `/api/ack`、`/api/voice/stream` | HTTP MCP `execute_python` → `DH_API` | 两边各写客户端；MCP 用 Base64 JSON 传参 |
| 情绪词表 | 14 个中文 + 英文 voice 表达码 + 强度/混合 | 6 个英文标签，强度忽略 | 显式映射表；强度→淡入时长；原数据保留日志 |
| 动作词表 | nod/shake/wave/offer/heart/bow/shrug/blink/look/listen/smile/pause/tilt/yawn | wave/nod/shake_head/point/offer_hand/custom | 4 个直映；listen/blink/pause/look 为显式 no-op；其他明确失败 |
| 语音 | `speak` 动作给文本/绑定/情绪，语音由 `/api/voice/stream` 合成 | 自己要收 PCM 才能播且需要整段 | 根据 `speech_action` 取流；解码 NDJSON，校验 done 和长度，按 0.4 秒切块 |
| 完成语义 | 等真实回执，不按 duration 猜 | 命令立即 ok；完成靠 `poll_events` | 单一事件轮询器；按事件名和 FIFO 等待者匹配；语音用最靠近的 speech 事件 |
| 去重 | `id` 单调，pending 会重发 | 无 action id，重放 `play_action` 会重做 | SQLite Journal 以 brain id 为主键，先 claim 再执行，先落回执再 ACK |
| 中断 | `/api/stop` 生成 `stop` 动作，并把正在说的 speak 标 interrupted | 三个 stop 命令无统一事件 | 收到 stop 立即取消较旧任务和等待者，调 `stop_speech/stop_action/stop_move`，然后再回执 |

## 4. 为什么采用独立桥接器而不是改上游

1. 两边都有明确版本和接口；不修改上游能让升级、回溯和授权边界简单；
2. 大脑的健康回执模型本身要求外部执行端来做适配，官方文档也建议写适配器；
3. 身体是 UE 工程，直接改蓝图/Python 需要编辑器环境，隔离故障更困难；
4. 独立仓库可以单独测试：无 UE、无云模型时也能完整测试 MCP/回执/中断；真机接入只替换底层 body 端点。

初代可交付的是**桥接与可重复验证的协议闭环**；MetaHuman 的最终观感、实时口型与 VR 验收仍在 UE 真机上进行。
