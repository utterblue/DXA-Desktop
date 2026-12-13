# DXA Desktop · 轻量桌面语音助手

DXA Desktop 是一个**跑在你自己电脑上**的桌面语音助手：双击一个 exe，点麦克风或按 `Alt+V` 说话，
它把话转成文字、交给大模型想清楚、再读给你听。提醒、备忘、对话历史全部落本机 SQLite，
不需要账号、不需要 NAS、不需要服务端。

> 当前版本 **v2.1.2**｜轻量版 exe **15.6MB**、全量版 **56.6MB**｜无服务端｜无账号

这个仓库是从 C/S 架构的 DXA 1.6 系列**分叉**出来的独立项目，两者互不影响：
1.6 系列继续跑在 NAS 上，本仓库专注单机形态。

## 这一版最重要的变化：从 113MB 瘦到 15MB

v2.0.0 把 faster-whisper（ctranslate2 + onnxruntime + tokenizers）打进 exe，换来「离线也能识别」，
代价是单文件 113MB。v2.1.0 改成**在线识别 + 在线模型**，把整套本地推理运行时移出安装包：

| 组成 | v2.0.0 | v2.1.0 |
|---|---|---|
| 体积 | 113 MB | **15 MB** |
| 语音识别 | 内置 faster-whisper，首次下 150MB 模型 | 在线 `/audio/transcriptions`（你填的服务） |
| 大模型 | 推荐本机 Ollama（再下 2GB 模型） | 推荐在线 OpenAI 兼容 API，填 Key 即用 |
| 托盘 | pystray + Pillow | 关闭窗口 = 最小化到任务栏 |
| 语音合成 | Edge 在线 + SAPI 离线回落 | 同左，未变 |

省下来的主要就是这些：ctranslate2 62MB、onnxruntime 54MB、numpy 34MB、Pillow 16MB（磁盘占用，
压缩进 exe 后约 98MB）。

## 与 1.6 系列的区别

| | 1.6 系列（C/S） | 本仓库（单机） |
|---|---|---|
| 部署 | Windows 客户端 + NAS Docker 服务端 | 只有一个 exe |
| 账号 | 多用户、手机验证码、设备授权 | 无账号，本机即用户 |
| 大模型 | 服务端转发云端 API | 客户端直连任意 OpenAI 兼容服务（在线或本机） |
| 语音识别 | 服务端调云接口 | 客户端调你配置的在线识别接口 |
| 语音合成 | 服务端 Edge TTS | Edge TTS，断网回落 Windows SAPI |
| 设备控制 | Home Assistant 实体同步与控制 | 已移除 |
| Web 控制台 | 有 | 已移除 |
| 数据 | 服务端 SQLite（多用户） | `%USERPROFILE%\.dxa-desktop\dxa.db` |

## 快速开始

1. **准备一个兼容 OpenAI 的服务**（任选其一）：

   | 服务 | 地址填写 | 模型名示例 |
   |---|---|---|
   | DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
   | 硅基流动 | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-7B-Instruct` |
   | 阿里云百炼 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
   | 本机 Ollama | `http://127.0.0.1:11434/v1` | `qwen2.5:3b`（需自己 `ollama pull`） |

2. **启动程序**：解压发布包，双击 `DXA-Desktop.exe`。

3. **配置模型**：右上「更多 ▾ → 设置 → 模型」，填服务地址、模型名、API Key，
   点「测试连接」能看到模型列表即可（双击列表里的名字直接填入）。

4. **配置语音识别**：「设置 → 语音」，识别方式选 `auto`，
   在线识别地址留空表示**跟大模型用同一个服务**（多数服务同一个 Key 就同时支持对话与识别）；
   如果你的服务不做识别，就单独填一个支持 `/audio/transcriptions` 的地址。

5. **说话**：点麦克风、按 `Alt+V`，或直接打字回车。

设置就三页，全部写在本机，改完立刻生效：

| 页 | 内容 |
|---|---|
| 模型 | 服务地址、模型名、API Key（DPAPI 加密）、温度、回复上限、超时、测试连接 |
| 语音 | 识别方式（auto/online/local/off）、在线识别地址与模型、播报引擎与音色（可试听）、唤醒开关与唤醒词、麦克风自检 |
| 界面 | 称呼、城市、播报音量、置顶、快捷键、免打扰、音乐目录、打开数据目录 |

第一次运行不需要登录，也不会弹「登录过期」。如果你从 1.6 系列升级过来，
旧的 `%USERPROFILE%\.dxa\client.json` 里只把界面偏好搬进
`%USERPROFILE%\.dxa-desktop\client.json`，服务端地址与令牌直接丢弃。
所有数据（配置、SQLite、自检日志）都在 `.dxa-desktop` 一个目录里，删掉它等于恢复出厂。

窗口可以拖到 **360×300** 那么小：变窄时会自动收起建议词、停止/重播按钮、城市与模型名，
输入框和发送键始终在。下次启动会记住上次的窗口大小。

## 语音识别

两种发行包，功能相同，只差「本地识别要不要内置」：

