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


def test_reminder_marked_done_when_it_fires(app) -> None:
    """到点提醒弹过之后状态必须落成 done，而不是永远 pending。"""
    app.cfg["tts_enabled"] = False  # 不在测试里合成/播放语音
    item = app.api.create_reminder("喝水", "2020-01-01T00:00:00", "reminder")
    due = app.api.due_reminders()
    assert [d["id"] for d in due] == [item["id"]]

    app._show_reminder(due[0])
    _pump(app.root, 0.8)

    rows = [app.rem_tree.item(row, "values") for row in app.rem_tree.get_children()]
    assert rows, "提醒页应当有刚创建的条目"
    assert rows[0][3] == "done", f"到点后状态应为 done，实际 {rows[0]}"
    assert app.api.due_reminders() == [], "已完成的提醒不该再被轮询取出来"


def test_replay_ignored_while_speaking(app, monkeypatch) -> None:
    """播报完成前重复点「重播」必须无效，不能叠加出多路声音。"""
    calls: list[str] = []
    app.last_answer = "你好呀"
    monkeypatch.setattr(app, "speak", lambda text: calls.append(text))

    app.speaking = True
    app.replay_last()
    app.replay_last()
    assert calls == [], "播报中重复点击重播应该被忽略"

    app.speaking = False
    app.replay_last()
    assert calls == ["你好呀"], "播报结束后重播应正常触发"


def test_stop_all_halts_listening_and_discards_stale_answer(app, monkeypatch) -> None:
    """「停止」要停掉聆听/播报，并让在途回答作废：不落屏、不播报。"""
    app.cfg["wake_enabled"] = False  # 避免测试里真去开麦克风
    stopped = {"recorder": 0, "player": 0}

    class Player:
        def stop(self) -> None:
            stopped["player"] += 1

    app.listening = True
    app.speaking = True
    app._tts_player = Player()
    monkeypatch.setattr(app.recorder, "cancel",
                        lambda: stopped.__setitem__("recorder", stopped["recorder"] + 1))
    stale_turn = app._turn

    app.stop_all()

    assert app.listening is False and app.speaking is False
    assert stopped == {"recorder": 1, "player": 1}
    assert app._turn == stale_turn + 1, "停止要推进回合令牌，作废在途请求"

    # 旧回合的回答晚到：必须被令牌拦下
    app.last_answer = "原来的回答"
    app._on_answer({"text": "迟到的回答"}, "刚才的问题", stale_turn)
    assert "迟到的回答" not in app.chat_text.get("1.0", "end")
    assert app.last_answer == "原来的回答"


def test_close_hides_to_tray_and_restores(app) -> None:
    """点右上角关闭：窗口隐藏，右下角出现托盘图标；点托盘恢复窗口。"""
    app.minimize_to_taskbar()
    app.root.update()
    assert app.root.state() == "withdrawn", "关闭窗口应当是隐藏而不是退出"
    assert getattr(app, "_tray", None) is not None, "隐藏后必须有托盘图标兜底"
    try:
        assert app._tray._hwnd, "托盘图标窗口没建起来"
    finally:
        app.show_window()
        app.root.update()
        assert app.root.state() == "normal"
        app._tray.destroy()
        app._tray = None
