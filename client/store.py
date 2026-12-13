"""客户端本地配置：只存窗口与交互偏好。

模型地址、语音引擎等“引擎参数”放在 core/settings.py 的 settings.json 里；
这里只留界面相关的一点点状态。单机版没有服务端地址、登录令牌与账号列表——
旧版 client.json 里的这些字段会在读取时被忽略，不迁移也不报错。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def _data_dir() -> Path:
    """与 core.settings.data_dir 保持一致：全部落在 %USERPROFILE%\\.dxa-desktop。

    这样「删除这个目录就恢复初始状态」对配置同样成立，用户不用记两个路径。
    """
    override = os.environ.get("DXA_DATA_DIR")
    return Path(override) if override else Path.home() / ".dxa-desktop"


CONFIG_PATH = _data_dir() / "client.json"

# v1.6 及更早的客户端把界面偏好放在这里；首次启动时搬一次过来
LEGACY_PATH = Path.home() / ".dxa" / "client.json"

DEFAULTS: dict[str, Any] = {
    "city": "",
    "city_code": "",
    "topmost": True,
    "wake_word": "小爱同学",
    "hotkey": "Alt+V",
    "wake_enabled": True,
    "wake_local_gate": True,
    "tts_enabled": True,
    "dnd_start": "",
    "dnd_end": "",
    "music_dir": "",
    "volume": 60,
    "conversation_id": "",
    "win_size": "",           # 上次关闭时的窗口大小，如 720x520
    "input_device": None,  # 可选：指定录音设备索引；None 表示自动探测可用端点
}

_save_failures = 0


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    source = CONFIG_PATH
    if not source.exists() and LEGACY_PATH.exists():
        source = LEGACY_PATH
    if not source.exists():
        return cfg
    try:
        stored = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return cfg
    if isinstance(stored, dict):
        # 只认当前版本定义的键：旧版的 server / token / accounts 等直接丢掉
        for key, value in stored.items():
            if key in DEFAULTS:
                cfg[key] = value
    if source != CONFIG_PATH:
        save_config(cfg)  # 搬完就写新位置，之后不再读旧文件
    return cfg


def save_config(cfg: dict) -> bool:
    global _save_failures
    payload = {key: cfg.get(key, value) for key, value in DEFAULTS.items()}
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
        _save_failures = 0
        return True
    except OSError:
        _save_failures += 1
        return False


# ---------- 免打扰 ----------

def in_dnd(cfg: dict, now=None) -> bool:
    start = (cfg.get("dnd_start") or "").strip()
    end = (cfg.get("dnd_end") or "").strip()
    if not start or not end:
        return False
    from datetime import datetime
    current = now or datetime.now()
    try:
        sh, sm = [int(x) for x in start.split(":")[:2]]
        eh, em = [int(x) for x in end.split(":")[:2]]
    except (ValueError, IndexError):
        return False
    minutes = current.hour * 60 + current.minute
    start_m, end_m = sh * 60 + sm, eh * 60 + em
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= minutes < end_m
    return minutes >= start_m or minutes < end_m
