# 架构与状态机

## 组件

```text
BrainClient            McpBodyClient                Journal
  │ HTTP + WS            │ stdlib urllib HTTP        │ SQLite delivery 表
  ▼                      ▼                           ▼
BridgeRuntime ── asyncio body lock ── body.call ── Sim/UE MCP
  │ 单一事件轮询器：poll_events → Future/队列
  └ dispatch → 每 action 一个 asyncio task → 回执 POST /api/ack
```

所有阻塞式上游 HTTP 调用都在 `asyncio.to_thread` 中执行，WebSocket 使用原生异步；事件循环不被 MCP、TTS 或 ACK 的阻塞请求卡住。请求 body 的锁只保护单次命令，不覆盖等待动作完成的整个时长；所以 `stop` 可以插到两条 `speak_audio` 之间。每个动作的下一次 body 调用在**取得锁之后**还会检查是否已被较晚的 `stop.id` 抢占，避免排队中的旧手势在停止清理之后才启动。

## 一轮动作的典型顺序

大脑 `Brain.say` 会先调用 `face()`，再生成 `speak`，所以一次带声音的回复在动作流里通常类似：

```text
#21 gaze(target=user)
#22 gesture(name=nod, duration=.95)
#23 expression(name=欣喜, intensity=.86, expression="joy", blend={...})
#24 gaze(target=user)            ← say() 内再次 face()
#25 gesture(name=nod, duration=.95)
#26 expression(...)
#27 speak(message=..., text=..., delivery={...})
```

桥接器按 id 顺序 dispatch：

- `expression` 任务即时调用 `set_emotion`，接受后立即记录 `done` 回执；
- `gesture` 任务在调用 `play_action` 前先注册等待者，收 `action_finished` 后才 `done`；后一个同名动作取消前一个时，第一个拿到 `success=false → interrupted`，第二个拿 `success=true → done`；
- `speak` 任务并行获取 TTS，然后按顺序送 PCM，等 `speech_finished` 后回 `done/audio-ended`。身体允许说话与手势同时进行，因此不会先等到挥手播完才开口；
- 没有对应物理动作的 `listen/blink/pause/look` 回 `done/noop:<name>`，仅表示桥接策略已处理；不会声称身体做了物理动作；
- 不支持的 `heart/bow/shrug/tilt/yawn/smile` 回 `failed/unsupported_gesture:<name> ...`；不支持的整个 action kind（`sing/murmur/breath/lamp`）回 `failed/unsupported_action:<kind>`。由于 `detail` 上限 120，原因被截断但仍有机器可读前缀。

> `smile` 不映射成一次 `happy` 表情，因为那会覆盖大脑当前的持久情绪，并造成“笑完以后恢复成什么情绪”的歧义。它属于后续联动规则，不在 v1 中。

## 情绪映射

`emotion.py` 的 `plan_emotion()` 生成 `EmotionPlan`，调用身体时只发送 `label` 与 `fade_seconds`。

| 大脑 `name` | UE 预设 | 理由 |
|---|---|---|
| 平静 / 好奇 / 困惑 | `idle` | 六种里没有专注、探究；保持中性最不误导 |
| 亲近 / 欣喜 | `happy` | 眉眼舒展、露齿笑最接近正向表达 |
| 担心 / 难过 / 疲倦 | `sad` | 低能量/低落；担心和疲倦在六选一里用悲伤近似 |
| 不耐烦 / 生气 | `anger` | 六种里唯一带紧张/拒绝意味的预设 |
| 不安 / 慌张 / 害怕 | `fear` | 威胁相关；慌张/不安强度不如害怕，但预设无强度 |
| 惊讶 | `surprise` | 直接对应 |

英文 `expression` 只在 `name` 不认识时兜底：

`soft→idle, warm→happy, joy→happy, curious→idle, concern→sad, sad→sad, puzzled→idle, impatient→anger, firm→anger, surprise→surprise, rest→idle, startle→fear, fear→fear`。

