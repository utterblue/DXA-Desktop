"""本地语音识别：faster-whisper（CTranslate2 后端），CPU 上就能跑 base/small。

faster-whisper 属于可选依赖：没装时 available 为 False，界面会提示“仅文字模式”，
不会像原来那样整块功能崩掉。模型首次使用才加载，避免拖慢启动。
"""
from __future__ import annotations

import importlib.util
import io
import struct
import sys
import threading
import types
import wave
from pathlib import Path
from typing import Optional


class ASRError(RuntimeError):
    pass


def install_av_shim() -> bool:
    """给 faster-whisper 补一个 `av` 空壳，避免把整个 PyAV 打进包里。

    faster_whisper.audio 顶层就 `import av`，但那只是给 decode_audio（喂文件路径）
    用的；我们喂的是已经解好的 numpy 数组，解码路径永远走不到。PyAV 会拖进
    ffmpeg 的全套编解码器（x265/avcodec/avfilter…约 75MB），纯属白背。
    返回 True 表示装的是空壳（说明包被裁过）。
    """
    if "av" in sys.modules:
        return False
    try:
        found = importlib.util.find_spec("av") is not None
    except Exception:  # noqa: BLE001 - frozen 环境里缺包时 find_spec 也可能抛
        found = False
    if found:
        return False
    module = types.ModuleType("av")
    module.__doc__ = "shim：只满足 faster-whisper 的 import，不做音频解码"
    sys.modules["av"] = module
    return True


def wav_duration(data: bytes) -> float:
    """读 WAV 头算时长，失败返回 0。"""
    try:
        with wave.open(io.BytesIO(data)) as handle:
            rate = handle.getframerate() or 16000
            return handle.getnframes() / float(rate)
    except Exception:  # noqa: BLE001
        return 0.0


def pcm_to_wav(pcm: bytes, rate: int = 16000, channels: int = 1) -> bytes:
    """客户端送来的可能是裸 PCM，统一封成 WAV 再交给识别器。"""
    if pcm[:4] == b"RIFF":
        return pcm
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def wav_to_array(data: bytes, sample_rate: int = 16000):
    """WAV / 裸 PCM → 16k 单声道 float32 数组。

    刻意不走 faster-whisper 自带的 PyAV 解码：我们的输入永远是自己录的 16 位单声道
    WAV，用标准库 wave 就够；这样少一条“PyAV 版本与 faster-whisper 不匹配”的故障链
    （av 19 的 open() 不再接受 metadata_errors，decode_audio 会直接报错）。
    """
    import numpy as np

    if data[:4] != b"RIFF":
        pcm, rate, channels = data, sample_rate, 1
    else:
        with wave.open(io.BytesIO(data)) as handle:
            rate = handle.getframerate() or sample_rate
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            pcm = handle.readframes(handle.getnframes())
        if width != 2:
            raise ASRError(f"只支持 16 位 PCM，收到 {width * 8} 位音频")
    if not pcm:
        return np.zeros(0, dtype=np.float32)
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if rate != sample_rate and len(samples):
        # 线性插值足够：录音基本都是 16k/44.1k/48k，避免为这一件事引入 scipy
        target = max(1, int(round(len(samples) * sample_rate / rate)))
        samples = np.interp(np.linspace(0, len(samples) - 1, target),
                            np.arange(len(samples)), samples).astype(np.float32)
    return samples


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


# 识别提示词：要求简体中文 + 列出本应用的高频指令词（减少同音字误识）
ASR_INITIAL_PROMPT = "以下是普通话内容，请用简体中文转写。"
ASR_HOTWORDS = (
    "小爱同学 提醒我 设个提醒 定闹钟 倒计时 备忘录 记一下 我的提醒 我的备忘 "
    "现在几点 今天几号 星期几 播放音乐 下一首 音量 打开设置 免打扰"
)


def _normalize_rms(samples, target: float = 0.08, max_gain: float = 6.0):
    """录音整体偏小时拉回正常音量。

    笔记本内置麦/远场经常录出 RMS 只有 0.01~0.03 的闷声，whisper 的 log-mel
    对这种低电平很敏感，会明显吞字；这里只在偏小时线性放大，并保证峰值不削波。
    静音不处理（防止把底噪放大成“听到人声”）。
    """
    import numpy as np

    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    if peak <= 1e-4:
        return samples
    rms = float(np.sqrt(np.mean(np.square(samples))))
    if rms <= 1e-4 or rms >= target:
        return samples
    gain = min(max_gain, target / rms, 0.98 / peak)
    if gain <= 1.15:
        return samples
    return (samples * gain).astype(np.float32)


def _use_mirror_if_needed() -> None:
    """首次识别要下载模型，huggingface.co 在国内基本连不上，默认走镜像。

    已经手工设了 HF_ENDPOINT 就不动，尊重用户选择（想换回来可设成官方地址）。
    """
    import os

    if not os.environ.get("HF_ENDPOINT"):
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"


