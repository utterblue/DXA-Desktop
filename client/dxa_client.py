#!/usr/bin/env python3
"""DXA Windows 桌面客户端（Tkinter）。

功能对齐《软件开发任务书》客户端章节：
多用户/手机验证码登录、多账号切换、首次配置、桌面置顶与托盘、VAD 录音与
超时保护、语音文字同步反馈、打断与重播、局域网设备控制、历史、离线降级、
自定义唤醒词与免打扰、声纹档案、提醒备忘与媒体控制。
"""
from __future__ import annotations

import queue
import random
import sys
import traceback
import webbrowser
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

try:
    import pystray  # type: ignore
    from PIL import Image, ImageDraw  # type: ignore
except Exception:  # noqa: BLE001
    pystray = None
    Image = ImageDraw = None

CLIENT_VERSION = version.APP_VERSION
ACCENT = "#2563eb"
MUTED = "#6b7280"
BG = "#f4f6fb"
CARD = "#ffffff"

INTENT_LABEL = {
    "time": "时间", "calendar": "日历", "weather": "天气", "calculate": "计算",
    "convert": "换算", "translate": "翻译", "device": "设备", "device_status": "设备状态",
    "scene": "场景", "reminder": "提醒", "memo": "备忘", "media": "媒体",
    "traffic": "路况", "restriction": "限行", "find_phone": "找手机",
    "encyclopedia": "百科", "qa": "问答", "custom_skill": "技能", "wake": "唤醒",
}


DEV_TYPE_LABELS = {
    "light": "灯光", "ac": "空调", "purifier": "空气净化器", "robot": "扫地机器人",
    "tv": "电视", "curtain": "窗帘", "humidifier": "加湿器", "switch": "开关/插座",
    "fan": "风扇", "water_heater": "热水器", "speaker": "音箱",
}