强度 `intensity∈[0,1]`：

- 不发送给身体，因为 0.3.0 会忽略并给 warning，发送只会造成“好像生效”的假象。
- 映射为淡入时长：`fade = min + (max-min)*(1-intensity)`（默认 `min=.25, max=.60`，`idle` 固定 `.45`）；强情绪切得快，弱情绪柔和进入。
- `blend`/`coexisting` 等保留在 `EmotionPlan` 与日志，但身体只能显示一个预设。**这是有损的有意选择；不会在回执里写“完整再现了难过和亲近的混合”。**

未知的 `name` 和 `expression` 都落到 `idle`，`fallback=True`，回执 detail 依然记录原值：`expression:未知->idle`。这样新版本大脑添加一个情绪词不会让桥挂掉，也不会凭猜测显示夸张表情。

## 手势映射

| 大脑 | 身体 | 回执语义 |
|---|---|---|
| `nod` | `play_action(nod)` | 等 `action_finished(action=nod)` |
| `shake` | `play_action(shake_head)` | 等事件 |
| `wave` | `play_action(wave)` | 等事件 |
| `offer` | `play_action(offer_hand)` | 等事件；`offer` 是 brain 的“摊掌/示意”手势，身体最接近的是伸手握手，观感可能有差异 |
| `listen/blink/pause/look` | 不下发 motor 命令 | `done/noop:<name>` |
| `heart/bow/shrug/tilt/yawn/smile` 或未知 | 不下发 | `failed/unsupported_gesture:...` |

身体自己的 `point` 动作存在，但当前大脑的 `GESTURE` 词汇表不会生成它；如果未来大脑增加同名动作，可在 `DIRECT` 中显式加入后再使用。

`gesture_timeout_seconds` 默认 30 s。超时会调用一次 `stop_action` 并回 `failed/body_gesture_timeout`。正常时长不用于定时等待，只用来设置宽限/日志。

## 视线（默认关闭）

为什么默认关闭：

- 身体没有独立眼神/转头的 gaze 命令；`face_target` 会转整个身体。
- 大脑 `world.look()` 的 `xyz` 是 `[右, 上, 前]` 米，身体舞台是 `[前, 右]` 厘米；两者原点/初始朝向一致才可换。
- 大脑动作顺序里 gaze 紧跟着 gesture，开启 `face_target` 时一次转身通常会被随后的 `play_action` 取消，只能算视觉近似实验。

显式 `gaze_mode="face_target"` 时，带 `xyz` 的 gaze 转成 `face_target(x=100*z, y=100*x)`，等待 `move_finished`。`frame="screen"`（关注卡/画面运动方向）没有距离，始终不转。默认 `gaze_mode="ignore"` 回 `done/noop:gaze:<target>`。

## 语音流水线

1. 收到 `speak` 动作，必须带非空文本（最多 420 字符，与大脑 `Speech` 契约一致）。
2. 在 `_active_speech` 占位，构造请求：

```json
{
  "text": "你好，我是数字人。",
  "mood": "欣喜",
  "intensity": 0.86,
  "speech_action": 27,
  "cues": false,
  "timing": false,
  "rests": [], "color": "...", "rhythm": "...", "beat": {...},
  "blend": {...}, "nuance": {...}, "reserved": 0.0,
  "strength": 1.0, "pace": 1.0, "drowsiness": 0.0, "settle": ""
}
```

可选字段只从 `delivery` 中复制，未知字段不进入请求；`voice_id` 为空时完全不传，让大脑按它自己的设置选择默认声音（若配了百炼默认音色则用百炼，否则 DeepSeek 的声音）。也可在桥接配置中固定 `stella/tide/lingxin`。

