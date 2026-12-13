"""v2.0 单机版：客户端配置只留界面偏好，旧版服务端字段必须被干净丢弃。

这一组不碰 Tk，也不需要真实桌面；只验证 store 的读写与迁移行为，以及
源码里不再残留登录/服务端入口（1.6.x 的经验：残留入口很容易复发）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "client"


@pytest.fixture()
def store(tmp_path, monkeypatch):
    import store as store_module

    monkeypatch.setattr(store_module, "CONFIG_PATH", tmp_path / "client.json")
    return store_module


def test_defaults_have_no_server_or_account_fields(store) -> None:
    """单机版配置里不该再出现 server / token / accounts。"""
    for gone in ("server", "token", "refresh_token", "user", "accounts", "active",
                 "profile_dirty", "voiceprints", "local_devices", "child_mode"):
        assert gone not in store.DEFAULTS, f"client.json 不应再存 {gone}"


def test_load_config_drops_legacy_fields(store) -> None:
    """旧版 client.json（服务端地址、令牌、多账号）读进来只保留认识的界面偏好。"""
    legacy = {
        "server": "http://192.168.1.10:8000",
        "token": "eyJhbGciOi",
        "refresh_token": "r3fr3sh",
        "user": {"username": "old"},
        "accounts": [{"username": "old", "token": "x"}],
        "active": 0,
        "profile_dirty": True,
        "voiceprints": [{"name": "妈妈"}],
        "city": "杭州",
        "topmost": False,
        "volume": 35,
    }
    store.CONFIG_PATH.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    cfg = store.load_config()
    assert cfg["city"] == "杭州"
    assert cfg["topmost"] is False
    assert cfg["volume"] == 35
    assert set(cfg) == set(store.DEFAULTS), "返回值里不该出现任何未知键"


def test_save_config_only_writes_known_keys(store) -> None:
    """保存时把无关字段过滤掉，避免又把服务端信息写回磁盘。"""
    cfg = store.load_config()
    cfg["token"] = "should-not-persist"
    cfg["server"] = "http://example.invalid"
    assert store.save_config(cfg) is True

    saved = json.loads(store.CONFIG_PATH.read_text(encoding="utf-8"))
    assert "token" not in saved and "server" not in saved
    assert set(saved) == set(store.DEFAULTS)


def test_legacy_client_json_is_migrated_once(store, monkeypatch, tmp_path) -> None:
    """v1.6 把偏好放在 ~/.dxa/client.json；首次启动搬到数据目录并丢掉令牌。"""
    legacy = tmp_path / "dxa" / "client.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"city": "苏州", "volume": 20, "token": "old"}),
                      encoding="utf-8")
    monkeypatch.setattr(store, "LEGACY_PATH", legacy)

    cfg = store.load_config()
    assert cfg["city"] == "苏州" and cfg["volume"] == 20
    assert store.CONFIG_PATH.exists(), "迁移后应立刻落到新位置"
    assert "token" not in store.CONFIG_PATH.read_text(encoding="utf-8")

    # 新配置存在后，旧文件的改动不该再影响结果
    legacy.write_text(json.dumps({"city": "南京"}), encoding="utf-8")
    assert store.load_config()["city"] == "苏州"


def test_broken_config_file_falls_back_to_defaults(store) -> None:
    store.CONFIG_PATH.write_text("{not json", encoding="utf-8")
    assert store.load_config() == store.DEFAULTS


def test_dnd_window_wraps_midnight(store) -> None:
    from datetime import datetime

    cfg = store.load_config()
    cfg["dnd_start"], cfg["dnd_end"] = "22:30", "07:00"
    assert store.in_dnd(cfg, datetime(2026, 12, 12, 23, 10)) is True
    assert store.in_dnd(cfg, datetime(2026, 12, 13, 6, 30)) is True
    assert store.in_dnd(cfg, datetime(2026, 12, 13, 12, 0)) is False


def test_no_login_or_server_left_in_client_source() -> None:
    """界面与客户端源码里不该再有登录、账号、服务端地址这些单机版不存在的概念。"""
    sources = {path.name: path.read_text(encoding="utf-8")
               for path in CLIENT.glob("*.py")}
    for gone in ("open_login", "open_setup", "open_password", "open_voiceprints",
                 "DEFAULT_SERVER", "change_password", "sms_login", "device_qr",
                 "api.devices(", "run_scene"):
        for name, text in sources.items():
            assert gone not in text, f"{name} 里不应再出现 {gone}"


def test_settings_dialog_has_three_tabs() -> None:
    """设置页固定三页：模型 / 语音 / 界面，全部写本机。"""
    text = (CLIENT / "dialogs.py").read_text(encoding="utf-8")
    body = text.split("def open_settings", 1)[1].split("\ndef ", 1)[0]
    for tab in ('"  模型  "', '"  语音  "', '"  界面  "'):
        assert tab in body
    for gone in ("服务端", "登录", "修改密码", "声纹", "同步"):
        assert gone not in body, f"设置页不该再出现「{gone}」"
