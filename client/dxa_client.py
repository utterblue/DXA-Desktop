#!/usr/bin/env python3
"""DXA Windows 桌面客户端（Tkinter）。

单机版：模型与语音全部跑在本机，没有账号、没有服务端、没有设备控制。
界面保留对话、提醒备忘、自定义技能、历史，以及桌面置顶与托盘、
VAD 录音与超时保护、语音文字同步反馈、打断与重播、自定义唤醒词与免打扰。
"""
from __future__ import annotations

import queue
import random
import re
import sys
import traceback
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from tkinter import (
    BOTH, END, HORIZONTAL, LEFT, RIGHT, X, Button, Frame, Label, Menu, Scale,
    StringVar, Text, Tk, Toplevel, messagebox, ttk,
)

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR.parent) not in sys.path:
    sys.path.insert(0, str(BASE_DIR.parent))
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import version  # noqa: E402
import audio  # noqa: E402
import dialogs  # noqa: E402
import dpi  # noqa: E402
import tray  # noqa: E402
import hotkeys  # noqa: E402
import media  # noqa: E402
import store  # noqa: E402
import wake  # noqa: E402
from api import ApiError  # noqa: E402
from local_api import LocalApi  # noqa: E402

try:
    import keyboard  # type: ignore
except Exception:  # noqa: BLE001
    keyboard = None

try:
    import winsound  # type: ignore
except Exception:  # noqa: BLE001
    winsound = None

CLIENT_VERSION = version.APP_VERSION
ACCENT = "#2563eb"
MUTED = "#6b7280"
BG = "#f4f6fb"
CARD = "#ffffff"

INTENT_LABEL = {
    "time": "时间", "date": "日期", "reminder": "提醒", "reminder_list": "提醒列表",
    "reminder_help": "提醒帮助", "alarm": "闹钟", "countdown": "倒计时",
    "memo": "备忘", "memo_list": "备忘列表",
    "memo_done": "备忘完成", "memo_help": "备忘帮助", "custom_skill": "技能",
    "qa": "问答", "about": "介绍", "weather": "天气", "weather_help": "天气",
    "weather_error": "天气", "media": "媒体",
}


