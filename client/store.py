"""客户端本地配置：多账号、偏好、缓存与声纹档案。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

CONFIG_PATH = Path.home() / ".dxa" / "client.json"
DEFAULT_SERVER = "http://127.0.0.1:8000"

DEFAULTS: dict[str, Any] = {
    "server": DEFAULT_SERVER,
    "token": "",
    "refresh_token": "",
    "user": None,
    "accounts": [],
    "active": -1,
    "city": "北京",
    "city_code": "",
    "profile_dirty": False,
    "common_places": [],
    "language": "zh-CN",
    "voice": "标准女声",
    "topmost": True,
    "setup_done": False,
    "wake_word": "小爱同学",
    "hotkey": "Alt+V",
    "wake_enabled": False,
    "wake_local_gate": True,
    "tts_enabled": True,
    "dnd_start": "",
    "dnd_end": "",
    "child_mode": False,
    "voiceprints": [],
    "local_devices": {},
    "local_memos": [],
    "music_dir": "",
    "volume": 60,
    "conversation_id": "",
    "input_device": None,  # 可选：指定录音设备索引；None 表示自动探测可用端点
}

_save_failures = 0


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    cfg["accounts"] = []
    cfg["common_places"] = []
    cfg["voiceprints"] = []
    cfg["local_devices"] = {}
    cfg["local_memos"] = []
    if CONFIG_PATH.exists():
        try:
            stored = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                cfg.update(stored)
        except (OSError, json.JSONDecodeError):
            pass
    if not isinstance(cfg.get("accounts"), list):
        cfg["accounts"] = []
    return cfg


def save_config(cfg: dict) -> bool:
    global _save_failures
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
        _save_failures = 0
        return True
    except OSError:
        _save_failures += 1
        return False


# ---------- 多账号 ----------

def remember_account(cfg: dict) -> None:
    """把当前登录态写入账号列表，供多账号切换使用。"""
    user = cfg.get("user") or {}
    username = user.get("username") or ""
    if not username or not cfg.get("token"):
        return
    account = {
        "server": cfg.get("server", DEFAULT_SERVER),
        "username": username,
        "token": cfg.get("token", ""),
        "refresh_token": cfg.get("refresh_token", ""),
        "user": user,
    }
    accounts = [a for a in cfg.get("accounts", []) if a.get("username") != username]
    accounts.insert(0, account)
    cfg["accounts"] = accounts[:6]
    cfg["active"] = 0


def switch_account(cfg: dict, username: str) -> Optional[dict]:
    for index, account in enumerate(cfg.get("accounts", [])):
        if account.get("username") == username:
            cfg.update({
                "server": account.get("server", DEFAULT_SERVER),
                "token": account.get("token", ""),
                "refresh_token": account.get("refresh_token", ""),
                "user": account.get("user") or {},
                "active": index,
                "conversation_id": "",
            })
            save_config(cfg)
            return account
    return None


def update_active_account(cfg: dict) -> None:
    accounts = cfg.get("accounts") or []
    user = cfg.get("user") or {}
    username = user.get("username")
    for account in accounts:
        if account.get("username") == username:
            account.update({
                "server": cfg.get("server", DEFAULT_SERVER),
                "token": cfg.get("token", ""),
                "refresh_token": cfg.get("refresh_token", ""),
                "user": user,
            })
            break
    save_config(cfg)


def forget_account(cfg: dict, username: str) -> None:
    cfg["accounts"] = [a for a in cfg.get("accounts", []) if a.get("username") != username]
    save_config(cfg)


def cached_device_map(cfg: dict) -> dict:
    return cfg.get("local_devices") or {}


def cache_devices(cfg: dict, devices: list[dict]) -> None:
    cfg["local_devices"] = {
        d["id"]: {"name": d.get("name", d["id"]), "room": d.get("room", ""),
                  "on": bool(d.get("on")), "type": d.get("type", ""),
                  "state": d.get("state", {}), "online": d.get("online", True)}
        for d in devices
    }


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