3. `BrainClient.fetch_voice` POST `/api/voice/stream`，期望 HTTP 200。响应头 `X-PCM-Rate` 默认 24000。逐行解析：
   - `{"pcm":"..."}`：base64 严格解码，拼入字节串；每个块必须非空、偶数长度。
   - `{"cue":...}` / `{"pcm":...,"ends":...}`：忽略动画 cues，只取 PCM。
   - `{"error":"..."}`：失败。
   - 必须看到 `{"done":true}`；否则视为截断。
   - 总时长 >120 秒失败（身体最多 120 秒）。没有音频/空音频失败。
4. 以约 0.4 秒（24000 Hz 时 9600 样本、19200 字节）一块，先 `speak_start(sample_rate=24000, channels=1, encoding="pcm_s16le")`，再循环 `speak_audio(audio_base64=...)`，最后 `speak_end`。
5. 只有 `speech_finished` 事件才得到 `done/audio-ended`。`speech_stopped` 或操作者 stop 得到 `interrupted`。等 180 秒超时会 `stop_speech` 并回 `failed/speech_timeout`。
6. 合成或身体错误回 `failed`。注意：如果合成成功而身体在接受音频前停止，会失败并通知大脑；不会把文字记成已播出。

为什么不在生成 TTS 时边取边发：身体 0.3.0 `speak_end` 之前不播放，必须收齐；桥接器先累积完整再发可以减少在身体上残留未完成语音的状态。延迟成本来自身体限制，不是网络多转了一次。

## 回执与 SQLite Journal

表 `delivery`：

```sql
action_id INTEGER NOT NULL,
action_at REAL NOT NULL,          -- 与 action_id 组成主键；防止重置大脑库后 ID 碰撞
kind TEXT,
claimed_at REAL, updated_at REAL,
receipt_status TEXT NULL,      -- done/failed/interrupted/deferred
receipt_detail TEXT NULL,
acked INTEGER NOT NULL DEFAULT 0,
PRIMARY KEY (action_id, action_at)
```

生命周期：

```text
(不存在)
  └─ dispatch 首次看到 id → claim() 插入 (receipt=NULL, acked=0)
        ├─ 效果执行 → 等身体事件/或立即接受 → finish(status, detail) 只写一次
        │        ├─ POST /api/ack 成功（含 accepted:[]）→ mark_acked
        │        └─ ACK 网络错误 → 保留未 ACK；大脑重发同一 id 时只重发回执
        └─ 进程在 finish 前死亡 → 下次 claim() 看到 NULL → failed/bridge_restarted_before_completion
```

- **同一进程**：`_inflight` 集合在异步事件循环中同步检查/加入，重复帧不启动第二个 task。
- **ACK 已成功**：再次收到旧 id，`claim().acked=True`，直接忽略。
- **ACK 失败**：`finish` 已持久化，新进程/重连后收到同一 id 只重发旧回执，不执行身体动作。
- **已执行但进程死亡在 finish 前**：无法知道身体是否已动，这是经典至少一次问题。桥接选择**不重放**，而是诚实回失败说明重启中断；需要人工重试。这一窗口不会造成第二次肢体动作/语音。
- 关闭时取消 in-flight task 会留下 NULL receipt；下一次由上述恢复路径转失败。正常退出前会等 `wait_idle`（CLI/运行不会主动退出）。
- DB 只存动作 id、kind、回执和无敏感内容的 detail；不存聊天正文、音频或凭据。

重复 body 命令的 ACK 批次未使用；逐条 ACK 更便于精确落账。`/api/ack` 单批上限 64。

## 中断语义

`_handle_stop(action_id)`：