| 包 | exe | 语音识别 |
|---|---|---|
| 轻量版（默认） | 15 MB | 只走在线 `/audio/transcriptions` |
| 全量版 | 56.6 MB | 内置 faster-whisper，离线可用（v2.1.2 起：只留 ctranslate2 + tokenizers，剔掉 onnxruntime/av） |

全量版在「设置 → 语音」里会显示本机识别的状态（`本机识别就绪：faster-whisper · base · cpu，模型 141 MB`），
右边有「下载/检查模型」按钮：模型没下时点它会当场下载（约 150 MB，走 hf-mirror），
已经下好就是加载一遍确认能用。状态行、按钮都在轻量版里同样存在，只是会写明“这个 exe 没内置”。

```bash
# 打一个「全量版」exe，把本地识别打包进去（56.6MB，与轻量版并存不覆盖）
set DXA_LOCAL_ASR=1
.venv\Scripts\python -m PyInstaller --clean --noconfirm --distpath dist-full --workpath build-full DXA-Desktop.spec
```

识别方式是 `auto` 时：装了本地 whisper 就优先本地（不上传），没装就走在线。
在线识别地址留空表示跟大模型用同一个服务；如果你的服务只做对话（`/audio/transcriptions` 返回 404），
自检会如实记「跳过」并说明原因——那就用全量版的本地识别。

## 目录结构

```
client/           界面与声音（Tkinter、录音、唤醒、快捷键）
  dxa_client.py     主窗口与流程编排
  local_api.py      本地数据层：方法名与旧 HTTP 客户端一致
  audio.py          录音、常驻唤醒单流、能量门控、播放
  dialogs.py        设置、提醒、技能、历史等对话框
  selftest.py       exe 自检（--selftest）
core/             本机内核（无界面，可单独测试）
  settings.py       配置（JSON，API Key 走 DPAPI 加密）
  db.py             SQLite：对话、提醒、备忘、自定义技能
  llm.py            OpenAI 兼容客户端（在线 API / Ollama / LM Studio / vLLM）
  asr.py            语音识别：在线接口 + 可选本地 faster-whisper
  tts.py            Edge TTS + Windows SAPI
  skills.py         确定性技能：时间、提醒、闹钟、倒计时、备忘
  engine.py         编排：技能优先，其次大模型
  regions.py        省市县数据（用于城市选择）
tests/            回归测试（无需麦克风与网络）
tools/            打包、签名、版本校验、发布脚本、语音链路实测
docs/             架构说明与变更记录
```

## 隐私

- 对话内容、提醒、备忘只写在本机 `%USERPROFILE%\.dxa-desktop\dxa.db`。
- **录音会上传**到你填的在线识别地址（用 `local` 模式则不上传）。
- 模型请求发往你在设置里填的地址，不经过任何第三方中转。
- API Key 用 Windows DPAPI 加密后落盘，拷到别的机器解不开。
- 语音合成默认用 Edge 在线语音，会把**待朗读的文字**发给微软；不愿外发就在设置里切 `sapi`，完全离线。
- 唤醒检测在本地完成（能量门控），静音片段不会上传。

## 开发

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r client/requirements.txt pyinstaller
.venv\Scripts\python client/dxa_client.py            # 直接跑源码
.venv\Scripts\python -m pytest tests -q             # 37 项回归
.venv\Scripts\python tools/check_version.py         # 版本号一致性
```

打包与签名：

```bash
.venv\Scripts\python -m PyInstaller --clean --noconfirm DXA-Desktop.spec
powershell -ExecutionPolicy Bypass -File tools\sign_local.ps1     # 自签名，消除 SmartScreen
```

一键发布（打包 → 签名 → 生成 zip → 提交打标签 → GitHub Release）：

```bash
.venv\Scripts\python tools/release.py              # --no-sign 跳过签名，--skip-build 复用现有 exe
```

## 排查

窗口程序没有控制台，出问题先跑自检，结果写在 `%USERPROFILE%\.dxa-desktop\selftest.log`：

```bash
DXA-Desktop.exe --selftest
```

自检逐项检查数据目录、SQLite、语音合成、语音识别、大模型服务，每跑完一项就落盘，
所以即使某项让进程崩掉，日志也会停在崩溃点之前。没配模型或识别时，这两项记「跳过」，
不影响文字聊天。

想确认**整条语音链路**（说话 → 识别 → 模型 → 播报 → 落库）是通的，可以跑这个——
它自己起一个只会回固定一句话的本地假模型服务，不依赖任何外部运行时：

```bash
.venv\Scripts\python tools/e2e_voice.py            # --text "你想测的话"，--keep 留现场
```

## 路线图

- [ ] 天气与路况（需要确定数据源与 Key 策略）
- [ ] 本地唤醒词模型（openwakeword / sherpa-onnx）替代“能量门控 + 整段识别”
- [ ] 流式播报（当前是整段合成后播放）
- [ ] 声音克隆 / 多音色切换

## 许可与免责

见 `LICENSE` 与 `DISCLAIMER.md`。语音识别与合成效果取决于你选择的服务与你填的模型，
本项目不对模型输出内容的准确性作任何担保。
