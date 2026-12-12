"""本地语音识别：faster-whisper（CTranslate2 后端），CPU 上就能跑 base/small。

faster-whisper 属于可选依赖：没装时 available 为 False，界面会提示“仅文字模式”，
不会像原来那样整块功能崩掉。模型首次使用才加载，避免拖慢启动。
"""
from __future__ import annotations

import importlib.util
import io
import os
import struct
import tempfile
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


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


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
                    if self.models_dir:
                        kwargs["download_root"] = str(self.models_dir)
                    self._model = WhisperModel(self.model_size, **kwargs)
                    self._label = f"faster-whisper · {self.model_size} · {device}"
                    return self._model
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{device}: {str(exc)[:80]}")
            raise ASRError("加载识别模型失败：" + "；".join(errors))

    def transcribe(self, audio: bytes, sample_rate: int = 16000) -> str:
        """接受 WAV 或裸 PCM，返回识别文本（可能为空）。"""
        if not audio:
            return ""
        model = self._ensure_model()
        data = pcm_to_wav(audio, sample_rate) if audio[:4] != b"RIFF" else audio
        handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        path = handle.name
        try:
            handle.write(data)
            handle.close()
            segments, _info = model.transcribe(path, language=self.language,
                                               beam_size=1, vad_filter=True)
            return "".join(segment.text for segment in segments).strip()
        except Exception as exc:  # noqa: BLE001
            raise ASRError(f"识别失败：{str(exc)[:120]}") from exc
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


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
