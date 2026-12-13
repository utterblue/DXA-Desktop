"""本地语音识别：faster-whisper（CTranslate2 后端），CPU 上就能跑 base/small。

faster-whisper 属于可选依赖：没装时 available 为 False，界面会提示“仅文字模式”，
不会像原来那样整块功能崩掉。模型首次使用才加载，避免拖慢启动。
"""
from __future__ import annotations

import importlib.util
import io
import struct
import threading
import wave
from pathlib import Path
from typing import Optional


class ASRError(RuntimeError):
    pass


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
                "未安装本地语音识别组件（faster-whisper）。"
                "可执行 pip install faster-whisper，或在设置里切到“仅文字模式”。")
        with self._lock:
            if self._model is not None:
                return self._model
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
        if self.models_dir:
            candidate = self.models_dir / self.model_size
            if (candidate / "model.bin").exists() and (candidate / "config.json").exists():
                return str(candidate)
        return self.model_size

    def transcribe(self, audio: bytes, sample_rate: int = 16000) -> str:
        """接受 WAV 或裸 PCM，返回识别文本（可能为空）。"""
        if not audio:
            return ""
        model = self._ensure_model()
        samples = wav_to_array(audio, sample_rate)
        if samples.size == 0:
            return ""
        try:
            segments, _info = model.transcribe(
                samples, language=self.language, beam_size=1, vad_filter=True,
                # whisper 的中文默认可能吐繁体；用提示词把它按普通话简体转写，
                # 比再引一个繁简转换库更轻，也不影响断句
                initial_prompt="以下是普通话内容，请用简体中文转写。")
            return "".join(segment.text for segment in segments).strip()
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
