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
    # 大模型：默认连本机 Ollama，只要兼容 OpenAI 的 /chat/completions 都能用
    "llm_base": "http://127.0.0.1:11434/v1",
    "llm_model": "qwen2.5:7b",
    "llm_temperature": 0.6,
    "llm_max_tokens": 800,
    "llm_timeout": 90,
    "llm_system": (
        "你是运行在用户 Windows 电脑上的桌面语音助手，回答要口语化、简短，"
        "一般不超过三句话；需要列点时最多三条。"
    ),
    # 语音
    "asr_model": "base",          # tiny / base / small / medium
    "asr_language": "zh",
    "asr_device": "auto",         # auto / cpu / cuda
    "tts_engine": "edge",         # edge（需联网，音质好）/ sapi（纯离线）
    "tts_voice": "zh-CN-XiaoxiaoNeural",
    "wake_word": "小爱同学",
    "wake_enabled": True,
    # 个人信息
    "nickname": "",
    "province": "",
    "city": "",
    "district": "",
    "city_code": "",
    # 界面
    "volume": 70,
    "topmost": True,
    "hotkey": "Alt+V",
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
                    if key in DEFAULTS or key.startswith("llm_key"):
                        self._data[key] = value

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

    def public_view(self) -> dict[str, Any]:
        """给界面看的版本：Key 打码，不泄露到日志/截图里。"""
        data = self.as_dict()
        data["llm_key"] = secrets.mask(self.llm_key)
        data["llm_key_set"] = bool(self.llm_key)
        return data