class Recognizer:
    def __init__(self, model_size: str = "base", language: str = "zh",
                 device: str = "auto", models_dir: Optional[Path] = None):
        self.model_size = model_size or "base"
        self.language = language or "zh"
        self.device = device or "auto"
        self.models_dir = Path(models_dir) if models_dir else None
        self._model = None
        self._lock = threading.Lock()
        self._label = ""

    @property
    def available(self) -> bool:
        return _has_module("faster_whisper")

    @property
    def label(self) -> str:
        return self._label or f"faster-whisper · {self.model_size}"

    def _devices(self) -> list[str]:
        if self.device == "cpu":
            return ["cpu"]
        if self.device == "cuda":
            return ["cuda", "cpu"]
        return ["cpu", "cuda"]  # auto：先 CPU，失败再试 GPU

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        if not self.available:
            raise ASRError(
                "本机没有 faster-whisper：轻量版 exe 不内置它，请改用全量版；"
                "源码环境可 pip install faster-whisper 后再选 local。")
        with self._lock:
            if self._model is not None:
                return self._model
            install_av_shim()  # 必须在 import faster_whisper 之前
            from faster_whisper import WhisperModel  # 延迟导入，启动更快

            errors: list[str] = []
            for device in self._devices():
                try:
                    compute = "int8" if device == "cpu" else "float16"
                    kwargs = {"device": device, "compute_type": compute}
                    ref = self._model_ref()
                    if self.models_dir and ref == self.model_size:
                        kwargs["download_root"] = str(self.models_dir)
                        _use_mirror_if_needed()
                    self._model = WhisperModel(ref, **kwargs)
                    self._label = f"faster-whisper · {self.model_size} · {device}"
                    return self._model
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{device}: {str(exc)[:80]}")
            raise ASRError("加载识别模型失败：" + "；".join(errors))

    def _model_ref(self) -> str:
        """数据目录下有同名模型就直接用，省掉联网下载（离线机器可手工放进去）。

        目录结构：%USERPROFILE%\\.dxa-desktop\\models\\base\\{config.json, model.bin,
        tokenizer.json, vocabulary.txt}
        """
        if self.model_present:
            return str(self.models_dir / self.model_size)
        return self.model_size

    @property
    def model_dir(self) -> Optional[Path]:
        return self.models_dir / self.model_size if self.models_dir else None

    @property
    def model_present(self) -> bool:
        """模型权重是否已在本机（只查文件，不加载，界面可以随便问）。"""
        folder = self.model_dir
        if not folder:
            return False
        return (folder / "model.bin").exists() and (folder / "config.json").exists()

    @property
    def model_size_mb(self) -> float:
        folder = self.model_dir
        if not folder or not self.model_present:
            return 0.0
        total = sum(item.stat().st_size for item in folder.glob("*") if item.is_file())
        return total / 1048576

    def prepare(self) -> str:
        """加载模型；本机没有就当场下载。给设置页的「下载/检查模型」按钮用。"""
        self._ensure_model()
        size = self.model_size_mb
        return f"{self.label}，模型 {size:.0f} MB" if size else self.label

    def transcribe(self, audio: bytes, sample_rate: int = 16000) -> str:
        """接受 WAV 或裸 PCM，返回识别文本（可能为空）。"""
        if not audio:
            return ""
        model = self._ensure_model()
        samples = wav_to_array(audio, sample_rate)
        if samples.size == 0:
            return ""
        samples = _normalize_rms(samples)
        try:
            # 识别准确率的几个开关：
            # - beam_size=5：原来贪心解码(1)快一点但错字明显更多，5 是 whisper 默认宽度；
            # - hotwords + initial_prompt：把本应用高频指令词喂进提示，压同音误识，
            #   同时要求输出简体中文（whisper 中文默认可能吐繁体）；
            # - condition_on_previous_text=False：每段都是独立短指令，别让上一段
            #   的幻觉/错词往下传染；
            # - without_timestamps=True：不需要时间戳，解码更稳更快。
            segments, _info = model.transcribe(
                samples, language=self.language, beam_size=5, vad_filter=False,
                condition_on_previous_text=False, without_timestamps=True,
                initial_prompt=ASR_INITIAL_PROMPT, hotwords=ASR_HOTWORDS)
            parts = []
            for segment in segments:
                if getattr(segment, "no_speech_prob", 0.0) > 0.6:
                    continue
                parts.append(segment.text)
            return "".join(parts).strip()
        except Exception as exc:  # noqa: BLE001
            raise ASRError(f"识别失败：{str(exc)[:160]}") from exc


def rms_of(pcm: bytes) -> float:
    """给唤醒/音量指示用的小工具，避免为了算个能量去装 numpy。"""
    if not pcm:
        return 0.0
    count = len(pcm) // 2
    if not count:
        return 0.0
    values = struct.unpack("<%dh" % count, pcm[:count * 2])
    total = sum(value * value for value in values)
    return (total / count) ** 0.5


