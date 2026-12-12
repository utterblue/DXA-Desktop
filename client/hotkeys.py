"""快捷键工具：统一写法、Tk 录制解析，以及 keyboard 库注册格式转换。

统一格式形如 ``Ctrl+Alt+V``、``Alt+V``、``F9``：
- 修饰键固定顺序 Ctrl → Alt → Shift → Win
- 普通按键使用大写字母/数字，其余为 Enter、Space、PageUp 等标准名
"""
from __future__ import annotations

import re

MODIFIERS = ("Ctrl", "Alt", "Shift", "Win")
MODIFIER_ALIASES = {
    "ctrl": "Ctrl", "control": "Ctrl", "ctl": "Ctrl",
    "alt": "Alt", "option": "Alt", "opt": "Alt",
    "shift": "Shift",
    "win": "Win", "windows": "Win", "super": "Win", "meta": "Win", "cmd": "Win",
}
KEY_ALIASES = {
    "return": "Enter", "enter": "Enter",
    "esc": "Esc", "escape": "Esc",
    "space": "Space", "spacebar": "Space", " ": "Space",
    "tab": "Tab",
    "backspace": "BackSpace", "back": "BackSpace",
    "delete": "Delete", "del": "Delete",
    "insert": "Insert", "ins": "Insert",
    "home": "Home", "end": "End",
    "pageup": "PageUp", "pgup": "PageUp",
    "pagedown": "PageDown", "pgdn": "PageDown",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "printscreen": "PrintScreen", "print": "PrintScreen",
    "pause": "Pause", "menu": "Menu", "apps": "Menu",
    "capslock": "CapsLock", "numlock": "NumLock", "scrolllock": "ScrollLock",
}

# Tk keysym → 标准键名
_TK_KEYSYMS = {
    "Return": "Enter", "KP_Enter": "Enter", "Escape": "Esc", "space": "Space",
    "Tab": "Tab", "BackSpace": "BackSpace", "Delete": "Delete", "Insert": "Insert",
    "Home": "Home", "End": "End", "Prior": "PageUp", "Next": "PageDown",
    "Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right",
    "Print": "PrintScreen", "Pause": "Pause", "Menu": "Menu",
    "Caps_Lock": "CapsLock", "Num_Lock": "NumLock", "Scroll_Lock": "ScrollLock",
}

# 仅按下的修饰键，不能单独成为快捷键
_IGNORED_KEYSYMS = {
    "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
    "Win_L", "Win_R", "Super_L", "Super_R", "Meta_L", "Meta_R",
    "Caps_Lock", "Num_Lock", "Scroll_Lock",
}

_KEYBOARD_NAMES = {
    "Enter": "enter", "Esc": "esc", "Space": "space", "Tab": "tab",
    "BackSpace": "backspace", "Delete": "delete", "Insert": "insert",
    "Home": "home", "End": "end", "PageUp": "page up", "PageDown": "page down",
    "Up": "up", "Down": "down", "Left": "left", "Right": "right",
    "PrintScreen": "print screen", "Pause": "pause", "Menu": "apps",
    "CapsLock": "caps lock", "NumLock": "num lock", "ScrollLock": "scroll lock",
}

_TK_NAMES = {
    "Enter": "Return", "Esc": "Escape", "Space": "space", "Tab": "Tab",
    "BackSpace": "BackSpace", "Delete": "Delete", "Insert": "Insert",
    "Home": "Home", "End": "End", "PageUp": "Prior", "PageDown": "Next",
    "Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right",
    "PrintScreen": "Print", "Pause": "Pause", "Menu": "Menu",
    "CapsLock": "Caps_Lock", "NumLock": "Num_Lock", "ScrollLock": "Scroll_Lock",
}


def _canonical_key(token: str) -> str:
    raw = token.strip()
    if not raw:
        return ""
    lower = raw.lower()
    if lower in KEY_ALIASES:
        return KEY_ALIASES[lower]
    if re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", lower):
        return lower.upper()
    if len(raw) == 1 and raw.isalnum():
        return raw.upper()
    if lower in {"plus", "+"}:
        return "Plus"
    return ""


def normalize(spec: str) -> str:
    """把任意写法收敛为 ``Ctrl+Alt+V``；无法识别时返回空串。"""
    text = (spec or "").strip().replace("＋", "+")
    if not text:
        return ""
    parts = [part for part in re.split(r"\+", text) if part.strip()]
    mods: list[str] = []
    key = ""
    for part in parts:
        alias = MODIFIER_ALIASES.get(part.strip().lower())
        if alias:
            if alias not in mods:
                mods.append(alias)
            continue
        key = _canonical_key(part) or key
    if not key:
        return ""
    ordered = [name for name in MODIFIERS if name in mods]
    return "+".join(ordered + [key])


def is_valid(spec: str) -> bool:
    text = normalize(spec)
    if not text:
        return False
    parts = text.split("+")
    if len(parts) == 1:
        return bool(re.fullmatch(r"F([1-9]|1[0-9]|2[0-4])", parts[0]))
    return True


def to_keyboard(spec: str) -> str:
    """转换成 keyboard 库可注册的写法（小写、空格分隔特殊键）。"""
    text = normalize(spec)
    if not text:
        return ""
    parts = text.split("+")
    mods = [{"Ctrl": "ctrl", "Alt": "alt", "Shift": "shift", "Win": "windows"}
            .get(part, part.lower()) for part in parts[:-1]]
    key = parts[-1]
    mapped = _KEYBOARD_NAMES.get(key, key.lower())
    return "+".join(mods + [mapped])


def to_tk(spec: str) -> str:
    """转换成 Tk 事件序列；含 Win 键时返回空串（交给 keyboard 库处理）。"""
    text = normalize(spec)
    if not text:
        return ""
    parts = text.split("+")
    if "Win" in parts[:-1]:
        return ""
    mods = "".join(f"{'Control' if part == 'Ctrl' else part}-" for part in parts[:-1])
    raw_key = parts[-1]
    key = _TK_NAMES.get(raw_key) or (raw_key if raw_key.startswith("F") else raw_key.lower())
    return f"<{mods}{key}>"


def from_tk_event(state: int, keysym: str, char: str = "") -> str:
    """从 Tk 的 KeyPress 事件还原统一写法；只按下修饰键时返回空串。"""
    if not keysym or keysym in _IGNORED_KEYSYMS:
        return ""
    key = _TK_KEYSYMS.get(keysym)
    if not key:
        if len(keysym) == 1 and keysym.isalnum():
            key = keysym.upper()
        elif re.fullmatch(r"F([1-9]|1[0-9]|2[0-4])", keysym):
            key = keysym.upper()
        elif keysym in ("plus", "KP_Add"):
            key = "Plus"
        else:
            return ""
    mods: list[str] = []
    if state & 0x0004:
        mods.append("Ctrl")
    if state & 0x0008:
        mods.append("Alt")
    if state & 0x0001:
        mods.append("Shift")
    if not mods and not key.startswith("F"):
        return ""
    return normalize("+".join(mods + [key]))


def display(spec: str) -> str:
    """界面展示：统一写法本身即可读。"""
    return normalize(spec) or (spec or "").strip()
