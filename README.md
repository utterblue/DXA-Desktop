# DXA Desktop · 单机语音助手

DXA Desktop 是一个**跑在你自己电脑上**的桌面语音助手：双击一个 exe，点麦克风或按 `Alt+V` 说话，
它把话转成文字、想清楚、再读给你听。大模型、语音识别、语音合成、提醒与历史**全部在本机完成**，
不需要 NAS、不需要账号、断网也能开口（合成走本地 SAPI 时）。

> 当前版本 **v2.0.0**｜一个 exe｜无服务端｜无 Home Assistant

这个仓库是从 C/S 架构的 DXA 1.6 系列**分叉**出来的独立项目，两者互不影响：
1.6 系列继续跑在 NAS 上，本仓库专注单机形态。

## 与 1.6 系列的区别

| | 1.6 系列（C/S） | 本仓库（单机） |
|---|---|---|
| 部署 | Windows 客户端 + NAS Docker 服务端 | 只有一个 exe |
| 账号 | 多用户、手机验证码、设备授权 | 无账号，本机即用户 |
| 大模型 | 服务端转发云端 API | 直连本机 Ollama / 任意 OpenAI 兼容服务 |
| 语音识别 | 服务端调云接口 | faster-whisper 本地推理 |
| 语音合成 | 服务端 Edge TTS | Edge TTS，断网回落 Windows SAPI |
| 设备控制 | Home Assistant 实体同步与控制 | 已移除 |
| Web 控制台 | 有 | 已移除 |
| 数据 | 服务端 SQLite（多用户） | `%USERPROFILE%\.dxa-desktop\dxa.db` |

## 快速开始

1. **装一个模型运行时**（推荐 Ollama，Windows 安装包一路下一步）：

   ```bash
   ollama pull qwen2.5:3b     # 内存 8G 选 3b，16G 以上可以 7b
   ```

2. **启动程序**：解压发布包，双击 `DXA-Desktop.exe`。

3. **配置模型**：菜单「设置 → 模型」，地址默认 `http://127.0.0.1:11434/v1`，
   模型名填 `qwen2.5:3b`，点「测试连接」能看到模型列表即可（双击列表里的名字可直接填入）。

4. **说话**：点麦克风、按 `Alt+V`，或直接打字回车。

设置就三页，全部写在本机，改完立刻生效：

| 页 | 内容 |
|---|---|
| 模型 | 服务地址、模型名、API Key（DPAPI 加密）、温度、回复上限、超时、测试连接 |
| 语音 | 识别模型与设备、播报引擎与音色（可试听）、唤醒开关与唤醒词、麦克风自检 |
| 界面 | 称呼、城市、播报音量、置顶、快捷键、免打扰、音乐目录、打开数据目录 |

第一次运行不需要登录，也不会弹「登录过期」。如果你从 1.6 系列升级过来，
旧的 `%USERPROFILE%\.dxa\client.json` 里只把界面偏好搬进
`%USERPROFILE%\.dxa-desktop\client.json`，服务端地址与令牌直接丢弃。
所有数据（配置、SQLite、模型缓存、自检日志）都在 `.dxa-desktop` 一个目录里，
删掉它等于恢复出厂。

### 语音识别

发布版 exe **已内置** faster-whisper（含 ctranslate2 运行时），装完就能语音输入，
不需要再 pip 装任何东西。首次识别会把 `base` 模型（约 150MB）下到
`%USERPROFILE%\.dxa-desktop\models`，之后离线可用；下载默认走 `hf-mirror.com`
镜像，官方源在国内基本连不上（想换回官方就设环境变量 `HF_ENDPOINT`）。

想换模型或完全离线，把模型文件放到同名目录即可，程序会优先用本地副本：

```
%USERPROFILE%\.dxa-desktop\models\
  base\
    config.json
    model.bin
    tokenizer.json
    vocabulary.txt
```

设置里可切 `tiny / base / small / medium`，CPU 上 `base` 已经够用。
源码运行（未装 faster-whisper）时语音输入不可用，会提示装依赖，文字聊天不受影响：

```bash
pip install faster-whisper
```

## 目录结构

```
client/           界面与声音（Tkinter、录音、唤醒、托盘、快捷键）
  dxa_client.py     主窗口与流程编排
  local_api.py      本地数据层：方法名与旧 HTTP 客户端一致
  audio.py          录音、常驻唤醒单流、能量门控、播放
  dialogs.py        设置、提醒、技能、历史等对话框
core/             本机内核（无界面，可单独测试）
  settings.py       配置（JSON，API Key 走 DPAPI 加密）
  db.py             SQLite：对话、提醒、备忘、自定义技能
  llm.py            OpenAI 兼容客户端（Ollama / LM Studio / vLLM）
  asr.py            faster-whisper 本地识别
  tts.py            Edge TTS + Windows SAPI
  skills.py         确定性技能：时间、提醒、备忘
  engine.py         编排：技能优先，其次大模型
  regions.py        省市县数据（用于城市选择）
tests/            回归测试（无需麦克风与网络）
tools/            打包、签名、版本校验、发布脚本
docs/             架构说明与变更记录
```

## 隐私

- 对话内容、提醒、备忘只写在本机 `%USERPROFILE%\.dxa-desktop\dxa.db`。
- 模型请求发往你在设置里填的地址，默认是本机 `127.0.0.1`，不经过任何第三方中转。
- API Key（如果填了）用 Windows DPAPI 加密后落盘，拷到别的机器解不开。
- 语音合成默认用 Edge 在线语音，会把**待朗读的文字**发给微软；不愿外发就在设置里切 `sapi`，完全离线。
- 唤醒检测在本地完成，音频不出本机；静音片段不会上传，也不会缓存。

## 开发

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r client/requirements.txt faster-whisper pyinstaller
.venv\Scripts\python client/dxa_client.py            # 直接跑源码
.venv\Scripts\python -m pytest tests -q             # 35 项回归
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
所以即使某项让进程崩掉，日志也会停在崩溃点之前。若要排查原生库崩溃，
同目录下的 `selftest-crash.log` 会记录 faulthandler 抓到的 C 层栈。

自检的最后一项要连真模型，没装 Ollama 时会记“跳过”。想确认**整条语音链路**
（说话 → 识别 → 模型 → 播报 → 落库）是通的，可以跑这个——它自己起一个只会回固定一句话的
本地假模型服务，不依赖任何外部运行时：

```bash
.venv\Scripts\python tools/e2e_voice.py            # --text "你想测的话"，--keep 留现场
```

## 路线图

- [ ] 天气与路况（需要确定数据源与 Key 策略）
- [ ] 本地唤醒词模型（openwakeword / sherpa-onnx）替代“整段识别再判断”
- [ ] 流式播报（当前是整段合成后播放）
- [ ] 声音克隆 / 多音色切换
- [ ] 模型首次运行自动检测与引导

## 许可与免责

见 `LICENSE` 与 `DISCLAIMER.md`。语音识别与合成效果取决于本机硬件与你选择的模型，
本项目不对模型输出内容的准确性作任何担保。