class OnlineRecognizer:
    """在线语音识别：任何兼容 OpenAI `/audio/transcriptions` 的服务。

    之所以留着这条路：把 faster-whisper（ctranslate2 + onnxruntime 约 120MB）打进单文件
    exe 会让体积膨胀到 110MB 以上。绝大多数用户本来就要连在线大模型，多一次识别请求
    换来一个十几 MB 的绿色软件，是更划算的取舍。
    """

    def __init__(self, base: str = "", model: str = "whisper-1", api_key: str = "",
                 language: str = "zh", timeout: float = 60):
        self.base = (base or "").rstrip("/")
        self.model = model or "whisper-1"
        self.api_key = api_key or ""
        self.language = language or "zh"
        self.timeout = float(timeout)
        self._label = ""

    @property
    def available(self) -> bool:
        return bool(self.base)

    @property
    def label(self) -> str:
        return self._label or f"在线识别 · {self.model}"

    def _url(self) -> str:
        return (self.base + "/audio/transcriptions" if self.base.endswith("/v1")
                else self.base + "/v1/audio/transcriptions")

    def transcribe(self, audio: bytes, sample_rate: int = 16000) -> str:
        import json
        import urllib.error
        import urllib.request
        import uuid

        if not audio:
            return ""
        wav = pcm_to_wav(audio, sample_rate)
        boundary = "----dxa" + uuid.uuid4().hex
        parts: list[bytes] = []

        def field(name: str, value: str) -> None:
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; "
                         f"name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8"))

        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                     f"filename=\"audio.wav\"\r\nContent-Type: audio/wav\r\n\r\n".encode("utf-8"))
        parts.append(wav)
        parts.append(b"\r\n")
        field("model", self.model)
        if self.language and self.language != "auto":
            field("language", "zh" if self.language.startswith("zh") else self.language)
        field("response_format", "json")
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)

        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}",
                   "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = urllib.request.Request(self._url(), data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:160]
            except Exception:  # noqa: BLE001
                pass
            if exc.code in (401, 403):
                raise ASRError("在线语音识别拒绝访问（401/403），请检查 API Key") from exc
            if exc.code == 404:
                # 大模型服务能聊天不代表它提供语音识别：很多网关只开对话接口
                raise ASRError(
                    f"这个地址没有语音识别接口（404）。{self.base} 可能只提供对话服务，"
                    "请在「设置 → 语音」单独填一个支持 /audio/transcriptions 的地址，"
                    "或把识别方式设为 off 改用打字") from exc
            raise ASRError(f"在线语音识别返回 {exc.code}：{detail or '无详情'}") from exc
        except Exception as exc:  # noqa: BLE001 - 网络问题统一转成可读提示
            raise ASRError(f"在线语音识别连接失败：{str(exc)[:160]}") from exc
        try:
            data = json.loads(raw or "{}")
        except ValueError as exc:
            raise ASRError("在线语音识别返回的不是 JSON，可能地址填成了网页地址") from exc
        self._label = f"在线识别 · {self.model}"
        return str(data.get("text") or "").strip()


class SpeechRecognizer:
    """统一入口：装了本地 whisper 就用本地，否则走在线接口。

    本地优先是有意的——离线可用、不用上传录音；在线只是“没装本地运行时”的兜底，
    保证发布出来的小体积 exe 依然能说话。
    """

    def __init__(self, local: Optional[Recognizer] = None,
                 online: Optional[OnlineRecognizer] = None, mode: str = "auto"):
        self.local = local
        self.online = online
        self.mode = (mode or "auto").lower()

    @property
    def available(self) -> bool:
        if self.mode == "off":
            return False
        if self.mode == "local":
            return bool(self.local and self.local.available)
        if self.mode == "online":
            return bool(self.online and self.online.available)
        return bool((self.local and self.local.available) or
                    (self.online and self.online.available))

    @property
    def label(self) -> str:
        if self.mode == "local" and self.local:
            return self.local.label
        if self.mode == "online" and self.online:
            return self.online.label
        if self.local and self.local.available:
            return self.local.label
        if self.online and self.online.available:
            return self.online.label
        return "未配置语音识别"

    def transcribe(self, audio: bytes, sample_rate: int = 16000) -> str:
        errors: list[str] = []
        order = []
        if self.mode == "local":
            order = ["local"]
        elif self.mode == "online":
            order = ["online"]
        elif self.mode == "off":
            raise ASRError("语音识别已在设置里关闭，可以用文字输入")
        else:
            order = ["local", "online"]
        for name in order:
            engine = self.local if name == "local" else self.online
            if engine is None or not engine.available:
                continue
            try:
                return engine.transcribe(audio, sample_rate)
            except ASRError as exc:
                errors.append(f"{'本地' if name == 'local' else '在线'}：{exc}")
        if errors:
            raise ASRError("；".join(errors))
        raise ASRError(
            "没有可用的语音识别：发布版不再内置本地模型，请在「设置 → 语音」里填入在线识别"
            "（地址与 Key 可与大模型相同），或直接用文字输入。")

