"""本地唤醒词门控：优先使用 openWakeWord，未安装时至少做静音门控。

云端 ASR 轮询会增加流量与隐私暴露。启用本地门控后，只有本地判定“可能说了唤醒词”
的音频片段才会上传。openWakeWord 需要自行安装模型（见 README），未安装时
detect() 返回 None，调用方按原逻辑回退到云端检测。
"""
from __future__ import annotations

import io
import wave
from typing import Optional

try:
    import numpy as np  # type: ignore
except Exception:  # noqa: BLE001
    np = None


class LocalWakeGate:
    def __init__(self, model_name: str = "alexa", threshold: float = 0.5) -> None:
        self.threshold = threshold
        self._model = None
        self._model_name = model_name
        try:  # openWakeWord 是可选依赖，不安装也能启动客户端
            from openwakeword.model import Model  # type: ignore
            self._model = Model(wakeword_models=[model_name], inference_framework="onnx")
        except Exception:  # noqa: BLE001
            self._model = None

    @property
    def available(self) -> bool:
        return self._model is not None

    def detect(self, wav_bytes: bytes) -> Optional[bool]:
        """True=本地命中，False=本地排除，None=无本地模型需回退云端。"""
        samples = _pcm16(wav_bytes)
        if samples is None or len(samples) < 1600:
            return False  # 太短或解码失败，不上传
        if np is not None and float(np.abs(samples).mean()) < 120:
            return False  # 明显静音

        if self._model is None or np is None:
            return None
        try:
            scores = self._model.predict(samples)
            score = max(float(v) for v in scores.values())
            return score >= self.threshold
        except Exception:  # noqa: BLE001 - 模型异常不能影响唤醒主流程
            return None


def _pcm16(wav_bytes: bytes):
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as handle:
            if handle.getsampwidth() != 2 or handle.getnchannels() != 1:
                return None
            raw = handle.readframes(handle.getnframes())
    except Exception:  # noqa: BLE001
        return None
    if np is None:
        return raw
    return np.frombuffer(raw, dtype="<i2")
