"""v1.6.1 客户端回归：连接失败必须有反馈、菜单去重、设备页能刷新。

这几条都不依赖真实桌面：用极简 tkinter 替身让界面模块可导入，再直接调用
纯逻辑函数。真正的 Tk 窗口不参与，CI 无显示环境也能跑。
"""
from __future__ import annotations

import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "client"
if str(CLIENT) not in sys.path:
    sys.path.insert(0, str(CLIENT))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _install_tk_stub() -> None:
    """把 tkinter 换成哑对象：只满足 import 与模块级类引用，不创建窗口。"""
    if getattr(sys.modules.get("tkinter"), "_dxa_stub", False):
        return

    class _Widget:
        def __init__(self, *_args, **_kwargs):
            pass

        def __getattr__(self, _name):
            return lambda *a, **k: None

    def _noop(*_a, **_k):
        return None

    tk = types.ModuleType("tkinter")
    tk._dxa_stub = True
    for name in ("BOTH", "DISABLED", "END", "HORIZONTAL", "LEFT", "NORMAL", "RIGHT",
                 "X", "Y", "BooleanVar", "StringVar", "IntVar"):
        setattr(tk, name, name)
    for name in ("Button", "Checkbutton", "Entry", "Frame", "Label", "Listbox",
                 "Menu", "Scale", "Scrollbar", "Text", "Tk", "Toplevel"):
        setattr(tk, name, _Widget)

    ttk = types.ModuleType("tkinter.ttk")
    for name in ("Treeview", "Entry", "Combobox", "Notebook", "Progressbar"):
        setattr(ttk, name, _Widget)
    tk.ttk = ttk

    messagebox = types.ModuleType("tkinter.messagebox")
    for name in ("showinfo", "showwarning", "showerror", "askyesno"):
        setattr(messagebox, name, _noop)
    tk.messagebox = messagebox

    filedialog = types.ModuleType("tkinter.filedialog")
    filedialog.askdirectory = _noop
    tk.filedialog = filedialog

    sys.modules["tkinter"] = tk
    sys.modules["tkinter.ttk"] = ttk
    sys.modules["tkinter.messagebox"] = messagebox
    sys.modules["tkinter.filedialog"] = filedialog


class _FakeApi:
    def __init__(self, items=None, error=None):
        self.items = items or []
        self.error = error

    def devices(self):
        if self.error:
            raise self.error
        return self.items

    def ask(self, *_args, **_kwargs):
        if self.error:
            raise self.error
        return {"text": "ok", "intent": "qa"}


class _FakeApp:
    """够 refresh_devices / _ask_worker 用的最小替身。"""

    def __init__(self, api, eager: bool = True):
        self.api = api
        self.cfg = {"token": "t"}
        self.local_devices = {}
        self.conversation_id = ""
        self.history = []
        self.filled: list[list[dict]] = []
        self.statuses: list[str] = []
        self.events: list = []
        self.eager = eager

    def post(self, callback):
        self.events.append(callback)
        if self.eager:
            callback()

    def _fill_device_tree(self, items):
        self.filled.append(items)

    def refresh_device_tree_offline(self):
        raise AssertionError("有令牌时不应该退化为离线列表")

    def _set_status(self, text, *_args, **_kwargs):
        self.statuses.append(text)

    def _on_auth_expired(self):
        self.events.append("auth_expired")

    def _on_ask_error(self, text, error):
        self.events.append(("ask_error", text, error.status))

    def _on_answer(self, result, text):  # pragma: no cover - 成功分支
        self.events.append(("answer", text))


def test_ask_worker_reports_error_instead_of_silence() -> None:
    """except ... as exc 的变量在块结束会被删除，延迟回调里引用会 NameError。

    之前该异常被 UI 队列吞掉，界面永远停在“正在思考…”。
    """
    _install_tk_stub()
    import dxa_client
    from api import ApiError

    app = _FakeApp(_FakeApi(error=ApiError("模型服务不可用", 500)), eager=False)
    app._turn = 1  # 回合令牌：_ask_worker 只对当前回合负责
    dxa_client.DxaApp._ask_worker(app, "现在几点", 1)

    assert len(app.events) == 1, "必须投递一个错误回调"
    app.events[0]()  # 旧实现这里直接抛 NameError
    assert app.events[-1] == ("ask_error", "现在几点", 500)


def test_menu_has_no_account_or_device_entries() -> None:
    """单机版没有账号体系与设备控制，菜单里不该留下这些入口（1.6.x 的经验：重复入口很容易复发）。"""
    source = (CLIENT / "dxa_client.py").read_text(encoding="utf-8")
    for gone in ("登录与账号", "退出登录 / 切换账号", "设备授权", "打开 Web 控制台", "场景联动"):
        assert gone not in source, f"单机版菜单不应再出现「{gone}」"
    assert "提醒与备忘" in source and "自定义技能" in source


def test_ui_queue_does_not_swallow_errors() -> None:
    """回调异常必须留痕（traceback），不能再静默 pass。"""
    _install_tk_stub()
    import dxa_client

    source = (CLIENT / "dxa_client.py").read_text(encoding="utf-8")
    block = source.split("def _drain_ui_queue", 1)[1].split("def ", 1)[0]
    assert "traceback.print_exc()" in block


def _wake_app(uploads: list, gate_hit: bool = True):
    import audio

    return types.SimpleNamespace(
        cfg={"wake_enabled": True, "wake_word": "老虎同学", "wake_local_gate": True},
        listening=False,
        speaking=False,
        _wake_paused=False,
        _wake_pause_until=0.0,
        wake_energy=audio.EnergyGate(),
        wake_gate=types.SimpleNamespace(detect=lambda _wav: gate_hit),
        api=types.SimpleNamespace(
            wake_check=lambda word, wav: uploads.append((word, len(wav))) or {"matched": False}),
        post=lambda callback: callback(),
    )


def test_wake_chunk_drops_silence_before_upload() -> None:
    """v1.6.3：静音片段不再每 3 秒上传一次，只有有能量的片段才送云端唤醒。"""
    _install_tk_stub()
    import dxa_client

    uploads: list = []
    app = _wake_app(uploads)
    dxa_client.DxaApp._on_wake_chunk(app, b"\x00\x00" * 48000, 16000)
    assert uploads == [], "静音片段不应上传"

    loud_pcm = b"".join(int(2500).to_bytes(2, "little", signed=True) for _ in range(16000))
    dxa_client.DxaApp._on_wake_chunk(app, loud_pcm, 16000)
    assert len(uploads) == 1, "有能量的片段应上传唤醒检测"
    assert uploads[0][0] == "老虎同学"


def test_wake_chunk_is_dropped_while_speaking() -> None:
    """自播报期间不做唤醒检测，避免把自己的回声当成唤醒词。"""
    _install_tk_stub()
    import dxa_client

    uploads: list = []
    app = _wake_app(uploads)
    app.speaking = True
    pcm = b"".join(int(2500).to_bytes(2, "little", signed=True) for _ in range(16000))
    dxa_client.DxaApp._on_wake_chunk(app, pcm, 16000)
    assert uploads == []