class DxaApp:
    def __init__(self, root: Tk):
        self.root = root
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
        self.tray_icon = None
        self._quitting = False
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
        self._profile_synced_at = 0.0
        self._auth_prompt_at = 0.0
        self._reminder_seen: set[str] = set()
        self._selected_device: str = ""
        self._ui_queue: "queue.Queue" = queue.Queue()
        self.caps: dict = {}
        self.tts_ready: bool | None = None

        root.title(f"小爱桌面助手 · DXA v{CLIENT_VERSION}")
        root.geometry("820x580")
        root.minsize(700, 500)
        root.configure(bg=BG)
        root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self._bind_hotkeys()
        self.apply_local_prefs(initial=True)

        self.recorder.set_level_callback(self._on_level)
        if not self.cfg.get("token"):
            # 单机版没有账号，首次运行直接把本机标记为“已登录”，不再弹登录窗口
            self.cfg["token"] = "local"
            store.save_config(self.cfg)
        if self.cfg.get("token"):
            self.check_health()
            # 启动、联网后就与服务端资料对齐（城市/区县编码），网页端改过城市也能同步回本机
            self._sync_profile_background(notify=True)
        else:
            self.root.after(300, lambda: dialogs.open_login(self))
        self._poll_reminders()
        self._poll_health()
        self._drain_ui_queue()

    # ------------------------------------------------------------------
    # 基础状态
    # ------------------------------------------------------------------
    def save(self) -> None:
        self.cfg["conversation_id"] = self.conversation_id
        self.cfg["volume"] = self.media.volume
        store.save_config(self.cfg)

    def _store_tokens(self, token: str, refresh: str) -> None:
        self.cfg["token"] = token
        self.cfg["refresh_token"] = refresh
        store.update_active_account(self.cfg)

    def rebuild_api(self) -> None:
        """设置改动后重建本地数据层（模型地址、语音引擎换新实例）。"""
        self.api.apply_settings()

    def _set_status(self, text: str, color: str = MUTED) -> None:
        self.status_hint.configure(text=text, fg=color)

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
        self.account_label = Label(title, text=self._account_text(), bg="#f8fafc", fg=MUTED,
                                   font=("Microsoft YaHei", 8))
        self.account_label.pack(side=RIGHT, padx=4)

        self.body = Frame(self.card, bg=CARD)
        self.body.pack(fill=BOTH, expand=True)

        self.status_bar = Frame(self.card, bg="#fafbfc", height=28)
        self.status_bar.pack(side="bottom", fill=X, before=self.body)
        self.status_bar.pack_propagate(False)
        self.status_online = Label(self.status_bar, text="● 离线", bg="#fafbfc", fg="#dc2626",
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

    def _account_text(self) -> str:
        """单机版没有账号，这里显示当前用的模型，一眼能看出接的是哪个。"""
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
        self._render_suggestions(["现在几点了", "今天天气怎么样", "把客厅空调调到 26 度", "设置 7 点闹钟"])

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
                               command=self.stop_speaking)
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
        self.chat_text.tag_config("speaker", foreground="#b45309", font=("Microsoft YaHei", 8))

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
        self.menu.add_command(label="隐藏到系统托盘", command=self.hide_to_tray)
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
    # 登录 / 账号
    # ------------------------------------------------------------------
    def on_login(self, result: dict) -> None:
        self.cfg["token"] = result.get("access_token", "")
        self.cfg["refresh_token"] = result.get("refresh_token", "")
        self.cfg["user"] = result.get("user") or {}
        self.rebuild_api()
        self.sync_profile()
        store.remember_account(self.cfg)
        self.save()
        self.apply_local_prefs()
        self.account_label.configure(text=self._account_text())
        self.status_online.configure(text="● 在线 · 已连接", fg="#16a34a")
        self.history.clear()
        self.conversation_id = ""
        name = (result.get("user") or {}).get("username", "")
        self.append("meta", f"\n已登录：{name}\n")
        if not self.cfg.get("setup_done"):
            dialogs.open_setup(self)
        self.check_health()
        self._sync_media_dir()

    PROFILE_KEYS = ("city", "city_code", "language", "voice", "wake_word",
                    "hotkey", "dnd_start", "dnd_end", "child_mode")

    def _sync_profile_background(self, notify: bool = False) -> None:
        threading.Thread(target=self._sync_profile_safe, args=(notify,), daemon=True).start()

    def _sync_profile_safe(self, notify: bool = False) -> None:
        """后台双向同步：先上传本机待同步修改，再拉取服务端最新资料。"""
        try:
            if self.cfg.get("profile_dirty") and not self._push_pending_profile():
                return
            changed = self.sync_profile()
        except Exception:  # noqa: BLE001 - 后台同步失败不影响使用
            return
        if changed:
            self.post(self.apply_local_prefs)
            self.post(self.save)
            if notify:
                self.post(lambda: self._announce_profile_sync(changed))
        self._profile_synced_at = time.time()

    def _apply_profile_fields(self, profile: dict) -> dict:
        changed: dict = {}
        for key in self.PROFILE_KEYS:
            if key in profile and profile[key] is not None:
                value = profile[key]
                if self.cfg.get(key) != value:
                    changed[key] = value
                self.cfg[key] = value
        if profile.get("common_places") is not None \
                and profile["common_places"] != self.cfg.get("common_places"):
            changed["common_places"] = profile["common_places"]
            self.cfg["common_places"] = profile["common_places"]
        return changed

    def sync_profile(self) -> dict:
        """拉取账号资料（城市含区县编码），返回发生变化的字段。"""
        if not self.cfg.get("token"):
            return {}
        if self.cfg.get("profile_dirty") and not self._push_pending_profile():
            # 本机有未上传的修改且暂时传不上去时，不能用服务端旧值覆盖
            return {}
        try:
            profile = self.api.profile()
        except Exception:  # noqa: BLE001 - 资料同步失败不影响使用
            return {}
        changed = self._apply_profile_fields(profile)
        self.cfg["profile_dirty"] = False
        self._profile_synced_at = time.time()
        return changed

    def pull_profile_quick(self, timeout: float = 4.0) -> bool:
        """打开设置前同步拉一次资料，保证对话框显示服务端最新城市与偏好。"""
        if not self.cfg.get("token"):
            return False
        if self.cfg.get("profile_dirty") and not self._push_pending_profile():
            return False
        try:
            profile = self.api.profile(timeout=timeout)
        except Exception:  # noqa: BLE001 - 离线时继续用本机缓存
            return False
        changed = self._apply_profile_fields(profile)
        if changed:
            self.cfg["profile_dirty"] = False
            self.save()
            self.apply_local_prefs()
        return True

    def _push_pending_profile(self) -> bool:
        """把离线期间在本机改过的资料补传服务端。"""
        if not self.cfg.get("token"):
            return False
        payload = {
            "city": self.cfg.get("city", ""),
            "city_code": self.cfg.get("city_code", ""),
            "common_places": self.cfg.get("common_places") or [],
            "language": self.cfg.get("language", "zh-CN"),
            "voice": self.cfg.get("voice", "标准女声"),
            "wake_word": self.cfg.get("wake_word", "小爱同学"),
            "hotkey": self.cfg.get("hotkey", "Alt+V"),
            "dnd_start": self.cfg.get("dnd_start", ""),
            "dnd_end": self.cfg.get("dnd_end", ""),
            "child_mode": bool(self.cfg.get("child_mode", False)),
        }
        try:
            result = self.api.update_profile(**payload)
        except Exception:  # noqa: BLE001
            return False
        self.cfg["city"] = result.get("city", payload["city"])
        self.cfg["city_code"] = result.get("city_code", payload["city_code"])
        self.cfg["profile_dirty"] = False
        return True

    def _announce_profile_sync(self, changed: dict) -> None:
        if "city" in changed or "city_code" in changed:
            city = self.cfg.get("city", "")
            code = self.cfg.get("city_code", "")
            self.status_city.configure(text=city)
            self.append("meta", f"已同步服务端城市：{city}（{code}）\n")
            self._set_status("城市已与服务端同步", "#16a34a")
        elif changed:
            self._set_status("偏好已与服务端同步", "#16a34a")

    def on_account_switched(self, account: dict) -> None:
        self.rebuild_api()
        self.sync_profile()
        self.apply_local_prefs()
        self.account_label.configure(text=self._account_text())
        self.history.clear()
        self.conversation_id = ""
        self.status_online.configure(text="● 在线 · 已连接", fg="#16a34a")
        self.append("meta", f"\n已切换到账号：{account.get('username', '')}\n")
        self.check_health()

    def logout(self) -> None:
        try:
            self.api.logout()
        except Exception:  # noqa: BLE001
            pass
        self.cfg["token"] = ""
        self.cfg["refresh_token"] = ""
        self.cfg["user"] = None
        self.save()
        self.account_label.configure(text=self._account_text())
        self.status_online.configure(text="● 离线", fg="#dc2626")
        self.append("meta", "已退出登录。\n")
        dialogs.open_login(self)

    # ------------------------------------------------------------------
    # 偏好
    # ------------------------------------------------------------------
    def apply_profile(self, fields: dict) -> dict:
        """保存资料：先落本机（离线可用），再上传服务端；失败标记待同步。"""
        for key in ("city", "city_code", "common_places", "language", "voice",
                    "wake_word", "hotkey", "dnd_start", "dnd_end", "topmost", "child_mode"):
            if key in fields:
                self.cfg[key] = fields[key]
        self.cfg["profile_dirty"] = True
        self.save()
        try:
            result = self.api.update_profile(**fields)
        except ApiError:
            self.apply_local_prefs()
            raise
        self.cfg.update({
            "city": result.get("city", self.cfg.get("city")),
            "city_code": result.get("city_code", self.cfg.get("city_code", "")),
            "common_places": result.get("common_places", []),
            "language": result.get("language", self.cfg.get("language")),
            "voice": result.get("voice", self.cfg.get("voice")),
            "topmost": result.get("topmost", self.cfg.get("topmost")),
            "child_mode": result.get("child_mode", self.cfg.get("child_mode")),
            "wake_word": result.get("wake_word", self.cfg.get("wake_word")),
            "hotkey": result.get("hotkey", self.cfg.get("hotkey")),
            "dnd_start": result.get("dnd_start", ""),
            "dnd_end": result.get("dnd_end", ""),
        })
        self.cfg["profile_dirty"] = False
        self.save()
        self.apply_local_prefs()
        return result

    def apply_local_prefs(self, initial: bool = False) -> None:
        self.root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        self.pin_btn.configure(bg="#eff6ff" if self.cfg.get("topmost") else "#f8fafc",
                               fg=ACCENT if self.cfg.get("topmost") else MUTED)
        self.status_city.configure(text=self.cfg.get("city", "北京"))
        if store.in_dnd(self.cfg):
            self.status_dnd.configure(text="免打扰")
        else:
            self.status_dnd.configure(text="")
        if not initial:
            self._bind_hotkeys()
            self._sync_media_dir()
        if self.cfg.get("wake_enabled") and hasattr(self, "_selected_device"):
            self._start_wake_loop()
        else:
            self._stop_wake_loop()
        self.account_label.configure(text=self._account_text())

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
            self.media_label.configure(text="未选择音乐目录（可在设置中指定）")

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
        self._listen_epoch += 1
        self.listening = True
        self.mic_btn.configure(text="■", bg="#dc2626", fg="white")
        self._set_status("正在准备麦克风…", "#d97706")
        started = self.recorder.start(self._on_record_done, max_seconds=15,
                                      silence_ms=800, auto_stop=True,
                                      device=self.cfg.get("input_device"),
                                      open_timeout=6.0)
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

    def _on_record_done(self, wav: bytes | None, error: str) -> None:
        def finish() -> None:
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
            threading.Thread(target=self._recognize_worker, args=(wav,), daemon=True).start()
        self.post(finish)

    def _recognize_worker(self, wav: bytes) -> None:
        speaker = self._identify_speaker(wav)
        try:
            result = self.api.recognize(wav)
            text = (result.get("text") or "").strip()
        except ApiError as exc:
            detail, status = str(exc), exc.status
            self.post(self._resume_wake)
            self.post(lambda msg=detail: self._on_voice_error(msg, status))
            return
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}"
            self.post(self._resume_wake)
            self.post(lambda msg=detail: self._on_voice_error(msg, 0))
            return
        if not text:
            self.post(self._resume_wake)
            self.post(lambda: self._set_status("没有识别到内容", "#d97706"))
            return
        self.post(lambda: self._ask(text, speaker))

    def _identify_speaker(self, wav: bytes) -> str:
        profiles = self.cfg.get("voiceprints") or []
        if not profiles:
            return ""
        vector = audio.voiceprint_vector(wav)
        best_name, best_score = "", 0.0
        for profile in profiles:
            score = audio.cosine(vector, profile.get("vector") or [])
            if score > best_score:
                best_name, best_score = profile.get("name", ""), score
        return best_name if best_score >= 0.985 else ""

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
    def _ask(self, text: str, speaker: str = "") -> None:
        self.suggest_row.pack_forget()
        prefix = f"我{f'（{speaker}）' if speaker else ''}：{text}\n"
        self.append("user", prefix)
        self._set_status("正在思考…")
        self._wake_paused = True
        self._wake_pause_until = time.time() + 60
        threading.Thread(target=self._ask_worker, args=(text, speaker), daemon=True).start()

    def _ask_worker(self, text: str, speaker: str) -> None:
        try:
            result = self.api.ask(text, conversation_id=self.conversation_id,
                                  history=self.history[-6:], speaker=speaker)
        except ApiError as exc:
            # 注意：except ... as exc 在代码块结束时会删掉 exc，延迟回调里再引用会
            # 抛 NameError 并被 UI 队列吞掉，界面就永远停在“正在思考…”。
            error = ApiError(str(exc), exc.status)
            self.post(lambda err=error: self._on_ask_error(text, err))
            return
        except Exception as exc:  # noqa: BLE001 - 任何异常都要让用户看到
            message = f"{type(exc).__name__}: {exc}"
            self.post(lambda msg=message: self._on_ask_error(text, ApiError(msg)))
            return
        self.post(lambda: self._on_answer(result, text))

    def _on_answer(self, result: dict, text: str) -> None:
        answer = result.get("text", "")
        self.last_answer = answer
        self.last_log_id = result.get("log_id", "")
        self.conversation_id = result.get("conversation_id") or self.conversation_id
        self.cfg["conversation_id"] = self.conversation_id
        intent = result.get("intent", "qa")
        tag = INTENT_LABEL.get(intent, intent)
        latency = result.get("latency_ms", 0)
        speaker = result.get("speaker") or ""
        self.append("ai", f"DXA：{answer}\n")
        extra = f"  [{tag} · {latency}ms]"
        children = result.get("suggestions") or []
        if children:
            extra += "  可继续问：" + " / ".join(children[:2])
        self.append("intent", extra + "\n")
        if speaker:
            self.append("speaker", f"  声纹识别：{speaker}\n")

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
        if self.cfg.get("child_mode") and result.get("result", {}).get("blocked"):
            self._set_status("儿童模式已拦截不适宜内容", "#d97706")

        if self.cfg.get("tts_enabled", True):
            self.speak(answer)
        self._resume_wake()

    def _on_ask_error(self, text: str, exc: ApiError) -> None:
        if exc.status == 401:
            self._on_auth_expired()
            return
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
        if status == 401:
            self._resume_wake()
            self._on_auth_expired()
            return
        self._set_status(f"识别失败：{message}", "#d97706")
        messagebox.showwarning(
            "语音识别不可用",
            f"{message}\n\n单机版需要在本机安装 faster-whisper 才能语音输入；"
            "当前可直接输入文字，或在设置里检查识别模型。")

    def _on_auth_expired(self) -> None:
        """登录态失效（401）：清掉本地会话并引导重新登录，而不是伪装成离线。

        只在 10 秒内提示一次，避免多个并发请求同时 401 时弹出一堆对话框。
        """
        now = time.time()
        if now - getattr(self, "_auth_prompt_at", 0.0) < 10:
            return
        self._auth_prompt_at = now
        self.cfg["token"] = ""
        self.cfg["refresh_token"] = ""
        self.cfg["user"] = None
        self.rebuild_api()
        self.save()
        self.account_label.configure(text=self._account_text())
        self.status_online.configure(text="● 未登录 · 登录已过期", fg="#dc2626")
        self._set_status("登录已过期，请重新登录", "#dc2626")
        self.append("meta", "登录状态已过期（或在别处退出了登录），请重新登录后再试。\n")
        self._resume_wake()
        messagebox.showinfo(
            "需要重新登录",
            "登录状态已失效，请重新登录。\n\n"
            "若密码输错或账号被退出，同样会看到这条提示。")
        dialogs.open_login(self)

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
            self._set_status("服务端未配置 TTS，本轮仅显示文字", "#d97706")
            self._speak_done.set()
            return
        if not hasattr(self, "_tts_player"):
            self._tts_player = audio.AudioPlayer()
        self._speak_done.clear()
        self.speaking = True
        self.stop_btn.configure(bg="#fee2e2", fg="#b91c1c")

        def wait_segment(data: bytes, media_type: str) -> None:
            player = self._tts_player
            if not player.play(data, media_type, self.cfg.get("volume", 70)):
                return
            limit = audio.wav_duration(data) if data[:4] == b"RIFF" else 0
            started = time.time()
            while self.speaking:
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
                    if not self.speaking:
                        break
                    data = self.api.download(segment["url"], timeout=30)
                    if not data:
                        continue
                    media_type = "audio/wav" if data[:4] == b"RIFF" else "audio/mpeg"
                    wait_segment(data, media_type)
            except Exception:  # noqa: BLE001
                pass
            finally:
                self.post(self._tts_finished)

        threading.Thread(target=worker, daemon=True).start()

    def stop_speaking(self) -> None:
        self.speaking = False
        if hasattr(self, "_tts_player"):
            self._tts_player.stop()
        self._tts_finished()

    def _tts_finished(self) -> None:
        self.speaking = False
        self.stop_btn.configure(bg="#f3f4f6", fg="#374151")
        self._speak_done.set()

    def replay_last(self) -> None:
        if not self.last_answer:
            self._set_status("还没有可重播的回答", "#d97706")
            return
        self.stop_speaking()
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
        self.media.set_volume(int(float(value)))

    # ------------------------------------------------------------------
    # 在线状态
    # ------------------------------------------------------------------
    def check_health(self) -> None:
        def worker() -> None:
            try:
                info = self.api.health()
            except ApiError:
                self.post(lambda: self.status_online.configure(
                    text="● 离线 · 本地降级", fg="#d97706"))
                return
            version = info.get("version", "")
            self.post(lambda: self.status_online.configure(
                text=f"● 本地运行 · v{version}", fg="#16a34a"))
            try:
                caps = self.api.capabilities()
                self.caps = caps
                self.tts_ready = bool(caps.get("tts"))
            except ApiError as exc:
                if exc.status == 401:
                    # 开着的令牌已失效：立刻引导重新登录，别让用户以为服务端挂了
                    self.post(self._on_auth_expired)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _poll_health(self) -> None:
        if self.cfg.get("token"):
            self.check_health()
            # 每分钟与服务端对齐一次资料：网页端改城市后无需重启客户端即可生效
            if time.time() - self._profile_synced_at > 50:
                self._sync_profile_background(notify=True)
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
        if not self.cfg.get("wake_enabled") or not self.cfg.get("token"):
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
        if not self.cfg.get("wake_enabled") or not self.cfg.get("token"):
            return
        if self.listening or self.speaking:
            return  # 自己在说话/播报时丢掉，避免把自己的回声当成唤醒词
        if self._wake_paused and time.time() < self._wake_pause_until:
            return
        if not self.wake_energy.accept(pcm):
            return  # 静音/稳态噪声直接丢，省流量也省服务端算力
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
    # 托盘与退出
    # ------------------------------------------------------------------
    def _tray_image(self):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((4, 4, 60, 60), radius=16, fill=(37, 99, 235, 255))
        draw.ellipse((25, 15, 39, 38), fill=(255, 255, 255, 255))
        draw.rectangle((30, 36, 34, 45), fill=(255, 255, 255, 255))
        draw.arc((20, 25, 44, 49), 0, 180, fill=(255, 255, 255, 255), width=3)
        draw.line((32, 49, 32, 56), fill=(255, 255, 255, 255), width=3)
        return img

    def _ensure_tray(self) -> None:
        if self.tray_icon is not None or pystray is None or Image is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("显示主界面", lambda: self.post(self.show_window), default=True),
            pystray.MenuItem("开始说话", lambda: self.post(self.toggle_listening)),
            pystray.MenuItem("隐藏主界面", lambda: self.post(self.root.withdraw)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 DXA", lambda: self.post(self.quit_app)),
        )
        self.tray_icon = pystray.Icon("dxa", self._tray_image(), "DXA 桌面助手", menu)
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def hide_to_tray(self) -> None:
        if pystray is None or Image is None:
            self.root.iconify()
            return
        self._ensure_tray()
        self.root.withdraw()
        self._set_status("已隐藏到系统托盘，右键托盘图标可退出")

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
        try:
            self.recorder.cancel()
        except Exception:  # noqa: BLE001
            pass
        self._stop_wake_loop()
        self.media.stop()
        if hasattr(self, "_tts_player"):
            self._tts_player.cleanup()
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:  # noqa: BLE001
                pass
        if keyboard is not None:
            try:
                keyboard.unhook_all_hotkeys()
            except Exception:  # noqa: BLE001
                pass
        self.save()
        self.root.destroy()


def main() -> None:
    root = Tk()
    try:
        root.tk.call("tk", "scaling", 1.2)
    except Exception:  # noqa: BLE001
        pass
    app = DxaApp(root)
    app._start_wake_loop()
    root.mainloop()


if __name__ == "__main__":
    main()