"""界面级回归：提醒页必须能显示语音创建的提醒，窗口必须能缩到 360x300。

这两个 bug 都是纯界面问题，单元测试抓不到：
1. `refresh_reminders` 里残留的 `cfg.get("token")` 判断让提醒页永远是空的；
2. `minsize(700, 500)` 让窗口缩不小。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _path in (ROOT, ROOT / "client"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DXA_DATA_DIR", str(tmp_path / "data"))
    # 别的用例会替换 tkinter 为哑对象，这里确保换成真的，并重载依赖它的界面模块
    for name in [n for n in sys.modules if n == "tkinter" or n.startswith("tkinter.")]:
        sys.modules.pop(name, None)
    try:
        from tkinter import Tk
    except Exception:  # noqa: BLE001 - 无 Tk 的环境直接跳过
        pytest.skip("当前环境没有 Tkinter")

    import importlib

    for name in ("reminder_panel", "dialogs", "dxa_client"):
        if name in sys.modules:
            importlib.reload(sys.modules[name])
    import dxa_client

    try:
        root = Tk()
    except Exception:  # noqa: BLE001
        pytest.skip("没有可用的显示环境")
    root.withdraw()
    instance = dxa_client.DxaApp(root)
    yield instance
    instance._quitting = True
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass


def _pump(root, seconds: float = 1.0) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        root.update()
        time.sleep(0.02)


def test_reminder_from_voice_shows_in_panel(app) -> None:
    """语音创建的提醒必须出现在提醒页（历史 bug：token 判断让列表恒空）。"""
    app.api.ask("10分钟后提醒我喝水", history=[])
    app.refresh_reminders()
    _pump(app.root, 2.0)

    rows = app.rem_tree.get_children()
    values = [app.rem_tree.item(item, "values") for item in rows]
    assert rows, "提醒页没有显示任何行"
    assert any("喝水" in str(value) for value in values), values
    assert "待触发提醒 1 条" in app.rem_stats.cget("text")


def test_alarm_kind_shows_as_alarm(app) -> None:
    app.api.ask("定个明早七点的闹钟", history=[])
    app.refresh_reminders()
    _pump(app.root, 2.0)

    kinds = [app.rem_tree.item(item, "values")[0] for item in app.rem_tree.get_children()]
    assert "闹钟" in kinds, kinds


def test_window_can_shrink_to_360(app) -> None:
    app.root.deiconify()
    app.root.geometry("360x300")
    app.root.update()
    _pump(app.root, 0.3)

    assert app.root.winfo_width() <= 420, app.root.winfo_width()
    # 输入框与发送键不能因为窗口变窄被裁掉
    assert app.entry.winfo_width() > 40
    right = app.send_btn.winfo_x() + app.send_btn.winfo_width()
    assert right <= app.root.winfo_width() + 2
    # 次要控件应被收起
    assert not app.suggest_row.winfo_manager()
