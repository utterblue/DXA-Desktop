"""单机版配置：一个人类可读的 settings.json，放在 %USERPROFILE%\\.dxa-desktop 下。

与原来的客户端配置（server/token/多账号）彻底分开——单机版没有服务端，也没有账号，
只有“用什么模型、用哪个麦克风、谁来播报”这些本机参数。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from . import secrets

DEFAULTS: dict[str, Any] = {
    # 大模型：默认留空，第一次用请在设置里填在线服务地址（任何兼容 OpenAI 的都能用）。
    # 本机 Ollama 一样支持，只是不再作为推荐路径——发布版不再内置本地模型，
    # 让用户少下几百 MB 的运行时。
    "llm_base": "",
    "llm_model": "",
    "llm_temperature": 0.6,
    "llm_max_tokens": 800,
    "llm_timeout": 90,
    "llm_system": (
        "你是运行在用户 Windows 电脑上的桌面语音助手，回答要口语化、简短，"
        "一般不超过三句话；需要列点时最多三条。"
    ),
    # 语音
    # asr_engine：auto=有本地 whisper 就本地、否则走在线；local/online 强制其一；off 关闭
    "asr_engine": "auto",
    "asr_base": "",               # 在线识别地址，留空则跟随大模型地址
    "asr_model": "whisper-1",
    "asr_model_size": "base",     # 仅本地 whisper 用：tiny / base / small / medium
    "asr_language": "zh",
    "asr_device": "auto",         # auto / cpu / cuda
    "tts_engine": "edge",         # edge（需联网，音质好）/ sapi（纯离线）
    "tts_voice": "zh-CN-XiaoxiaoNeural",
    # 个人信息
    "nickname": "",
    "province": "",
    "city": "",
    "district": "",
    "city_code": "",
    # 天气：默认内置 Open-Meteo（免 Key）；qweather = 和风天气，需填 Key 与 API Host
    "weather_source": "builtin",
    "weather_host": "",
}


def data_dir() -> Path:
    """数据目录，可用 DXA_DATA_DIR 覆盖（测试与绿色版用）。"""
    override = os.environ.get("DXA_DATA_DIR")
    root = Path(override) if override else Path.home() / ".dxa-desktop"
    root.mkdir(parents=True, exist_ok=True)
    return root


def models_dir() -> Path:
    path = data_dir() / "models"
    path.mkdir(parents=True, exist_ok=True)
    return path


class Settings:
    """线程安全的键值配置，写入时整份落盘（文件很小，简单可靠）。"""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "settings.json"
        self._lock = threading.RLock()
        self._data: dict[str, Any] = dict(DEFAULTS)
        self.load()

    # ---------- 读写 ----------
    def load(self) -> None:
        with self._lock:
            if not self.path.exists():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            if isinstance(raw, dict):
                for key, value in raw.items():
                    if key in DEFAULTS or key.startswith(("llm_key", "weather_key")):
                        self._data[key] = value
                # v2.0 的 asr_model 存的是 whisper 规格（base/small…），v2.1 起这个键改用
                # 在线模型名，本地规格挪到 asr_model_size。老配置要搬一次，否则会拿着
                # “base” 去请求在线接口，用户只会看到 400。
                if "asr_model_size" not in raw and str(raw.get("asr_model", "")) in (
                        "tiny", "base", "small", "medium"):
                    self._data["asr_model_size"] = raw["asr_model"]
                    self._data["asr_model"] = DEFAULTS["asr_model"]

    def save(self) -> None:
        with self._lock:
            payload = json.dumps(self._data, ensure_ascii=False, indent=2)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(self.path)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            value = self._data.get(key, default)
        return DEFAULTS.get(key, default) if value is None else value

    def set(self, key: str, value: Any, save: bool = True) -> None:
        with self._lock:
            self._data[key] = value
        if save:
            self.save()

    def update(self, **fields: Any) -> None:
        with self._lock:
            self._data.update(fields)
        self.save()

    def as_dict(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data)

    # ---------- API Key ----------
    @property
    def llm_key(self) -> str:
        return secrets.unprotect(str(self._data.get("llm_key", "")))

    def set_llm_key(self, value: str) -> None:
        self.set("llm_key", secrets.protect(value.strip()))

    @property
    def weather_key(self) -> str:
        return secrets.unprotect(str(self._data.get("weather_key", "")))

    def set_weather_key(self, value: str) -> None:
        self.set("weather_key", secrets.protect(value.strip()))

    def public_view(self) -> dict[str, Any]:
        """给界面看的版本：Key 打码，不泄露到日志/截图里。"""
        data = self.as_dict()
        data["llm_key"] = secrets.mask(self.llm_key)
        data["llm_key_set"] = bool(self.llm_key)
        data["weather_key"] = secrets.mask(self.weather_key)
        data["weather_key_set"] = bool(self.weather_key)
        return data
