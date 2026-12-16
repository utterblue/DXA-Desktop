"""打包后的自检：在没有控制台的情况下也能确认“这个 exe 到底能不能用”。

用法：DXA-Desktop.exe --selftest
结果写入 `%USERPROFILE%\\.dxa-desktop\\selftest.log`，退出码 0 = 全部通过。

设计成独立模块，是因为 `console=False` 的窗口程序没有 stdout：用户看不到任何报错，
只能凭“点了没反应”猜。自检把模型、识别、合成、数据库逐项跑一遍并**逐步落盘**，
这样即使某一项让进程直接崩掉（原生库段错误），日志也停在那一步之前，能直接定位。
"""
from __future__ import annotations

import platform
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

import faulthandler

BASE_DIR = Path(__file__).resolve().parent
for _path in (BASE_DIR.parent, BASE_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

_CRASH_FILE = None


class _Log:
    """边跑边写：原生库崩溃时也能保住已经跑过的结论。"""

    def __init__(self, path: Path):
        self.path = path
        self.lines: list[str] = []
        self.passed = 0
        self.skipped = 0

    def emit(self, text: str = "") -> None:
        self.lines.append(text)
        try:
            self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        except OSError:
            pass
        if sys.stdout is not None:  # 窗口程序下 stdout 为 None
            try:
                print(text, flush=True)
            except Exception:  # noqa: BLE001
                pass

    def probe(self, name: str, func, optional: bool = False) -> bool:
        """optional=True 的项失败只记“跳过”，不影响整体退出码。

        典型是模型服务：程序本身没问题，只是 Ollama 没启动，不该让用户以为坏了。
        """
        self.emit(f"→ {name} …")
        started = time.perf_counter()
        try:
            detail = func() or ""
        except Exception as exc:  # noqa: BLE001 - 自检要吞掉所有异常并记录
            if optional:
                self.skipped += 1
                self.emit(f"[跳过] {name}：{type(exc).__name__}: {exc}")
                return True
            self.emit(f"[失败] {name}：{type(exc).__name__}: {exc}")
            return False
        cost = time.perf_counter() - started
        self.passed += 1
        self.emit(f"[通过] {name}：{detail}" + (f"（{cost:.1f}s）" if cost > 0.3 else ""))
        return True


def run() -> int:
    from core.settings import Settings, data_dir

    settings = Settings()
    log = _Log(Path(data_dir()) / "selftest.log")
    _enable_faulthandler(Path(data_dir()) / "selftest-crash.log")
    log.emit(f"DXA Desktop 自检 · {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    log.emit(f"exe 内运行：{getattr(sys, 'frozen', False)}｜Python {platform.python_version()}")
    log.emit(f"数据目录：{data_dir()}")
    log.emit(f"模型地址：{settings.get('llm_base')}｜模型：{settings.get('llm_model')}")
    model_size = str(settings.get("asr_model_size") or "base")
    local_mb = 0.0
    try:
        from core.asr import Recognizer
        from core.settings import models_dir
        probe_local = Recognizer(model_size=model_size, models_dir=models_dir())
        local_ready = probe_local.available
        local_mb = probe_local.model_size_mb if probe_local.model_present else 0.0
    except Exception:  # noqa: BLE001 - 仅用于打印，不影响后续自检
        local_ready = False
    if local_ready:
        local_note = f"已内置，权重{'%.0f MB' % local_mb if local_mb else '未下载（首次识别会下载）'}"
    elif local_mb:
        local_note = f"未内置；数据目录里另有 {local_mb:.0f} MB 权重，换全量版即可用"
    else:
        local_note = "未内置"
    log.emit(f"语音识别：{settings.get('asr_engine')}｜本地模型 {model_size}（{local_note}）"
             f"｜在线地址：{settings.get('asr_base') or '（跟随大模型）'}")
    try:
        import dpi
        log.emit(f"界面：{dpi.describe()}")
    except Exception as exc:  # noqa: BLE001 - 只用于排查显示问题，不影响自检结论
        log.emit(f"界面：DPI 探测失败（{type(exc).__name__}: {exc}）")
    log.emit("")

    log.probe("数据目录可写", lambda: _write_probe(Path(data_dir())))
    log.probe("SQLite 数据层", _probe_db)
    tts_ok = log.probe("语音合成（SAPI）", _probe_tts)

    def player_probe() -> str:
        """确认 MP3 是本地解码的：缺 miniaudio 会退回 DirectShow，任务栏可能弹 LAV 图标。"""
        import audio
        frame = bytes.fromhex("fffb9000") + b"\x00" * 413  # 一帧静音 MPEG1 Layer3
        wav = audio._decode_to_wav(frame, "audio/mpeg", 70)
        if not wav or wav[:4] != b"RIFF":
            raise RuntimeError(
                "包内没有 miniaudio：MP3 会退回 DirectShow 播放，系统托盘可能出现 LAV 图标")
        parsed = audio.parse_wav_pcm16(wav)
        if not parsed or not parsed[0]:
            raise RuntimeError("MP3 解码结果为空")
        return f"miniaudio 解码 MP3 → WAV 正常（{len(parsed[0]) // 2} 个采样）"

    log.probe("音频播放解码", player_probe, optional=True)

    def local_asr_probe() -> str:
        from core.asr import Recognizer
        from core.settings import models_dir
        from core.tts import Speaker
        recognizer = Recognizer(
            model_size=model_size,
            language=str(settings.get("asr_language")),
            device=str(settings.get("asr_device")),
            models_dir=models_dir(),
        )
        if not recognizer.available:
            raise RuntimeError("这个 exe 没内置 faster-whisper（轻量版），本地识别不可用")
        data, _mime = Speaker("sapi", "").synthesize("现在几点了？")
        text = recognizer.transcribe(data)
        if not text:
            raise RuntimeError("识别结果为空（模型可能没下载完整）")
        return f"{recognizer.label} → {text!r}"

    log.probe("语音识别（本地 faster-whisper）", local_asr_probe, optional=True)

    def online_asr_probe() -> str:
        from core.asr import OnlineRecognizer
        from core.tts import Speaker
        base = str(settings.get("asr_base") or "").strip() or str(settings.get("llm_base") or "")
        if not base:
            raise RuntimeError("没有填在线识别地址")
        recognizer = OnlineRecognizer(
            base=base, model=str(settings.get("asr_model") or "whisper-1"),
            api_key=settings.llm_key, language=str(settings.get("asr_language")))
        data, _mime = Speaker("sapi", "").synthesize("现在几点了？")
        text = recognizer.transcribe(data)
        if not text:
            raise RuntimeError("识别结果为空（可能是模型名不对或音频被拒）")
        return f"{recognizer.label} → {text!r}"

    log.probe("语音识别（在线 /audio/transcriptions）", online_asr_probe, optional=True)

    def llm_probe() -> str:
        from core.llm import LLMClient, LLMError
        client = LLMClient(str(settings.get("llm_base")), str(settings.get("llm_model")),
                           settings.llm_key, timeout=15)
        try:
            names = client.models()
        except LLMError as exc:
            raise RuntimeError(f"{exc.message} {exc.hint}".strip()) from exc
        if not names:
            raise RuntimeError("服务可达但没有已下载的模型")
        hit = "已就绪" if str(settings.get("llm_model")) in names else "不在列表里"
        return f"{len(names)} 个可用模型，{settings.get('llm_model')} {hit}"

    log.probe("大模型服务", llm_probe, optional=True)

    def weather_probe() -> str:
        from core import weather
        report = weather.get_weather(settings, days=1, timeout=5, use_cache=False)
        return weather.brief(report)

    log.probe("天气数据源", weather_probe, optional=True)

    total = 7
    log.emit("")
    tail = f"合计 {log.passed}/{total} 项通过"
    if log.skipped:
        tail += f"，{log.skipped} 项跳过"
    log.emit(tail)
    if log.skipped:
        log.emit("提示：大模型/语音识别/天气跳过，通常是没填服务地址、没选城市或网络不通；"
                 "文字聊天不依赖这些项。")
    if not tts_ok:
        log.emit("提示：语音合成失败时请检查 PowerShell 是否可用（SAPI 依赖它）。")
    return 0 if log.passed >= total - log.skipped else 2


def _enable_faulthandler(path: Path):
    """原生库段错误不会走 Python 异常，只有 faulthandler 能把栈留下来。"""
    global _CRASH_FILE
    try:
        _CRASH_FILE = open(path, "a", encoding="utf-8")  # noqa: SIM115 - 需要常驻
        faulthandler.enable(file=_CRASH_FILE, all_threads=True)
        _CRASH_FILE.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} ===\n")
        _CRASH_FILE.flush()
    except Exception:  # noqa: BLE001
        pass


def _write_probe(path: Path) -> str:
    probe = path / "selftest.tmp"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink(missing_ok=True)
    return str(path)


def _probe_db() -> str:
    from core.db import Store
    store = Store()
    try:
        stats = store.stats()
        return "、".join(f"{key} {value}" for key, value in stats.items()) or "空库"
    finally:
        store.close()


def _probe_tts() -> str:
    from core.tts import Speaker
    data, mime = Speaker("sapi", "").synthesize("自检，请说一句话。")
    return f"合成本地语音 {len(data) / 1024:.0f} KB（{mime}）"


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception:  # noqa: BLE001 - 自检自身崩溃也要留痕
        traceback.print_exc()
        sys.exit(3)
