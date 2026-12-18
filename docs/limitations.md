# 已知边界与下一步

## 当前 v1 的边界

### 情绪表达是不保真的六选一

- 大脑 14 个情绪词、强度、`blend` 与同时感受；身体 0.3.0 只有 `idle/happy/sad/fear/surprise/anger` 六个预设，`intensity` 在身体端无效。
- `emotion.py` 显式映射五个“不可直接对应”的情绪到最近预设，并用 `fade_seconds` 反映强弱。身体端仍以全强度播放。
- 所谓“把情绪传给身体”是**工程映射**：日志、情绪名、回执可追溯，但不是对主观情绪的测量或忠实模拟。
- 未来可在 UE 侧增加：基于 face control rig 的混合强度/复合表情预设，和桥接器的 `blend`/`intensity` 对齐；这需要 UE 真机和美术/绑定验证，v1 不做猜测性骨骼控制。

### 动作覆盖不完整

| 大脑动作/输出 | v1 结果 |
|---|---|
| `nod`, `shake`, `wave`, `offer` | 直映到身体手势 |
| `listen`, `blink`, `pause`, `look` | 有意 no-op；只有 `noop` 回执，不声称身体动了 |
| `smile`, `tilt`, `heart`, `bow`, `shrug`, `yawn` | `failed/unsupported_gesture` |
| `gaze` | 默认忽略；可选 `face_target` 整身转向 |
| `speak` | 已接通；依赖大脑的 TTS |
| `sing` | `failed/unsupported_sing_in_bridge_v1` |
| `murmur`, `breath`, `lamp` | `failed/unsupported_action` |

### 语音链路受身体限制

- 身体先收齐 PCM，`speak_end` 后才开始播；桥接器也先等大脑合成流完成。TTS 慢的时候首声延迟明显。
- 下巴按音量，不按音素；说话期间表情动画暂停，完成后恢复该情绪预设。
- 不转发浏览器 voice animation cues（`cues`/`timing` 恒为 false）和歌曲 cues；v1 不做歌词口型。
- TTS 失败会回 failed，不会自动改用本地 TTS 或改变声音；桥接不保存音频，音频只存在内存、发完即丢。

### 可靠性的精确含义

- “幂等”指**桥接器不会对同一大脑 action id 再次发起身体效果**。身体命令自己不是幂等协议，尤其是 `play_action`/`speak_start`。
- 崩溃窗口：进程在身体已执行但 `journal.finish()` 之前退出，下次会回 `failed/bridge_restarted_before_completion`，不重放。因此肢体可能已经动过，而大脑得到失败；这是为安全选择的不重放策略。
- 取消存在异步边界：`stop` 到达时可能已有一块 `speak_audio` 在 MCP 调用中完成；随后马上 `stop_speech` 清掉缓冲/播放。不会把剩余句继续送完。
- 事件不带大脑 id；依靠 FIFO 等待者与身体的动作串行/新动作取消旧动作语义。若未来身体改成并发同名动作或多消费者 `poll_events`，桥接必须升级协议。
- 若 UE 编辑器/Play 会话重启，桥接器在 `tools/call` 收到 HTTP 400/404 时会重新 `initialize` 并只重试一次；该响应发生在上游执行命令前，因此不会重复肢体/语音效果。`get_state/poll_events` 也会触发同样的恢复。**真实 UnrealMCPToolkit 返回的状态码尚未现场确认**；若 UE 一直不可达，桥接器等身体恢复后再执行待处理动作。若错误发生在命令已进入 UE 后（超时/断线），桥接不会自动重放有副作用的动作，而会如实失败。
- 同一时间只支持一个 UE MCP 客户端消费事件；不要同时运行上游示例客户端。

### 平台、部署和隐私

- 身体通道是 UE 编辑器本地的 `execute_python` 调试工具，**不能用于打包发布/VR 阶段二**；公开端口等于把编辑器代码执行能力暴露出去。本桥接继承“环回 + 本机可信”的边界。
- 桥接数据库只保存动作 id、类型、状态和简短 detail；不保存对话文本、TTS 音频或凭据。它包含动作诊断信息，仍应视为本机私密文件。
- 日志不打印台词全文，只打印动作类型/情绪名/映射结果/文本长度；但 `doctor` 会读大脑 `/api/state` header 元数据——不要把完整状态或日志随意公开。
- bridge 需要 Python 3.11+；上游大脑文档主要验证 Windows 11 + Python 3.13，UE 为 Windows 11 + UE 5.8.4；其他平台未验证。
- 未实现云服务预算/计价；大脑自己的后台费用规则仍生效，桥接只增加一次语音合成请求和转发。
- 无项目级上游许可：代码可运行不代表可商用/再分发；MetaHuman 和音乐/非商用数据条款需要自行核对。本仓库 MIT 只覆盖原创桥接代码。

## 现场验证清单（v1 升级为验收版前必须做）

1. 真 UE 5.8.4：六种大脑映射标签逐一人工观察，确认过渡时长/观感；截图或录屏保存。
2. 校验语音：16 kHz/24 kHz/48 kHz 大脑输出；完整 PCM、wav 播放、停止、连续两句、静音设备、MCP 大请求体。
3. 并行：说话 + wave/nod/offer 同时；转全身 gaze 被手势取消；stop 打断语音和动作。
4. 故障注入：UE 未进入 Play、退出 Play、重启 UE、重启桥接、断网、TTS 429/401、ACK 超时。
5. 多轮真实对话：确认大脑根据 `audio-ended`/`failed`/`interrupted` 更新上下文，不把失败当说过。

## 可行的 v2 方向（按收益排序）

1. **在 UE 端补表情强度和复合表情**：把 `intensity` 与 `blend` 做成预先验证的 face control 预设/曲线混合，不开放任意骨骼给语言模型。
2. **真口型/更低延迟的语音**：运行时 PCM 播放（SoundWaveProcedural 等）和字素/音素边界；在身体端实现真正的流式起播与中断位置回传，再更新桥接的逐块/回执。
3. **扩展手势**：为 `smile/tilt/heart/bow/shrug/yawn` 做有美术审阅的 UE 动作；先在身体 API 加命令，再桥接。
4. **视线与镜头**：让 UE 暴露只转头/眼的 gaze API 和椅子/房间坐标标定；替换 opt-in `face_target`。
5. **发布版传输**：按身体仓库路线选型（UDP/OSC 或 WS），桥接抽象成同一个 `BodyTransport` 接口，保留相同回执语义。
6. **可观测性与预算**：按 action id 记录端到端延迟、失败率与 TTS 秒数；设置每日硬预算（非单靠大脑活动次数）。

## 不要声称的事

- 不要把离线演示通过写成“UE 已验收”或“MetaHuman 已真实表演”；
- 不要把 6 个预设说成完整还原了 14 种情绪/混合感受；
- 不要把动作回执说成用户听见/看见了（回执只说明执行端报告完成）；
- 不要把这些工程状态说成证明了主观意识或真实情感。