class DxaApp:
    def __init__(self, root: Tk, scale: float = 1.0):
        self.root = root
        # 高 DPI 缩放比（96 DPI = 1.0）：窗口/阈值换算都用它，测试里传 1.0 即老行为
        self.scale = float(scale or 1.0)
        self.cfg = store.load_config()
        # 单机版：没有服务端，数据直接落到本机 core（SQLite + 本地模型）
        self.api = LocalApi()
        self.recorder = audio.Recorder()
        # 唤醒采样用常驻单流：整机只开一次麦克风，避免每 3 秒开关设备
        self.wake_listener = audio.WakeListener()
        self.wake_energy = audio.EnergyGate()  # 自适应能量门控，稳态噪声不上传
        self.wake_gate = wake.LocalWakeGate()
        self.media = media.MediaPlayer(self.cfg.get("volume", 60), on_change=self._on_media_change)
        self.history: list[dict] = []
        self.conversation_id = self.cfg.get("conversation_id", "")
        self.last_answer = ""
        self.last_log_id = ""
        self.listening = False
        self._listen_epoch = 0
        self.speaking = False
        self._quitting = False
        # 「停止」用的回合令牌：每开一轮对话/播放 +1，旧回合的回调回来后发现令牌
        # 不匹配就直接丢弃（在途的识别/思考/播报都无法真正中断底层请求，只能作废）。
        self._turn = 0
        self._speak_seq = 0
        self._tray = None
        self._volume_job = None
        self._wake_thread: threading.Thread | None = None
        self._wake_running = False
        self._wake_paused = False
        self._wake_pause_until = 0.0
        self._wake_hit_at = 0.0
        self._mic_epoch = 0
        self._hotkey_handle = None
        self._tk_hotkey_seq = ""
        self.hotkey_ok = True
        self._speak_done = threading.Event()
        self._speak_done.set()
        self._reminder_seen: set[str] = set()
        self._ui_queue: "queue.Queue" = queue.Queue()
        self.caps: dict = {}
        self.tts_ready: bool | None = None

        root.title(f"小爱桌面助手 · DXA v{CLIENT_VERSION}")
        # 记住上次的窗口大小；没有记录时给一个更紧凑的默认值（原来 820x580 太大）。
        # minsize 放到 360x300：真正限制缩放的应该是布局，而不是一个写死的下限。
        # 两者都按 self.scale 等比放大：150% 屏上窗口的物理尺寸与 100% 屏视觉一致。
        remembered = str(self.cfg.get("win_size") or "")
        root.geometry(remembered if re.fullmatch(r"\d{3,4}x\d{3,4}", remembered)
                      else dpi.size_box(720, 520, self.scale))
        root.minsize(dpi.px(360, self.scale), dpi.px(300, self.scale))
        root.configure(bg=BG)
        root.bind("<Configure>", self._on_resize)
        root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.minimize_to_taskbar)
        self._bind_hotkeys()
        self.apply_local_prefs(initial=True)

        self.recorder.set_level_callback(self._on_level)
        # 单机版没有账号与登录：启动即用，模型与本机能力就是全部状态
        self.check_health()
        self._poll_reminders()
        self._poll_health()
        self._drain_ui_queue()

    # ------------------------------------------------------------------
    # 基础状态
    # ------------------------------------------------------------------
    def save(self) -> None:
        self.cfg["conversation_id"] = self.conversation_id
        self.cfg["volume"] = self.media.volume
        try:
            width, height = self.root.winfo_width(), self.root.winfo_height()
            if width > 300 and height > 240:  # 收起托盘时这两个值是 1，别写坏配置
                self.cfg["win_size"] = f"{width}x{height}"
        except Exception:  # noqa: BLE001
            pass
        store.save_config(self.cfg)

    def rebuild_api(self) -> None:
        """设置改动后重建本地数据层（模型地址、语音引擎换新实例）。"""
        self.api.apply_settings()

    def _set_status(self, text: str, color: str = MUTED) -> None:
        self.status_hint.configure(text=text, fg=color)

    # ------------------------------------------------------------------
    # 窄窗口适配：窗口缩小到一半时藏掉“次要”控件，而不是让它们被裁掉
    # ------------------------------------------------------------------
    def _toggle_pack(self, widget, visible: bool, **pack_kwargs) -> None:
        """按需 pack / pack_forget，重复调用无副作用。"""
        managed = bool(widget.winfo_manager())
        if visible and not managed:
            widget.pack(**pack_kwargs)
        elif not visible and managed:
            widget.pack_forget()

    def _on_resize(self, event) -> None:
        if event.widget is not self.root:
            return
        width = event.width
        if width == getattr(self, "_last_width", -1):
            return
        self._last_width = width
        # 阈值按“藏起来最不心疼”的顺序排：建议词 > 停止/重播 > 城市 > 模型名
        # 阈值本身也是 96 DPI 下量出来的，按同一比例换算，否则高 DPI 下会提前收起控件
        self._toggle_pack(self.suggest_row, width >= dpi.px(440, self.scale), side="top", fill=X,
                          padx=16, pady=(2, 0), before=self.media_bar)
        for button in (getattr(self, "stop_btn", None), getattr(self, "replay_btn", None)):
            if button is not None:
                self._toggle_pack(button, width >= dpi.px(560, self.scale),
                                  side=LEFT, padx=(6, 0), ipady=4)
        if hasattr(self, "status_city"):
            self._toggle_pack(self.status_city, width >= dpi.px(470, self.scale),
                              side=LEFT, padx=4)
        if hasattr(self, "model_label"):
            self._toggle_pack(self.model_label, width >= dpi.px(600, self.scale),
                              side=RIGHT, padx=4, after=self.pin_btn)

    def post(self, callback) -> None:
        """把 UI 更新投递到主线程执行（工作线程禁止直接操作 Tk）。"""
        self._ui_queue.put(callback)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:  # noqa: BLE001
                # 以前这里静默 pass，任何 UI 回调异常都会让界面停在旧状态且无提示，
                # 排查时完全看不到线索。保留界面存活，同时把堆栈打到控制台/日志。
                traceback.print_exc()
                try:
                    self._set_status("界面更新异常，请查看日志", "#dc2626")
                except Exception:  # noqa: BLE001
                    pass
        self.root.after(40, self._drain_ui_queue)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = self.root
        self.card = Frame(root, bg=CARD, highlightbackground="#e5e7eb", highlightthickness=1)
        self.card.pack(fill=BOTH, expand=True, padx=14, pady=12)

        title = Frame(self.card, bg="#f8fafc", height=42)
        title.pack(fill=X)
        title.pack_propagate(False)
        Label(title, text="DXA", bg=ACCENT, fg="white",
              font=("Microsoft YaHei", 9, "bold")).pack(side=LEFT, padx=(10, 6), pady=9)
        Label(title, text="小爱桌面助手", bg="#f8fafc", fg="#1f2937",
              font=("Microsoft YaHei", 10, "bold")).pack(side=LEFT)

        self.tab_chat = Button(title, text="对话", relief="flat", bg="#eff6ff", fg=ACCENT,
                               font=("Microsoft YaHei", 10, "bold"), cursor="hand2",
                               command=lambda: self.switch_tab("chat"))
        self.tab_rem = Button(title, text="提醒", relief="flat", bg="#f8fafc", fg=MUTED,
                              font=("Microsoft YaHei", 10), cursor="hand2",
                              command=lambda: self.switch_tab("reminders"))
        for tab in (self.tab_chat, self.tab_rem):
            tab.pack(side=LEFT, padx=2, pady=6)
        self.tab_chat.pack_configure(padx=(26, 2))

        self.pin_btn = Button(title, text="置顶", relief="flat", bg="#eff6ff", fg=ACCENT,
                              font=("Microsoft YaHei", 9), cursor="hand2",
                              command=self.toggle_topmost)
        self.pin_btn.pack(side=RIGHT, padx=8)
        self.model_label = Label(title, text=self._model_text(), bg="#f8fafc", fg=MUTED,
                                 font=("Microsoft YaHei", 8))
        self.model_label.pack(side=RIGHT, padx=4)

        self.body = Frame(self.card, bg=CARD)
        self.body.pack(fill=BOTH, expand=True)

        self.status_bar = Frame(self.card, bg="#fafbfc", height=28)
        self.status_bar.pack(side="bottom", fill=X, before=self.body)
        self.status_bar.pack_propagate(False)
        self.status_online = Label(self.status_bar, text="● 本地启动中", bg="#fafbfc", fg=MUTED,
                                   font=("Microsoft YaHei", 8), anchor="w", width=22)
        self.status_online.pack(side=LEFT, padx=10)
        self.status_hint = Label(self.status_bar, text="点击麦克风或按快捷键说话", bg="#fafbfc",
                                 fg=MUTED, font=("Microsoft YaHei", 8), anchor="w")
        self.status_hint.pack(side=LEFT, fill=X, expand=True)
        self.status_dnd = Label(self.status_bar, text="", bg="#fafbfc", fg="#d97706",
                                font=("Microsoft YaHei", 8))
        self.status_dnd.pack(side=LEFT, padx=4)
        self.status_city = Label(self.status_bar, text=self.cfg.get("city", "北京"), bg="#fafbfc",
                                 fg=MUTED, font=("Microsoft YaHei", 8), width=13, anchor="e")
        self.status_city.pack(side=LEFT, padx=4)
        Button(self.status_bar, text="更多 ▾", relief="flat", bg="#fafbfc", fg="#4b5563",
               font=("Microsoft YaHei", 8), cursor="hand2",
               command=self.show_more).pack(side=RIGHT, padx=6)

        self._build_chat()
        self._build_reminders()
        self._build_menu()
        self.switch_tab("chat")

    def _model_text(self) -> str:
        """顶部只显示当前模型：一眼能看出这句话是谁答的。"""
        model = str(self.api.settings.get("llm_model") or "未设置模型")
        return f"模型 {model}"

    def _build_chat(self) -> None:
        self.chat_view = Frame(self.body, bg=CARD)
        # 底部区域先占位，再让对话区扩展，避免 Text 请求高度把输入区挤没。
        self.bottom = Frame(self.chat_view, bg=CARD)
        self.bottom.pack(side="bottom", fill=X)

        self.media_bar = Frame(self.bottom, bg="#f8fafc", height=38)
        self.media_bar.pack(fill=X, padx=16)
        self.media_bar.pack_propagate(False)
        Button(self.media_bar, text="⏮", relief="flat", bg="#f8fafc", cursor="hand2",
               command=self.media_prev).pack(side=LEFT, padx=(2, 0))
        self.media_play_btn = Button(self.media_bar, text="▶", relief="flat", bg="#f8fafc",
                                     cursor="hand2", command=self.media_toggle)
        self.media_play_btn.pack(side=LEFT)
        Button(self.media_bar, text="⏭", relief="flat", bg="#f8fafc", cursor="hand2",
               command=self.media_next).pack(side=LEFT)
        self.media_label = Label(self.media_bar, text="未选择音乐目录", bg="#f8fafc", fg=MUTED,
                                 font=("Microsoft YaHei", 8), anchor="w")
        self.media_label.pack(side=LEFT, padx=8, fill=X, expand=True)
        Label(self.media_bar, text="音量", bg="#f8fafc", fg=MUTED,
              font=("Microsoft YaHei", 8)).pack(side=LEFT)
        self.volume_scale = Scale(self.media_bar, from_=0, to=100, orient=HORIZONTAL,
                                  bg="#f8fafc", highlightthickness=0, length=90, showvalue=False,
                                  command=self.media_volume)
        self.volume_scale.set(self.cfg.get("volume", 60))
        self.volume_scale.pack(side=LEFT, padx=(2, 6))

        self.suggest_row = Frame(self.bottom, bg=CARD)
        self.suggest_row.pack(side="top", fill=X, padx=16, pady=(2, 0), before=self.media_bar)
        self._render_suggestions(["现在几点了", "提醒我 10 分钟后喝水",
                                  "记一下：明天买牛奶", "我的备忘"])

        composer = Frame(self.bottom, bg=CARD, height=54)
        composer.pack(fill=X, padx=16, pady=(6, 10))
        composer.pack_propagate(False)
        self.composer = composer
        self.mic_btn = Button(composer, text="🎤", width=3, relief="solid", bg="#f8fafc",
                              font=("Segoe UI Emoji", 12), cursor="hand2",
                              command=self.toggle_listening)
        self.mic_btn.pack(side=LEFT, padx=(0, 8), ipady=2)
        self.entry = ttk.Entry(composer, font=("Microsoft YaHei", 10))
        self.entry.pack(side=LEFT, fill=X, expand=True, ipady=5)
        self.entry.bind("<Return>", lambda _: self.send_text())
        self.send_btn = Button(composer, text="发送", bg=ACCENT, fg="white", relief="flat",
                              font=("Microsoft YaHei", 10, "bold"), cursor="hand2",
                              command=self.send_text)
        self.send_btn.pack(side=LEFT, padx=(8, 0), ipady=4)
        self.stop_btn = Button(composer, text="停止", relief="flat", bg="#f3f4f6", fg="#374151",
                               font=("Microsoft YaHei", 9), cursor="hand2",
                               command=self.stop_all)
        self.stop_btn.pack(side=LEFT, padx=(6, 0), ipady=4)
        self.replay_btn = Button(composer, text="重播", relief="flat", bg="#f3f4f6", fg="#374151",
                                 font=("Microsoft YaHei", 9), cursor="hand2",
                                 command=self.replay_last)
        self.replay_btn.pack(side=LEFT, padx=(4, 0), ipady=4)

        self.chat_text = Text(self.chat_view, wrap="word", relief="flat", bg=CARD, fg="#1f2937",
                              font=("Microsoft YaHei", 10), padx=16, pady=12, spacing1=2,
                              spacing3=6, state="disabled", cursor="arrow")
        self.chat_text.pack(fill=BOTH, expand=True)
        for tag, color in (("user", "#111827"), ("ai", "#1d4ed8"), ("meta", "#9ca3af")):
            self.chat_text.tag_config(tag, foreground=color)
        self.chat_text.tag_config("intent", foreground="#059669", font=("Microsoft YaHei", 8))

    def _build_reminders(self) -> None:
        from reminder_panel import _build_reminders
        return _build_reminders(self)
    def _build_menu(self) -> None:
        self.menu = Menu(self.root, tearoff=0)
        self.menu.add_command(label="对话 / 历史", command=lambda: dialogs.open_history(self))
        self.menu.add_command(label="自定义技能", command=lambda: dialogs.open_skills(self))
        self.menu.add_command(label="提醒与备忘", command=lambda: dialogs.open_reminders(self))
        self.menu.add_separator()
        self.menu.add_command(label="设置", command=lambda: dialogs.open_settings(self))
        self.menu.add_command(label="清空当前对话", command=self.clear_chat)
        self.menu.add_separator()
        self.menu.add_command(label="上一回答：有帮助", command=lambda: self.feedback(True))
        self.menu.add_command(label="上一回答：没帮助", command=lambda: self.feedback(False))
        self.menu.add_separator()
        self.menu.add_command(label="最小化到托盘", command=self.minimize_to_taskbar)
        self.menu.add_command(label="退出 DXA", command=self.quit_app)

    # ------------------------------------------------------------------
    # 页签与状态栏
    # ------------------------------------------------------------------
    def switch_tab(self, name: str) -> None:
        for view in (self.chat_view, self.rem_view):
            view.pack_forget()
        target = {"chat": self.chat_view, "reminders": self.rem_view}[name]
        target.pack(fill=BOTH, expand=True)
        for tab, key in ((self.tab_chat, "chat"), (self.tab_rem, "reminders")):
            active = key == name
            tab.configure(bg="#eff6ff" if active else "#f8fafc",
                          fg=ACCENT if active else MUTED)
        if name == "reminders":
            self.refresh_reminders()

    def show_more(self) -> None:
        # 单机版没有账号入口，菜单只做弹出，不再改写登录/退出那一项
        try:
            self.menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())
        finally:
            self.menu.grab_release()

    def append(self, tag: str, text: str) -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.insert(END, text, tag)
        self.chat_text.see(END)
        self.chat_text.configure(state="disabled")

    def clear_chat(self) -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.delete("1.0", END)
        self.chat_text.configure(state="disabled")
        self.history.clear()
        self.conversation_id = ""
        self.save()
        self.append("meta", "已清空当前对话。\n")

    # ------------------------------------------------------------------
    # 偏好
    # ------------------------------------------------------------------
    def apply_local_prefs(self, initial: bool = False) -> None:
        self.root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        self.pin_btn.configure(bg="#eff6ff" if self.cfg.get("topmost") else "#f8fafc",
                               fg=ACCENT if self.cfg.get("topmost") else MUTED)
        self.status_city.configure(text=self.cfg.get("city") or "未设城市")
        if store.in_dnd(self.cfg):
            self.status_dnd.configure(text="免打扰")
        else:
            self.status_dnd.configure(text="")
        if not initial:
            self._bind_hotkeys()
            self._sync_media_dir()
        if self.cfg.get("wake_enabled"):
            self._start_wake_loop()
        else:
            self._stop_wake_loop()
        self.model_label.configure(text=self._model_text())

    def toggle_topmost(self) -> None:
        self.cfg["topmost"] = not bool(self.cfg.get("topmost", True))
        self.apply_local_prefs()
        self.save()

    def _sync_media_dir(self) -> None:
        directory = self.cfg.get("music_dir", "")
        if directory and Path(directory).exists():
            files = self.media.load_directory(directory)
            self.media_label.configure(
                text=f"音乐库：{len(files)} 首" if files else "音乐目录为空（支持 wav/mp3）")
        else:
            self.media_label.configure(text="未指定音乐目录（设置 → 界面里可选）")

    # ------------------------------------------------------------------
    # 语音输入
    # ------------------------------------------------------------------
    def toggle_listening(self) -> None:
        if self.listening:
            epoch = self._listen_epoch
            self._set_status("正在结束录音…")
            self.recorder.stop()
            # 看门狗：1.5 秒内回调未回来则强制恢复界面，绝不永久卡住
            self.root.after(1500, lambda: self._check_stop_watchdog(epoch))
            return
        if self.speaking:
            self.stop_speaking()
        if not self.recorder.available:
            messagebox.showwarning(
                "无法录音",
                "当前环境未安装 sounddevice，无法使用麦克风。\n"
                "仍可直接输入文字发送指令。")
            return
        if not self._wait_mic_free():
            self._set_status("麦克风正被唤醒检测占用，请稍后再试", "#d97706")
            return
        self._turn += 1
        token = self._turn
        self._listen_epoch += 1
        self.listening = True
        self.mic_btn.configure(text="■", bg="#dc2626", fg="white")
        self._set_status("正在准备麦克风…", "#d97706")
        started = self.recorder.start(
            lambda wav, error, t=token: self._on_record_done(wav, error, t),
            max_seconds=15, silence_ms=800, auto_stop=True,
            device=self.cfg.get("input_device"), open_timeout=6.0)
        if not started:
            self.listening = False
            self.mic_btn.configure(text="🎤", bg="#f8fafc", fg="#000000")

    def _check_stop_watchdog(self, epoch: int) -> None:
        """停止后回调未回来则强制复位界面，并记录一次诊断状态。"""
        if epoch != self._listen_epoch or not self.listening:
            return
        self.recorder.cancel()
        self.listening = False
        self.mic_btn.configure(text="🎤", bg="#f8fafc", fg="#000000")
        self._set_status("录音已终止（设备无响应），请再试一次或换用其他麦克风", "#d97706")

    def _on_level(self, level: float) -> None:
        bar = "▁▂▃▄▅▆▇"[:1 + int(level * 6)]
        self.post(lambda: self._set_status(f"正在聆听 {bar * 6}", "#dc2626"))

    def _on_record_done(self, wav: bytes | None, error: str, token: int | None = None) -> None:
        def finish() -> None:
            if token is not None and token != self._turn:
                return  # 这一轮已被「停止」作废，录音结果直接丢掉
            self.listening = False
            self._listen_epoch += 1
            self.mic_btn.configure(text="🎤", bg="#f8fafc", fg="#000000")
            if not wav:
                self._set_status(error or "没有录到声音", "#d97706")
                detail = getattr(self.recorder, "last_diagnostic", "")
                if detail:
                    self.append("meta", detail + "\n")
                self._resume_wake()
                return
            self._wake_paused = True
            self._wake_pause_until = time.time() + 60
            self._set_status("正在识别…")
            threading.Thread(target=self._recognize_worker, args=(wav, token), daemon=True).start()
        self.post(finish)

    def _recognize_worker(self, wav: bytes, token: int | None = None) -> None:
        try:
            result = self.api.recognize(wav)
            text = (result.get("text") or "").strip()
        except ApiError as exc:
            detail, status = str(exc), exc.status
            if token is not None and token != self._turn:
                return
            self.post(self._resume_wake)
            self.post(lambda msg=detail: self._on_voice_error(msg, status))
            return
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}"
            if token is not None and token != self._turn:
                return
            self.post(self._resume_wake)
            self.post(lambda msg=detail: self._on_voice_error(msg, 0))
            return
        if token is not None and token != self._turn:
            return  # 识别期间按了「停止」：结果丢弃，也不再进入思考
        if not text:
            self.post(self._resume_wake)
            self.post(lambda: self._set_status("没有识别到内容", "#d97706"))
            return
        self.post(lambda: self._ask(text, token))

    def send_text(self) -> None:
        text = self.entry.get().strip()
        if not text:
            self.mic_btn.focus_set()
            return
        self.entry.delete(0, END)
        self._ask(text)

    # ------------------------------------------------------------------
    # 问答
    # ------------------------------------------------------------------
    def _ask(self, text: str, token: int | None = None) -> None:
        if token is not None and token != self._turn:
            return
        if token is None:
            self._turn += 1
            token = self._turn
        self.suggest_row.pack_forget()
        self.append("user", f"我：{text}\n")
        self._set_status("正在思考…")
        self._wake_paused = True
        self._wake_pause_until = time.time() + 60
        threading.Thread(target=self._ask_worker, args=(text, token), daemon=True).start()

    def _ask_worker(self, text: str, token: int) -> None:
        try:
            result = self.api.ask(text, conversation_id=self.conversation_id,
                                  history=self.history[-6:])
        except ApiError as exc:
            if token != self._turn:
                return
            # 注意：except ... as exc 在代码块结束时会删掉 exc，延迟回调里再引用会
            # 抛 NameError 并被 UI 队列吞掉，界面就永远停在“正在思考…”。
            error = ApiError(str(exc), exc.status)
            self.post(lambda err=error: self._on_ask_error(text, err))
            return
        except Exception as exc:  # noqa: BLE001 - 任何异常都要让用户看到
            if token != self._turn:
                return
            message = f"{type(exc).__name__}: {exc}"
            self.post(lambda msg=message: self._on_ask_error(text, ApiError(msg)))
            return
        if token != self._turn:
            return
        self.post(lambda: self._on_answer(result, text, token))

    def _on_answer(self, result: dict, text: str, token: int | None = None) -> None:
        if token is not None and token != self._turn:
            return  # 思考期间按了「停止」：答案不落屏也不播报
        answer = result.get("text", "")
        answer = result.get("text", "")
        self.last_answer = answer
        self.last_log_id = result.get("log_id", "")
        self.conversation_id = result.get("conversation_id") or self.conversation_id
        self.cfg["conversation_id"] = self.conversation_id
        intent = result.get("intent", "qa")
        tag = INTENT_LABEL.get(intent, intent)
        latency = result.get("latency_ms", 0)
        self.append("ai", f"DXA：{answer}\n")
        extra = f"  [{tag} · {latency}ms]"
        children = result.get("suggestions") or []
        if children:
            extra += "  可继续问：" + " / ".join(children[:2])
        self.append("intent", extra + "\n")

        self.history.extend([
            {"role": "user", "content": text},
            {"role": "assistant", "content": answer},
        ])
        self.history = self.history[-20:]
        self._set_status("就绪")

        media_action = result.get("media_action")
        if media_action:
            self._run_media_action(media_action)
        if result.get("reminder"):
            self.refresh_reminders()
        if result.get("memo"):
            self.refresh_reminders()

        if result.get("suggestions"):
            self._render_suggestions(result["suggestions"])

        if self.cfg.get("tts_enabled", True):
            self.speak(answer)
        self._resume_wake()

    def _on_ask_error(self, text: str, exc: ApiError) -> None:
        answer = self._offline_answer(text, exc)
        self.append("ai", f"DXA：{answer}\n")
        self._resume_wake()
        self._set_status("本机回答失败", "#d97706")
        fix = messagebox.askyesno(
            "回答失败",
            f"{exc}\n\n是否打开设置检查模型地址与模型名？")
        if fix:
            dialogs.open_settings(self)

    def _on_voice_error(self, message: str, status: int) -> None:
        self._set_status(f"识别失败：{message}", "#d97706")
        messagebox.showwarning(
            "语音识别不可用",
            f"{message}\n\n"
            "• 用全量版（内置本地识别，离线可用）；\n"
            "• 或在「设置 → 语音」把识别方式改成 online 并填支持 "
            "/audio/transcriptions 的地址。\n"
            "文字输入不受影响。")

    def _offline_answer(self, text: str, exc: ApiError) -> str:
        """本机没配好模型时的兜底：至少把时间这类确定性信息答出来。"""
        if any(key in text for key in ("时间", "几点", "日期", "星期")):
            return datetime.now().strftime("%Y-%m-%d %H:%M") + "（本地时间）"
        return f"这一句没能答上来：{exc}"

    def _render_suggestions(self, items: list[str]) -> None:
        for widget in self.suggest_row.winfo_children():
            widget.destroy()
        for item in items[:4]:
            Button(self.suggest_row, text=item, relief="flat", bg="#f3f4f6", fg="#374151",
                   font=("Microsoft YaHei", 8), cursor="hand2", padx=8,
                   command=lambda value=item: self._ask(value)).pack(side=LEFT, padx=(0, 6))
        if not self.suggest_row.winfo_ismapped():
            self.suggest_row.pack(side="top", fill=X, padx=16, pady=(2, 0), before=self.media_bar)

    def feedback(self, helpful: bool) -> None:
        if not self.last_log_id:
            messagebox.showinfo("提示", "还没有可反馈的回答")
            return
        try:
            self.api.feedback(self.last_log_id, helpful)
        except ApiError as exc:
            messagebox.showerror("反馈失败", str(exc))
            return
        self._set_status("感谢反馈，已记录", "#16a34a")

    # ------------------------------------------------------------------
    # 语音播报
    # ------------------------------------------------------------------
    def speak(self, text: str) -> None:
        if store.in_dnd(self.cfg):
            self._set_status("免打扰时段，已跳过语音播报", "#d97706")
            self._speak_done.set()
            return
        if self.tts_ready is False:
            self._set_status("本机语音合成不可用，本轮仅显示文字", "#d97706")
            self._speak_done.set()
            return
        if not hasattr(self, "_tts_player"):
            self._tts_player = audio.AudioPlayer()
        # 每次播报一个序号：停止或重播后旧 worker 的循环/收尾看到序号变了就自己退出。
        # 以前只用一个布尔 speaking，重播时旧线程看到 True 会继续播，两段声音叠在一起。
        self._speak_seq += 1
        seq = self._speak_seq
        self._speak_done.clear()
        self.speaking = True
        self.stop_btn.configure(bg="#fee2e2", fg="#b91c1c")

        def alive() -> bool:
            return self.speaking and seq == self._speak_seq

        def wait_segment(data: bytes, media_type: str) -> None:
            player = self._tts_player
            if not player.play(data, media_type, self.cfg.get("volume", 70)):
                return
            limit = audio.wav_duration(data) if data[:4] == b"RIFF" else 0
            started = time.time()
            while alive():
                length = player.length()
                position = player.position()
                if length > 0 and position >= max(0, length - 120):
                    return
                if limit and time.time() - started > limit + 0.6:
                    return
                if not limit and time.time() - started > 30:
                    return
                time.sleep(0.08)

        def worker() -> None:
            try:
                try:
                    info = self.api.get("/api/v1/voice/stream", {"text": text[:1000]}, timeout=15)
                    segments = info.get("segments") or []
                except ApiError:
                    segments = []
                if not segments:
                    segments = [{"url": "/api/v1/voice/synthesize?text=" +
                                        urllib.parse.quote(text[:300])}]
                for segment in segments[:6]:
                    if not alive():
                        break
                    data = self.api.download(segment["url"], timeout=30)
                    if not data:
                        continue
                    media_type = "audio/wav" if data[:4] == b"RIFF" else "audio/mpeg"
                    wait_segment(data, media_type)
            except Exception:  # noqa: BLE001
                pass
            finally:
                self.post(lambda s=seq: self._tts_finished(s))

        threading.Thread(target=worker, daemon=True).start()

    def stop_speaking(self) -> None:
        """只停播报（含重播）：序号一加，旧 worker 与播放同时作废。"""
        self._speak_seq += 1
        self.speaking = False
        if hasattr(self, "_tts_player"):
            self._tts_player.stop()
        self._tts_finished(None)

    def stop_all(self) -> None:
        """「停止」按钮：聆听 / 识别 / 思考 / 播报（含重播）全流程立即停下。

        在途的 HTTP 与本地推理没法真的杀线程，但回合令牌一变，它们回来也会被丢弃，
        不会再落屏、播报或弹窗。
        """
        self._turn += 1
        cancelled_something = False
        if self.listening:
            self._listen_epoch += 1
            try:
                self.recorder.cancel()
            except Exception:  # noqa: BLE001
                pass
            self.listening = False
            self.mic_btn.configure(text="🎤", bg="#f8fafc", fg="#000000")
            cancelled_something = True
        if self.speaking:
            cancelled_something = True
        self.stop_speaking()
        self._set_status("已停止" if cancelled_something else "已停止当前回合",
                         "#64748b")
        if not self.listening:
            self._resume_wake()

    def _tts_finished(self, seq: int | None = None) -> None:
        # 旧播报的收尾（seq 对不上）不能把新播报的状态清掉
        if seq is not None and seq != self._speak_seq:
            return
        self.speaking = False
        self.stop_btn.configure(bg="#f3f4f6", fg="#374151")
        self._speak_done.set()

    def replay_last(self) -> None:
        if not self.last_answer:
            self._set_status("还没有可重播的回答", "#d97706")
            return
        # 播报完成前重复点「重播」无效：不重启、不叠加
        if self.speaking:
            return
        self.speak(self.last_answer)

    # ------------------------------------------------------------------
    # 提醒
    # ------------------------------------------------------------------
    def refresh_reminders(self) -> None:
        from reminder_panel import refresh_reminders
        return refresh_reminders(self)
    def _fill_reminders(self, rows: list[dict], memos: list[dict]) -> None:
        from reminder_panel import _fill_reminders
        return _fill_reminders(self, rows, memos)
    def add_reminder(self) -> None:
        from reminder_panel import add_reminder
        return add_reminder(self)
    def remove_reminder(self) -> None:
        from reminder_panel import remove_reminder
        return remove_reminder(self)
    def _poll_reminders(self) -> None:
        from reminder_panel import _poll_reminders
        return _poll_reminders(self)
    def _show_reminder(self, item: dict) -> None:
        from reminder_panel import _show_reminder
        return _show_reminder(self, item)
    # ------------------------------------------------------------------
    # 媒体
    # ------------------------------------------------------------------
    def _on_media_change(self, state: dict) -> None:
        def update() -> None:
            self.media_play_btn.configure(text="⏸" if state.get("playing") else "▶")
            track = state.get("track") or "未播放"
            total = len(state.get("playlist") or [])
            self.media_label.configure(text=f"{track}" + (f"（{total} 首）" if total else ""))
        self.post(update)

    def _run_media_action(self, action: dict) -> None:
        if action.get("action") == "play" and not self.media.playlist:
            if not self.cfg.get("music_dir"):
                self._set_status("未配置音乐目录，请在设置中指定", "#d97706")
                return
            self.media.load_directory(self.cfg["music_dir"])
        act = action.get("action")
        if act == "play":
            self.media.play()
        elif act == "pause":
            self.media.pause()
        elif act == "next":
            self.media.next()
        elif act == "prev":
            self.media.prev()
        elif act == "volume":
            value = action.get("value", 60)
            self.volume_scale.set(value)
            self.media.set_volume(int(value))

    def media_toggle(self) -> None:
        if not self.media.playlist and self.cfg.get("music_dir"):
            self.media.load_directory(self.cfg["music_dir"])
        if not self.media.playlist:
            messagebox.showinfo("提示", "请先在设置中指定音乐目录（支持 wav/mp3）")
            return
        self.media.toggle()

    def media_next(self) -> None:
        self.media.next()

    def media_prev(self) -> None:
        self.media.prev()

    def media_volume(self, value) -> None:
        # 滑块拖动时 command 每格都会触发；调音量要重新解码整段 PCM 再重播，
        # 所以攒 180ms 再落地，避免拖一下卡半秒。
        self._pending_volume = int(float(value))
        if self._volume_job is not None:
            try:
                self.root.after_cancel(self._volume_job)
            except Exception:  # noqa: BLE001
                pass
        self._volume_job = self.root.after(180, self._apply_media_volume)

    def _apply_media_volume(self) -> None:
        self._volume_job = None
        self.media.set_volume(getattr(self, "_pending_volume", self.media.volume))

    # ------------------------------------------------------------------
    # 在线状态
    # ------------------------------------------------------------------
    def check_health(self) -> None:
        def worker() -> None:
            try:
                info = self.api.health()
            except ApiError:
                self.post(lambda: self.status_online.configure(
                    text="● 本地数据层异常", fg="#dc2626"))
                return
            version = info.get("version", "")
            self.post(lambda: self.status_online.configure(
                text=f"● 本地运行 · v{version}", fg="#16a34a"))
            try:
                caps = self.api.capabilities()
                self.caps = caps
                self.tts_ready = bool(caps.get("tts"))
            except Exception:  # noqa: BLE001 - 能力探测失败不影响聊天
                pass
            if not str(self.api.settings.get("llm_base") or "").strip():
                # 发布版默认不连本机 Ollama，第一次用必须显式配一次在线服务
                self.post(lambda: self._set_status(
                    "尚未配置模型服务：点右上「更多 ▾」→ 设置里填地址与模型", "#d97706"))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_health(self) -> None:
        """每 60 秒刷新一次在线标记：单机版只看本地数据层是否可用。"""
        self.check_health()
        self.root.after(60_000, self._poll_health)

    # ------------------------------------------------------------------
    # 唤醒词与快捷键
    # ------------------------------------------------------------------
    def _bind_hotkeys(self) -> None:
        """按设置中的组合键注册全局快捷键，并在窗口内绑定同一组合作为兜底。"""
        spec = hotkeys.normalize(self.cfg.get("hotkey") or "Alt+V") or "Alt+V"
        self.cfg["hotkey"] = spec
        if self._tk_hotkey_seq:
            try:
                self.root.unbind(self._tk_hotkey_seq)
            except Exception:  # noqa: BLE001
                pass
            self._tk_hotkey_seq = ""
        seq = hotkeys.to_tk(spec)
        if seq:
            try:
                self.root.bind(seq, lambda _event: self.toggle_listening())
                self._tk_hotkey_seq = seq
            except Exception:  # noqa: BLE001
                self._tk_hotkey_seq = ""
        if self._hotkey_handle is not None and keyboard is not None:
            try:
                keyboard.remove_hotkey(self._hotkey_handle)
            except Exception:  # noqa: BLE001
                pass
            self._hotkey_handle = None
        if keyboard is None:
            # 没有 keyboard 库时仍可在窗口内使用，不视为失败
            self.hotkey_ok = True
            return
        try:
            self._hotkey_handle = keyboard.add_hotkey(
                hotkeys.to_keyboard(spec), lambda: self.post(self.toggle_listening))
            self.hotkey_ok = True
        except Exception:  # noqa: BLE001 - 组合键被占用或无权限
            self._hotkey_handle = None
            self.hotkey_ok = False

    WAKE_ACKS = ("我在", "诶", "在呢")
    WAKE_CHUNK_SECONDS = 3.0

    def _start_wake_loop(self) -> None:
        """启动常驻唤醒监听：整机只打开一次麦克风，按 3 秒切块做唤醒判定。

        旧实现每轮都开/关一次设备（约 1200 次/小时），会让内核态音频驱动
        长期处于过渡态；常驻单流把开关次数降到个位数级别。
        """
        if not self.cfg.get("wake_enabled"):
            return
        if not self.wake_listener.available or self.wake_listener.active:
            return
        started = self.wake_listener.start(
            self._on_wake_chunk,
            chunk_seconds=self.WAKE_CHUNK_SECONDS,
            device=self.cfg.get("input_device"),
            open_timeout=6.0,
            on_state=self._on_wake_state)
        if not started:
            self._set_status("无法启动唤醒监听", "#d97706")

    def _on_wake_chunk(self, pcm: bytes, rate: int) -> None:
        """唤醒采样块回调（在采样线程里）：静音与自播片段一律不上传。"""
        if not self.cfg.get("wake_enabled"):
            return
        if self.listening or self.speaking:
            return  # 自己在说话/播报时丢掉，避免把自己的回声当成唤醒词
        if self._wake_paused and time.time() < self._wake_pause_until:
            return
        if not self.wake_energy.accept(pcm):
            return  # 静音/稳态噪声直接丢，别让识别器白跑
        wav = audio.wav_from_pcm(pcm, rate)
        if self.cfg.get("wake_local_gate", True):
            # False=本地判定无需上传；None=无本地模型，回退云端检测
            if self.wake_gate.detect(wav) is False:
                return
        try:
            result = self.api.wake_check(self.cfg.get("wake_word", "小爱同学"), wav)
        except ApiError:
            return
        except Exception:  # noqa: BLE001 - 唤醒失败不能影响主流程
            return
        if result.get("matched"):
            heard = result.get("text", "")
            command = result.get("command", "")
            self.post(lambda h=heard, c=command: self._on_wake_hit(h, c))

    def _on_wake_state(self, paused: bool, message: str) -> None:
        """采样器状态变化：锁屏让路 / 设备异常时如实告诉用户。"""
        if paused and message:
            self.post(lambda m=message: self._set_status(m, "#64748b"))
        elif not paused:
            self.post(lambda: self._set_status("就绪"))

    def _wait_mic_free(self, timeout: float = 3.0) -> bool:
        """切换为手动聆听时，先让唤醒采样释放麦克风。"""
        if not self.wake_listener.active:
            return True
        self._mic_epoch += 1
        self.wake_listener.stop(timeout=timeout)
        return not self.wake_listener.active

    def _stop_wake_loop(self) -> None:
        """关掉唤醒监听（关闭开关、退出程序或换设备时调用）。"""
        self._wake_running = False
        try:
            self.wake_listener.stop()
        except Exception:  # noqa: BLE001
            pass

    def _on_wake_hit(self, heard: str, command: str = "") -> None:
        if self.listening or self.speaking:
            return
        now = time.time()
        if now - self._wake_hit_at < 1.5:
            return
        self._wake_hit_at = now
        self._wake_paused = True
        self._wake_pause_until = now + 45
        self._set_status(f"已唤醒（{heard}）", "#16a34a")
        if not store.in_dnd(self.cfg):
            try:
                self.root.deiconify()
                self.root.lift()
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=self._wake_conversation, args=(command,), daemon=True).start()

    def _wake_conversation(self, command: str = "") -> None:
        """像音箱一样先答应一声「我在」，再收音等待指令。"""
        ack = random.choice(self.WAKE_ACKS)
        spoken = False
        if self.cfg.get("tts_enabled", True) and not store.in_dnd(self.cfg) \
                and self.tts_ready is not False:
            started = threading.Event()

            def ack_worker() -> None:
                self._speak_done.clear()
                started.set()
                self.speak(ack)

            self.post(ack_worker)
            started.wait(2.0)
            self._speak_done.wait(8.0)
            spoken = True
        if not spoken:
            self.post(self._beep)
            time.sleep(0.25)
        else:
            time.sleep(0.12)
        cmd = (command or "").strip(" ，。,.!?！？、")
        if len(cmd) >= 2:
            self.post(lambda: self._ask(cmd))
        else:
            self.post(self.toggle_listening)

    def _beep(self) -> None:
        if winsound is not None:
            try:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:  # noqa: BLE001
                pass

    def _resume_wake(self) -> None:
        self._wake_paused = False
        self._start_wake_loop()  # 手动录音/播报期间释放过麦克风，这里重新常驻

    # ------------------------------------------------------------------
    # 最小化与退出
    # ------------------------------------------------------------------
    def _ensure_tray(self) -> None:
        """首次最小化时创建右下角托盘图标（ctypes 实现，不依赖 pystray/Pillow）。"""
        if getattr(self, "_tray", None) is not None:
            return
        try:
            icon = tray.TrayIcon(
                f"DXA 桌面语音助手 v{CLIENT_VERSION}",
                on_show=lambda: self.post(self.show_window),
                on_quit=lambda: self.post(self.quit_app),
            )
            icon.start()
            self._tray = icon
        except Exception:  # noqa: BLE001 - 托盘失败不影响主功能
            self._tray = None

    def minimize_to_taskbar(self) -> None:
        """关闭窗口 = 收进右下角托盘，而不是退出。

        以前只调 root.iconify() 进任务栏，用户要的是「点 X 后缩到右下角通知区」：
        这里隐藏窗口并在通知区放一个托盘图标，左键点图标恢复，右键出
        「显示主界面 / 退出 DXA」。
        """
        self._ensure_tray()
        try:
            self.root.withdraw()
        except Exception:  # noqa: BLE001
            self.root.iconify()
        self._set_status("已收进右下角托盘，点托盘图标可恢复窗口")

    def show_window(self) -> None:
        self.root.deiconify()
        try:
            self.root.state("normal")
        except Exception:  # noqa: BLE001
            pass
        self.root.lift()
        self.root.focus_force()

    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._wake_running = False
        if getattr(self, "_tray", None) is not None:
            try:
                self._tray.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._tray = None
        try:
            self.recorder.cancel()
        except Exception:  # noqa: BLE001
            pass
        self._stop_wake_loop()
        self.media.stop()
        if hasattr(self, "_tts_player"):
            self._tts_player.cleanup()
        if keyboard is not None:
            try:
                keyboard.unhook_all_hotkeys()
            except Exception:  # noqa: BLE001
                pass
        self.save()
        self.root.destroy()


def main() -> None:
    if "--selftest" in sys.argv:
        # 窗口程序没有控制台：把模型/识别/合成的探测结果写进文件，便于排查打包问题
        import selftest
        sys.exit(selftest.run())
    # 必须在 Tk() 之前声明 DPI 感知，否则 Tk 只能拿到 96 DPI 的虚拟坐标，
    # 界面画好后被 Windows 整窗位图放大，中文字就发虚。
    aware = dpi.enable_dpi_awareness()
    root = Tk()
    scale = dpi.detect_scale(root)
    dpi.apply_scaling(root, scale)
    app = DxaApp(root, scale)
    app._start_wake_loop()
    root.mainloop()


if __name__ == "__main__":
    main()