"""客户端快捷键录制的解析测试（不依赖 Tk 窗口）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))

import hotkeys  # noqa: E402


def test_normalize_various_spellings() -> None:
    assert hotkeys.normalize("alt+v") == "Alt+V"
    assert hotkeys.normalize("V + ALT") == "Alt+V"
    assert hotkeys.normalize("control+shift+alt+p") == "Ctrl+Alt+Shift+P"
    assert hotkeys.normalize("windows+v") == "Win+V"
    assert hotkeys.normalize("esc") == "Esc"
    assert hotkeys.normalize("") == ""


def test_keyboard_format() -> None:
    assert hotkeys.to_keyboard("Ctrl+Alt+V") == "ctrl+alt+v"
    assert hotkeys.to_keyboard("Alt+V") == "alt+v"
    assert hotkeys.to_keyboard("Ctrl+PageUp") == "ctrl+page up"
    assert hotkeys.to_keyboard("F9") == "f9"
    assert hotkeys.to_keyboard("Win+Space") == "windows+space"


def test_tk_sequence_format() -> None:
    assert hotkeys.to_tk("Ctrl+Alt+V") == "<Control-Alt-v>"
    assert hotkeys.to_tk("Alt+V") == "<Alt-v>"
    assert hotkeys.to_tk("F9") == "<F9>"
    assert hotkeys.to_tk("Ctrl+PageUp") == "<Control-Prior>"
    assert hotkeys.to_tk("Win+V") == ""


def test_tk_event_to_spec() -> None:
    assert hotkeys.from_tk_event(0x0004, "v", "v") == "Ctrl+V"
    assert hotkeys.from_tk_event(0x0004 | 0x0008, "v", "v") == "Ctrl+Alt+V"
    assert hotkeys.from_tk_event(0x0004 | 0x0008 | 0x0001, "V", "V") == "Ctrl+Alt+Shift+V"
    assert hotkeys.from_tk_event(0x0008, "Return", "\r") == "Alt+Enter"
    assert hotkeys.from_tk_event(0x0004, "Prior", "") == "Ctrl+PageUp"
    # 单独字母不允许，避免误触；F 键可以单独使用
    assert hotkeys.from_tk_event(0, "v", "v") == ""
    assert hotkeys.from_tk_event(0, "F9", "") == "F9"
    # 只按下修饰键时等待下一个键
    assert hotkeys.from_tk_event(0x0004, "Control_L", "") == ""


def test_is_valid() -> None:
    assert hotkeys.is_valid("Alt+V")
    assert hotkeys.is_valid("F9")
    assert not hotkeys.is_valid("V")
    assert not hotkeys.is_valid("")
