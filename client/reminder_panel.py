"""从 dxa_client.py 拆出的界面面板逻辑，函数接收 DxaApp 实例作为 app。"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from tkinter import (
    BOTH, END, HORIZONTAL, LEFT, RIGHT, X, Button, Frame, Label,
    Scale, StringVar, Toplevel, messagebox, ttk,
)

import dialogs
import dpi
import store
from api import ApiError

try:
    import winsound  # type: ignore
except Exception:  # noqa: BLE001
    winsound = None

ACCENT = "#2563eb"
MUTED = "#6b7280"
CARD = "#ffffff"
DEV_TYPE_LABELS = {
    "light": "灯光", "ac": "空调", "purifier": "空气净化器", "robot": "扫地机器人",
    "tv": "电视", "curtain": "窗帘", "humidifier": "加湿器", "switch": "开关/插座",
    "fan": "风扇", "water_heater": "热水器", "speaker": "音箱",
}

def _build_reminders(app) -> None:
    app.rem_view = Frame(app.body, bg=CARD)
    head = Frame(app.rem_view, bg=CARD)
    head.pack(fill=X, padx=14, pady=8)
    Label(head, text="提醒与备忘", bg=CARD, fg="#111827",
          font=("Microsoft YaHei", 10, "bold")).pack(side=LEFT)
    Button(head, text="管理", relief="flat", bg="#eef2ff", fg=ACCENT, cursor="hand2",
           font=("Microsoft YaHei", 9),
           command=lambda: dialogs.open_reminders(app)).pack(side=RIGHT)
    Button(head, text="刷新", relief="flat", bg="#f3f4f6", fg="#374151", cursor="hand2",
           font=("Microsoft YaHei", 9), command=app.refresh_reminders).pack(side=RIGHT, padx=6)

    app.rem_tree = ttk.Treeview(app.rem_view, columns=("kind", "text", "due", "status"),
                                 show="headings", height=8)
    for key, label, width in (("kind", "类型", 80), ("text", "内容", 300),
                              ("due", "时间", 150), ("status", "状态", 80)):
        app.rem_tree.heading(key, text=label)
        app.rem_tree.column(key, width=width, anchor="w")
    app.rem_tree.pack(fill=BOTH, expand=True, padx=14)

    add_row = Frame(app.rem_view, bg=CARD)
    add_row.pack(fill=X, padx=14, pady=10)
    app.rem_entry = ttk.Entry(add_row, font=("Microsoft YaHei", 9))
    app.rem_entry.pack(side=LEFT, fill=X, expand=True, ipady=4)
    app.rem_entry.insert(0, "10 分钟后提醒我喝水")
    Button(add_row, text="添加提醒", bg=ACCENT, fg="white", relief="flat", cursor="hand2",
           font=("Microsoft YaHei", 9), command=app.add_reminder).pack(side=LEFT, padx=6, ipady=3)
    Button(add_row, text="完成/删除", relief="flat", bg="#f3f4f6", fg="#374151",
           cursor="hand2", font=("Microsoft YaHei", 9),
           command=app.remove_reminder).pack(side=LEFT, ipady=3)

    memo_head = Frame(app.rem_view, bg=CARD)
    memo_head.pack(fill=X, padx=14, pady=(4, 2))
    Label(memo_head, text="城市与状态", bg=CARD, fg=MUTED,
          font=("Microsoft YaHei", 8)).pack(side=LEFT)
    app.rem_stats = Label(memo_head, text="", bg=CARD, fg=MUTED,
                           font=("Microsoft YaHei", 8))
    app.rem_stats.pack(side=LEFT, padx=8)


def refresh_reminders(app) -> None:
    """拉本机提醒与备忘。

    以前这里有一句 `if not app.cfg.get("token"): return`——那是服务端时代的登录判断。
    单机版 client.json 已经不存 token，于是这个函数永远在第一行返回，语音里说的提醒
    明明写进了 SQLite，界面上却一条都看不到。单机版没有鉴权，直接查。
    """

    def worker() -> None:
        try:
            rows = app.api.reminders()
            memos = app.api.memos()
        except ApiError as exc:
            app.post(lambda: app._set_status(f"读取提醒失败：{exc}", "#dc2626"))
            return
        app.post(lambda: app._fill_reminders(rows, memos))

    threading.Thread(target=worker, daemon=True).start()


def _fill_reminders(app, rows: list[dict], memos: list[dict]) -> None:
    for item in app.rem_tree.get_children():
        app.rem_tree.delete(item)
    for row in rows:
        app.rem_tree.insert("", END, iid=row["id"], values=(
            {"countdown": "倒计时", "reminder": "提醒", "alarm": "闹钟"}.get(row["kind"], "提醒"),
            row["text"], row["due_at"][:16].replace("T", " "), row["status"]))
    app.rem_stats.configure(
        text=f"待触发提醒 {len([r for r in rows if r['status'] == 'pending'])} 条 · "
             f"未完成备忘 {len(memos)} 条")


def add_reminder(app) -> None:
    text = app.rem_entry.get().strip()
    if not text:
        return
    try:
        app.api.create_reminder(text)
    except ApiError as exc:
        messagebox.showerror("添加失败", str(exc))
        return
    app.rem_entry.delete(0, END)
    app.refresh_reminders()
    app._set_status("提醒已创建", "#16a34a")


def remove_reminder(app) -> None:
    selection = app.rem_tree.selection()
    if not selection:
        return
    try:
        app.api.delete_reminder(selection[0])
    except ApiError as exc:
        messagebox.showerror("删除失败", str(exc))
        return
    app.refresh_reminders()


def _poll_reminders(app) -> None:
    def worker() -> None:
        try:
            due = app.api.due_reminders()
        except ApiError:
            return
        for item in due:
            if item["id"] in app._reminder_seen:
                continue
            app._reminder_seen.add(item["id"])
            app.post(lambda value=item: app._show_reminder(value))

    threading.Thread(target=worker, daemon=True).start()
    app.root.after(20_000, app._poll_reminders)


def _show_reminder(app, item: dict) -> None:
    # 到点即算完成：先把状态落成 done 再刷新列表。
    # 以前没任何人调用 Store.finish_reminder，所以条目永远停在 pending，
    # 下一次轮询还会把它当“待触发”再取出来。
    try:
        app.api.finish_reminder(item["id"])
    except Exception:  # noqa: BLE001 - 标记失败不能挡住提醒本身
        pass
    app.refresh_reminders()
    if winsound is not None:
        try:
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:  # noqa: BLE001
            pass
    win = Toplevel(app.root)
    win.title("DXA 提醒")
    win.configure(bg=CARD)
    win.attributes("-topmost", True)
    win.geometry(dpi.size_box(360, 180))
    Label(win, text="⏰ 时间到了", bg=CARD, fg=ACCENT,
          font=("Microsoft YaHei", 12, "bold")).pack(pady=(18, 6))
    Label(win, text=item.get("text", ""), bg=CARD, fg="#111827",
          font=("Microsoft YaHei", 11), wraplength=dpi.px(320)).pack(pady=6)

    def snooze() -> None:
        try:
            app.api.snooze(item["id"], 5)
        except ApiError:
            pass
        app._reminder_seen.discard(item["id"])
        win.destroy()
        app.refresh_reminders()

    row = Frame(win, bg=CARD)
    row.pack(pady=10)
    Button(row, text="知道了", bg=ACCENT, fg="white", relief="flat", cursor="hand2",
           command=win.destroy).pack(side=LEFT, padx=6, ipadx=8)
    Button(row, text="5 分钟后提醒", relief="flat", bg="#f3f4f6", cursor="hand2",
           command=snooze).pack(side=LEFT, padx=6, ipadx=6)
    if app.cfg.get("tts_enabled", True):
        app.speak(f"提醒你：{item.get('text', '')}")