1. 将 `_cancelled_before = max(..., stop.id)`。所有 `id < stop.id` 且尚未开始身体调用的任务在检查点立即回 `interrupted/stopped_before_start`；
2. 若有当前 `_active_speech`，置 `cancel` 并立刻结束它的 `Future`；语音 worker 在取 TTS 后、每块之间、`speak_end` 前都会检查，已经送出的部分由随后 stop 清空；
3. 取消 gesture/move 等待并清空对应 FIFO，相关 worker 收 `False` → interrupted；
4. 依次调用 `stop_speech`、`stop_action`、`stop_move`；身体返回 `not_running` 不算失败，其他错误会汇总成 `failed/stop_partial ...`；全部成功/已空闲回 `done/stopped`；
5. stop 本身立即 ACK。大脑本来已经在 `/api/stop` 时把 speaking 动作标为 interrupted，所以之后 speech worker 发出的 interrupted 回执可能被大脑 `accepted=[]` 拒绝；桥接仍把它记为本地 acked，不会无限重试。

没有 `stop` 也不代表不会出现 `speech_stopped`：例如身体自身/其它客户端停止说话会产生事件，桥接把该次 speech 记为 interrupted。

**不变量**：在正常事件顺序下，桥接不会在 `speech_finished` 之前给 `speak` 发 `done/audio-ended`，不会把 unsupported 动作回 done，不会因重复 id 执行两次身体效果。

## 事件归属

身体的事件没有大脑 action id，只有 `action` 名称/成功值。桥接的约定：

- `action_finished`：按动作名 FIFO 找最老的未完成等待者。同类型串行由身体 `play_action` 新命令先取消旧动作保证；
- `move_finished`：只有当前一个 `_move_waiter`（gaze opt-in）；
- `speech_finished` / `speech_stopped`：只交给 `_active_speech`，且必须 `awaiting_end=True`（已调用 `speak_end`），避免旧语音的迟到 finished 事错算成新语音；每个语音独立等待者；
- `emotion_changed/mode_changed` 等诊断事件被消费但不单独回执。

轮询任务和命令任务共享 body 调用锁；`poll_events` 清空队列是线协议语义，轮询器是唯一调用者。

## UE 会话失效与运行观测

- UE 编辑器或 Play/Simulate 重启后，旧 `Mcp-Session-Id` 可能被拒绝。`McpBodyClient._post` 对 `tools/call` 收到的 HTTP 400/404 抛出 `BodySessionExpired`；`call()` 在互斥锁内 `initialize(force=True)` 后**只重试一次**。这里允许重试有副作用命令（`play_action/speak_*`）的原因是：HTTP 层在工具调用返回前就拒绝了请求，尚未到达 `execute_python`。响应超时/断线属于不确定是否执行，不会自动重放。
- `session_recoveries` 统计重握手次数；`BridgeRuntime.status()` 给出 `body_ready`、`body_version`、运行中动作、活动语音、后台任务数、Journal counts、未 ACK 数、最近 10 条回执和恢复次数。`completed` 仅保留最近 512 条（`deque(maxlen=512)`），不充当第二份动作日志。
- `dhbridge doctor` 额外读取已有回执库的计数，无副作用；如果数据库尚未创建不新建。

## 失败分类

| 场景 | 回执/行为 |
|---|---|
| 身体 MCP 不可达、超时、协议错误 | 在 `wait_body_running` 阶段等待，不会提前 ACK；运行中执行则 `failed/body_unavailable:...` |
| 身体在编辑器但未 Play/Simulate | 起动等待，不消费动作；`get_state running=false` |
| 身体版本/缺少必需命令 | `initialize` 抛 `BridgeStartError`，桥接拒绝启动（避免假装兼容） |
| TTS HTTP error / 无音频 / 截断 | `failed/voice_http_<status>...` 或 `voice_unavailable:...` |
| 身体拒绝命令（参数/状态） | `failed/body_error:<code>`；`not_running` 归入身体错误 |
| 手势取消 | `interrupted` |
| ACK 网络失败 | 不回滚身体；本地保留 receipt，由重连/重放重投 |

`doctor` 检查的是启动前条件；运行中的瞬时错误由日志暴露，不改变大脑记忆内容本身（只有对应回执影响它的对话/学习状态）。
