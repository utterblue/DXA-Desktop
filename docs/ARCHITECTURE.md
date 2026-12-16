# 架构说明（v2.2.0 · 轻量版 / 全量版）

## 一句话

一个 Python 进程：Tkinter 界面在主线，录音与识别在工作线程，数据在本地 SQLite，
模型与语音识别走 HTTP 调**你配置的在线服务**（也支持本机 Ollama 等兼容实现）。
没有第二个进程，没有服务端，没有数据库服务器。

v2.1.x 与 v2.0.0 的唯一架构差别：**把本地推理运行时（faster-whisper / ctranslate2 /
onnxruntime / numpy / Pillow）移出了默认安装包**，exe 从 113MB 降到 15.6MB；
需要离线识别的人可以打全量版（`DXA_LOCAL_ASR=1`，56.6MB；v2.1.2 起剔掉了只为 VAD 存在的
onnxruntime 和只服务于文件解码的 PyAV），代码路径完全相同，
区别只在有没有把 `faster_whisper` 及其原生库收进包里。识别改用
OpenAI 兼容的 `/audio/transcriptions`；如果运行环境里恰好装了 faster-whisper，
`asr_engine=auto` 会优先用本地模型，行为与从前一致。

```
┌──────────────────────── DXA-Desktop.exe ────────────────────────┐
│  UI 线程（Tkinter）                                             │
│    主窗口 / 对话区 / 提醒页 / 全局快捷键                         │
│        │ post(callback)          ▲ 事件队列（40ms 轮询）          │
│        ▼                         │                              │
│  工作线程                         │                              │
│    录音（sounddevice 回调）        │                              │
│    常驻唤醒（单流 + 能量门控）      │                              │
│    问答（skills → engine → LLM）  │                              │
│    识别（在线 /audio/transcriptions）                             │
│    合成与播放（Edge / SAPI）       │                              │
└───────────┬────────────────────────────────────────────────────┘
            │
   ┌────────▼─────────┐   HTTP    ┌──────────────────────────────┐
   │ core（本地内核）  │ ────────► │ 在线 OpenAI 兼容服务          │
   │ settings / db    │           │ /v1/chat/completions         │
   │ skills / engine  │           │ /v1/audio/transcriptions     │
   │ asr / tts / llm  │           │ （或本机 Ollama 127.0.0.1）   │
   └────────┬─────────┘           └──────────────────────────────┘
            ▼
   %USERPROFILE%\.dxa-desktop\
       settings.json（模型/语音参数，API Key 经 DPAPI 加密）
       client.json（窗口与交互偏好）
       dxa.db（对话 / 提醒 / 备忘 / 自定义技能）
       models\（仅本地 whisper 模式使用）
       selftest.log / selftest-crash.log（--selftest 的诊断输出）
```

## 分层与职责

| 层 | 目录 | 负责 | 不负责 |
|---|---|---|---|
| 界面 | `client/` | 窗口、按钮、状态栏、托盘、录音与播放入口 | 业务判断、数据存取 |
| 数据访问 | `client/local_api.py` | 把界面的“接口调用”翻译成本地函数调用 | 任何 IO 细节 |
| 内核 | `core/` | 配置、SQLite、技能路由、天气与模型/语音调用 | 任何 UI |
| 运行时 | 外部 | Ollama 等模型服务 | 与本程序同生命周期 |

`local_api.py` 是关键设计：它的方法名、返回字段完全沿用 1.6 系列的
`ApiClient`（`ask` / `recognize` / `reminders` / `history` …），因此界面层不需要知道
“后面是不是 HTTP”。这也是这次改造能在一轮里跑通的原因——先让空壳桩跑通所有调用点，
再逐个填实现，而不是边改界面边改数据层。

## 一次问答的完整路径

1. 用户按 `Alt+V` 或点麦克风 → `Recorder` 打开设备、VAD 判定说完 → 得到 WAV。
2. 工作线程调 `LocalApi.recognize()` → `core.asr` 用 faster-whisper 出文字。
3. `_ask()` 把文字写进对话区，抛给工作线程。
4. `core.engine.ask()` 依次尝试：
   - 自定义技能（用户在「自定义技能」里配的问答，命中即答）；
   - 内置技能（时间、日期、设提醒、记备忘、查看待办、查天气）——确定性，不走模型；
     天气由 `core/weather.py` 提供：默认 Open-Meteo（免 Key），设置里可换和风天气；
     按区县经纬度查询，缓存 10 分钟，失败退回旧数据并标注时间，不让大模型编温度；
   - 大模型（system prompt 带当前时间、城市、待办摘要 + 最近 8 轮上下文）。
