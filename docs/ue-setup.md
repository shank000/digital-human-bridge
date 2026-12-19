# 接入真实 UE 身体

本页是现场联调清单。桥接器不修改 UE 工程，也不复制它的文件；所有身体命令均走上游自带的 Body API 0.3.0。

## 准备

1. **Unreal Engine 5.8.4**：按上游 [README](https://github.com/zangyegui/digital-human/blob/main/README.md) 和[环境配置](https://github.com/zangyegui/digital-human/blob/main/docs/04-%E7%8E%AF%E5%A2%83%E9%85%8D%E7%BD%AE.md)安装。上游当前只说明 Windows 11 / UE 5.8.4 环境，其他版本未验证。
2. **身体仓库**：直接克隆 [zangyegui/digital-human](https://github.com/zangyegui/digital-human)，保留 Git LFS。上游说有一个约 115 MB 的文件走 LFS；缺少它时角色可能不完整。
3. **大脑仓库**：按[环境配置指南](https://github.com/shank000/digital-human-brain/blob/main/docs/04-%E7%8E%AF%E5%A2%83%E9%85%8D%E7%BD%AE.md)启动 DigitalHuman 服务，地址保持默认 `http://127.0.0.1:8765`。配好 DeepSeek 连接并至少完成一次文字对话；要做语音，还需要在“声音与动作”配好一个 TTS（DeepSeek 音色或百炼）。
4. **桥接仓库**：Python 3.11+，建议直接使用 CPU 版 Python 3.12/3.13 的虚拟环境：

```powershell
cd <你的 digital-human-bridge 目录>
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item config.example.toml dhbridge.toml
```

也可以跳过手工建环境和复制配置：在 UE 与大脑都就绪后，直接双击仓库根目录的 `start_bridge.bat`（先建环境，再自动运行 `doctor`，最后启动桥接）；`stop_bridge.bat` 用于人工中断；`demo.bat` 只跑离线演示，不需要 UE。

## 第一步：只验证身体可用

1. 双击身体的 `DigitalHuman.uproject`；首次加载会编译着色器，等待完成。
2. 点编辑器工具栏的 **模拟（Simulate）** 或 **播放（Play）**。数字人站在舞台上、面向镜头。此时保持运行，不要退出播放。
3. 确认端口：

```powershell
Test-NetConnection 127.0.0.1 -Port 8000
```

   `TcpTestSucceeded : True` 只说明端口在听，不说明 MCP 已初始化或 UE 在播放。
4. 在不启动桥接器时，可以先用上游自带的最小客户端核对工程：

```powershell
python <身体仓库>\docs\brain_client_stage1.py
python <身体仓库>\docs\brain_client_stage1.py body
```

   预期先切到开心再回待机；`body` 依次点头、摇头、挥手、伸手、走一步、转回来。若这一步失败，先排查 UE 工程/插件，不要归因给桥接器。

> 不要同时运行这个客户端和桥接器：两边都会调用 `poll_events`，而该接口会清空队列，可能互相吃掉完成事件。只能在两边之间二选一，或停掉另一个。

## 第二步：桥接器只读自检

```powershell
.\.venv\Scripts\python.exe -m dhbridge doctor
```

通过时类似：

```text
[OK] brain: brain reachable; model=deepseek-flash status=已连接 phase=idle
[OK] body MCP: body API 0.3.0
[OK] body Play/Simulate: running
结论：桥接前置条件满足。
```

常见失败：

| 输出 | 检查 |
|---|---|
| `brain MCP` 不可达 / `brain HTTP` | 大脑 `run.py` 是否在 8765 运行；`brain_url` 是否写错 |
| `body MCP unreachable` / HTTP 400 missing session | UE 工程是否加载了 `UnrealMCPToolkit` 并暴露 `http://127.0.0.1:8000/mcp`；是否选错端口 |
| `body API ... lacks commands` 或低于 0.3.x | 身体仓库版本不够新，必须包含 `0.3.0` 的语音、表情淡入与 `face_target`/`stop_move` 等命令 |
| `body Play/Simulate: not running` | 编辑器开着但没点 Play/Simulate，或刚重启了播放；让模拟保持运行后重新运行 doctor |
| Windows 代理干扰 | 桥接客户端显式绕过代理访问 loopback；若你改过上游端口，确保仍为回环且本地防火墙允许 |

如果 UE 在桥接运行中重启了 Play/Simulate：桥接器会对被拒的 MCP 会话（`tools/call` 返回 HTTP 400/404）自动重新 `initialize` 并重试一次，运行中的 `runtime.status()["body_mcp_session_recoveries"]` 可查看次数。`doctor` 是新进程的一次性检查，不能读取正在运行的桥接进程内存计数。若真实插件使用不同的失效状态码，按日志处理并重启桥接。

`doctor` 不发送 `set_emotion / play_action / speak_*`，因此不会让角色动，也不会调用模型或语音服务（它只读取大脑状态和模型连接摘要，不打印、保存密钥）。

## 第三步：启动并验收

```powershell
.\.venv\Scripts\python.exe -m dhbridge run
```

再用浏览器打开大脑画室聊天。按照下面的对应关系做人工验收。大脑实际会选哪个情绪/手势由模型决定，**不保证每句话都按你期待的情绪出现**；如果模型没有输出某个动作，不能算桥接失败。

| 验收项 | 建议做法 | 预期 |
|---|---|---|
| 情绪基础 | 先让大脑在对话里开心/难过；或查看桥接日志的 `expression #... 欣喜 -> happy` | 对应 MetaHuman 表情切换，`fade_seconds` 在 0.25–0.60 秒内；日志能看到原情绪名和映射后标签 |
| 表情不被无依据重发 | 连续两轮同一情绪 | 大脑若仍发 `expression`，桥接会照发一次；身体会重播表情动画。这是上游模型/大脑策略，不是桥接自行周期重发 |
| 情绪期间说话 | 让数字人说一句带情绪的话 | 说话时脸被下巴占用，表情可能暂停；语音播完后回到该情绪预设 |
| 手势 | 当大脑输出 `wave` / `nod` / `shake` / `offer` | 日志 `gesture:...->...`；只有身体发回 `action_finished(success=true)` 才 `done`。若句子说话同时输出，两者可并行 |
| 语音完整播放 | 说完一整句后观察 | 日志依次出现 `speech #N synthesised ...`、身体 `speak_*`、最终 `ack #N done audio-ended`，并听到完整声音 |
| 无凭据语音 | 去掉 TTS 凭据或让 TTS 返回错误 | 日志 `ack #N failed voice_http_...`；身体不会假装朗读；大脑仍保留文本，可根据状态提示处理 |
| 打断 | 说话途中执行 `python -m dhbridge stop`，或在画室点打断/说“别说了” | 身体立刻静音，正在等待的动作回 `interrupted`，`stop` 自身回 `done`；新一句正常开始 |
| 重启恢复 | 桥接运行时结束进程，再启动；期间让大脑继续发送 | 未完成的旧动作回 `failed/bridge_restarted_before_completion`，不会重复挥手/再播一遍 |
| 不支持的输出 | 如果大脑选了清唱/呼吸/虚拟台灯/微笑手势 | 日志和大脑动作记录只有 `failed/unsupported_*`，不应有伪造的完成 |

已知 v1 **不会**在 UE 里完整表现：

- 14 种大脑情绪只能投影到 6 个预设；如 `好奇` 显示为 `idle`、`担心` 为 `sad`，无强度差异；
- `look/listen/blink/pause` 不会动；`smile/heart/bow/shrug/tilt/yawn` 明确失败；
- `gaze_mode="ignore"` 下眼神不跟随；开启 `face_target` 也只是整身转向，且会被随后手势取消；
- 清唱、呼吸、思考短音、虚拟台灯未接通；
- 没有 VR 运行版连接，只有编辑器 MCP 阶段一。

## 第四步：关闭和复位

- 正常停止桥接：在运行的终端按 `Ctrl+C`。它只停止桥接进程，**不会**替大脑调用 `/api/stop`。要礼貌停止当前输出，先用 `python -m dhbridge stop`。
- 结束大脑：按大脑自己的 `关闭数字人.bat` 或 `run.py --stop`。只关闭浏览器标签不等于停止后台。
- 复位桥接回执日志：先停桥接，再备份/删除 `var/bridge.sqlite3*`。删除后旧动作会按全新动作处理，**可能导致重复执行**；仅在开发测试、确认大脑没有 pending 动作时进行。
- 关闭 UE 的 Play/Simulate；不要再把 8000 或 8765 暴露到公网。

## 已知未验证项

本仓库自动测试通过 `SimBody` 模拟 MCP 客户端侧的线协议；没有在这台机器上安装并运行 UE 编辑器，因此以下必须在你那边人工确认：

- MetaHuman 预设在你本机的实际观感与淡入时长；
- 24000 Hz PCM 经 `execute_python` 的 Base64 大小、MCP 请求体限制与实际播放延迟；
- Windows MediaPlayer 输出与音频设备是否被系统静音；
- 说话、手势并行时的画面；打断后回到情绪；连续多轮稳定性。

如果遇到 MCP 请求体过大错误，把 `speech_chunk_seconds` 从 `0.4` 降到 `0.2`（每块仍是 0.1–1.0 秒、整样本对齐），重启桥接再试；如果连接旧版本 UE（缺少 `invalid_state` 等语义），先升级到身体 0.3.0。没有在这些情况下通过实测前，请把结论记录为“未验证”，不要因为离线演示通过就当成 UE 验收通过。