5. 结果写 `dxa.db`，返回 `text / intent / latency_ms / conversation_id`。
6. 界面显示，`speak()` 取 `/api/v1/voice/stream`（本地实现返回 `local-tts://`）→
   `download()` 触发 `core.tts` 合成 → `AudioPlayer` 播放。

## 打包形态

- **单文件 exe**（`DXA-Desktop.spec`，onefile，无 UPX）：约 117MB，内置 faster-whisper /
  ctranslate2 / onnxruntime / av，语音识别开箱可用。模型权重不进 exe，首次识别下载到
  `%USERPROFILE%\.dxa-desktop\models\base`；也可手工放模型目录以完全离线。
- **`--selftest`**：窗口程序没有 stdout，自检把数据目录、SQLite、语音合成、语音识别、
  大模型服务逐项跑一遍，**每完成一项就写 `selftest.log`**；同时用 `faulthandler`
  把原生库崩溃栈写到 `selftest-crash.log`。打包缺 DLL、模型不完整这类问题，
  一次自检就能定位到具体步骤。
- 签名走 `tools/sign_local.ps1`（自签名证书 + 导入本机「受信任的发布者」），
  `tools/release.py` 打包后会自动调用；只影响本机，分发到别人电脑仍需 CA 证书。

## 配置分两个文件，同一个目录

| 文件 | 位置 | 存什么 | 谁写 |
|---|---|---|---|
| `settings.json` | `%USERPROFILE%\.dxa-desktop\` | 模型地址/模型名/Key、识别与合成参数、称呼与城市 | 设置页「模型 / 语音 / 界面」 |
| `client.json` | `%USERPROFILE%\.dxa-desktop\` | 窗口置顶、音量、快捷键、免打扰、唤醒开关、音乐目录 | 主窗口与设置页 |

引擎参数放 `core.settings`，界面偏好放 `client.store`——这样换模型不需要动窗口状态，
换窗口状态也不用重载模型实例。两个文件都在数据目录下，删掉 `.dxa-desktop` 就等于恢复出厂。

`client.json` 读取时只认当前定义的键，1.6 系列留下的 `server` / `token` / `accounts`
会被直接丢弃；若新位置还没有该文件，会从旧的 `%USERPROFILE%\.dxa\client.json`
迁移一次界面偏好，然后只写新位置。

## 线程与卡死防护

- Tkinter 只在主线程操作；工作线程一律 `post(callback)` 投递，队列每 40ms 排空一次。
- `except ... as exc` 块结束时 `exc` 会被删除，延迟回调里再引用会抛 `NameError` 并被队列吞掉
  （1.6 系列早期版本里“点了没反应”就是这么来的）。现在错误先复制成局部变量再投递，队列回调异常会打印
  traceback 并把状态栏改成可读提示。
- 推理、识别、合成都在工作线程，主线程不阻塞，界面不会假死。

## 麦克风策略

- 唤醒用**常驻单流**（`audio.WakeListener`）：一次打开，连续切 3 秒块，累计打开次数长期为 1。
- **能量门控**（`audio.EnergyGate`）按环境底噪自适应设阈值，稳态噪声与静音不送识别。
- 锁屏 / 安全桌面 / 设备长时间无数据时主动释放麦克风，恢复后自动重开。

## 数据模型

```sql
messages(id, conversation_id, role, content, intent, latency_ms, status, created_at)
reminders(id, text, kind, due_at, status, created_at)
memos(id, content, done, created_at, done_at)
skills(id, question, answer, enabled, created_at)
```

单用户、无权限表：`users` / `sessions` / `user_device_acl` 在单机场景里没有意义，
删掉后建表逻辑从 380 行降到约 40 行。

## 刻意不做的事

- **不做内置推理引擎**：打包 llama.cpp 会让 exe 膨胀 300MB 以上，还要处理 CUDA 与显存不足；
  交给用户自己的 Ollama，换模型只要改一个名字。
- **不做账号体系**：本机只有一个使用者，“我是谁”由 Windows 账户回答。
- **不做设备控制**：Home Assistant 那一半（实体同步、ACL 分配、局域网指令）整体移除，
  这也是本次精简中删掉代码最多的部分。
