"""客户端对话框：登录/注册、首次配置、设置、历史、技能、提醒、场景、授权与声纹。"""
from __future__ import annotations

import threading
from datetime import datetime
from tkinter import (
    BOTH, END, HORIZONTAL, LEFT, RIGHT, X, Y, BooleanVar, Button, Checkbutton,
    Entry, Frame, Label, Listbox, Scrollbar, StringVar, Text, Toplevel, messagebox, ttk,
)

import audio
import hotkeys
import store
from api import ApiError

ACCENT = "#2563eb"
MUTED = "#6b7280"
BORDER = "#e5e7eb"
BG = "#ffffff"


def _center(win: Toplevel, width: int, height: int) -> None:
    win.update_idletasks()
    x = (win.winfo_screenwidth() - width) // 2
    y = max(40, (win.winfo_screenheight() - height) // 2 - 40)
    win.geometry(f"{width}x{height}+{x}+{y}")


def _dialog(app, title: str, width: int, height: int) -> Toplevel:
    win = Toplevel(app.root)
    win.title(title)
    win.configure(bg=BG)
    win.transient(app.root)
    win.resizable(False, False)
    _center(win, width, height)
    return win


def _title(win, text: str, sub: str = "") -> None:
    Label(win, text=text, bg=BG, fg="#111827",
          font=("Microsoft YaHei", 13, "bold")).pack(anchor="w", padx=22, pady=(18, 2))
    if sub:
        Label(win, text=sub, bg=BG, fg=MUTED, font=("Microsoft YaHei", 9),
              wraplength=420, justify="left").pack(anchor="w", padx=22, pady=(0, 10))


def _field(win, label: str, value: str = "", show: str = "", width: int = 26) -> Entry:
    row = Frame(win, bg=BG)
    row.pack(fill=X, padx=22, pady=5)
    Label(row, text=label, bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
          width=9, anchor="w").pack(side=LEFT)
    entry = Entry(row, show=show, font=("Microsoft YaHei", 10), relief="solid",
                  bd=1, highlightthickness=0, width=width)
    entry.insert(0, value)
    entry.pack(side=LEFT, fill=X, expand=True, ipady=4)
    return entry


def _button(parent, text: str, command, primary: bool = False, width: int = 12) -> Button:
    return Button(
        parent, text=text, command=command, width=width,
        bg=ACCENT if primary else "#f3f4f6", fg="white" if primary else "#374151",
        relief="flat", font=("Microsoft YaHei", 9, "bold" if primary else "normal"),
        cursor="hand2", activebackground="#1d4ed8" if primary else "#e5e7eb",
    )


class HotkeyField:
    """快捷键录制控件：点击后直接按下组合键，不再手工输入字符串。"""

    def __init__(self, parent, initial: str = "Alt+V"):
        self.spec = hotkeys.normalize(initial) or "Alt+V"
        self._capturing = False
        row = Frame(parent, bg=BG)
        self.row = row
        row.pack(fill=X, padx=22, pady=5)
        Label(row, text="快捷键", bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
              width=9, anchor="w").pack(side=LEFT)
        self.entry = Entry(row, font=("Microsoft YaHei", 10), relief="solid", bd=1,
                           highlightthickness=0, justify="center")
        self.entry.pack(side=LEFT, fill=X, expand=True, ipady=4)
        self.hint = Label(row, text="点击后按下组合键", bg=BG, fg=MUTED,
                          font=("Microsoft YaHei", 8), width=16, anchor="w")
        self.hint.pack(side=LEFT, padx=(8, 0))
        self._show()
        self.entry.bind("<Button-1>", self.start)
        self.entry.bind("<FocusIn>", lambda _event: self.start())
        self.entry.bind("<FocusOut>",
                        lambda _event: self._finish(message="已取消") if self._capturing else None)
        self.entry.bind("<KeyPress>", self._on_key)

    def _show(self) -> None:
        self.entry.configure(state="normal")
        self.entry.delete(0, END)
        self.entry.insert(0, self.spec)
        self.entry.configure(state="readonly")

    def start(self, _event=None) -> None:
        if self._capturing:
            return
        self._capturing = True
        self.entry.configure(state="normal")
        self.entry.delete(0, END)
        self.entry.insert(0, "请按下组合键")
        self.entry.focus_set()
        self.hint.configure(text="录制中，Esc 取消", fg="#dc2626")

    def _finish(self, spec: str = "", message: str = "") -> None:
        self._capturing = False
        if spec:
            self.spec = spec
        self._show()
        self.hint.configure(text=message or "点击后按下组合键",
                            fg="#dc2626" if message else MUTED)

    def _on_key(self, event):
        if not self._capturing:
            self.start()
            return "break"
        if event.keysym == "Escape":
            self._finish(message="已取消")
            return "break"
        spec = hotkeys.from_tk_event(event.state, event.keysym, event.char)
        if not spec:
            self.hint.configure(text="需按 Ctrl/Alt/Shift 组合，或 F1~F12", fg="#dc2626")
            return "break"
        self._finish(spec=spec)
        return "break"


def _hotkey_field(parent, initial: str) -> HotkeyField:
    return HotkeyField(parent, initial)


# --------------------------------------------------------------------------
# 登录 / 注册
# --------------------------------------------------------------------------

def open_login(app) -> None:
    win = _dialog(app, "登录 / 注册 DXA", 420, 480)
    mode = StringVar(value="login")
    _title(win, "登录 DXA", "支持账号密码、手机验证码，并可在多账号之间切换")

    if app.cfg.get("accounts"):
        box = Frame(win, bg="#f8fafc", highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill=X, padx=22, pady=(0, 8))
        Label(box, text="已保存账号（点击直接切换）", bg="#f8fafc", fg=MUTED,
              font=("Microsoft YaHei", 8)).pack(anchor="w", padx=10, pady=(6, 2))
        for account in app.cfg["accounts"][:4]:
            row = Frame(box, bg="#f8fafc")
            row.pack(fill=X, padx=10, pady=1)
            Label(row, text=account.get("username", ""), bg="#f8fafc", fg="#374151",
                  font=("Microsoft YaHei", 9)).pack(side=LEFT)
            Button(row, text="切换", relief="flat", bg="#eef2ff", fg=ACCENT,
                   font=("Microsoft YaHei", 8), cursor="hand2",
                   command=lambda name=account.get("username", ""): _switch(app, win, name)
                   ).pack(side=RIGHT)

    tabs = Frame(win, bg="#f3f4f6")
    tabs.pack(fill=X, padx=22, pady=(4, 8))
    tab_login = Button(tabs, text="账号登录", relief="flat", bg="#ffffff", fg=ACCENT,
                       font=("Microsoft YaHei", 9, "bold"), cursor="hand2")
    tab_register = Button(tabs, text="注册", relief="flat", bg="#f3f4f6", fg=MUTED,
                          font=("Microsoft YaHei", 9), cursor="hand2")
    tab_sms = Button(tabs, text="手机验证码", relief="flat", bg="#f3f4f6", fg=MUTED,
                     font=("Microsoft YaHei", 9), cursor="hand2")
    for tab in (tab_login, tab_register, tab_sms):
        tab.pack(side=LEFT, fill=X, expand=True, ipady=5)

    fields = Frame(win, bg=BG)
    fields.pack(fill=X, pady=2)

    def make_row(label: str, value: str = "", show: str = "") -> tuple[Frame, Entry]:
        row = Frame(fields, bg=BG)
        Label(row, text=label, bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
              width=9, anchor="w").pack(side=LEFT)
        entry = Entry(row, show=show, font=("Microsoft YaHei", 10), relief="solid", bd=1, width=24)
        entry.insert(0, value)
        entry.pack(side=LEFT, fill=X, expand=True, ipady=4)
        return row, entry

    user_row, user_e = make_row("账号")
    pwd_row, pwd_e = make_row("密码", show="*")
    confirm_row, confirm_e = make_row("确认密码", show="*")
    phone_row, phone_e = make_row("手机号")
    code_row = Frame(fields, bg=BG)
    Label(code_row, text="验证码", bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
          width=9, anchor="w").pack(side=LEFT)
    code_e = Entry(code_row, font=("Microsoft YaHei", 10), relief="solid", bd=1, width=10)
    code_e.pack(side=LEFT, ipady=4)
    send_btn = Button(code_row, text="获取验证码", relief="flat", bg="#eef2ff", fg=ACCENT,
                      font=("Microsoft YaHei", 8), cursor="hand2")
    send_btn.pack(side=LEFT, padx=8, ipady=2)

    server_row, server_e = make_row("服务端", app.cfg.get("server", store.DEFAULT_SERVER))
    server_row.master = fields
    server_row.pack(fill=X, padx=22, pady=6)

    hint = Label(win, text="", bg=BG, fg=MUTED, font=("Microsoft YaHei", 8), wraplength=370,
                 justify="left")
    hint.pack(fill=X, padx=22, pady=(2, 0))

    def apply_mode() -> None:
        current = mode.get()
        for row in (user_row, pwd_row, confirm_row, phone_row, code_row):
            row.pack_forget()
        if current == "sms":
            phone_row.pack(fill=X, padx=22, pady=5)
            code_row.pack(fill=X, padx=22, pady=5)
        else:
            user_row.pack(fill=X, padx=22, pady=5)
            pwd_row.pack(fill=X, padx=22, pady=5)
            if current == "register":
                confirm_row.pack(fill=X, padx=22, pady=5)
        tab_login.configure(bg="#ffffff" if current == "login" else "#f3f4f6",
                            fg=ACCENT if current == "login" else MUTED)
        tab_register.configure(bg="#ffffff" if current == "register" else "#f3f4f6",
                               fg=ACCENT if current == "register" else MUTED)
        tab_sms.configure(bg="#ffffff" if current == "sms" else "#f3f4f6",
                          fg=ACCENT if current == "sms" else MUTED)
        submit.configure(
            text="登录" if current == "login" else ("注册并登录" if current == "register" else "验证码登录"))
        hint.configure(text="开发模式下服务端会直接返回验证码。" if current == "sms" else "")

    def switch_mode(value: str) -> None:
        mode.set(value)
        apply_mode()

    tab_login.configure(command=lambda: switch_mode("login"))
    tab_register.configure(command=lambda: switch_mode("register"))
    tab_sms.configure(command=lambda: switch_mode("sms"))

    submit = _button(win, "登录", lambda: None, primary=True, width=20)
    submit.pack(pady=(14, 4), ipady=3)

    def send_sms() -> None:
        phone = phone_e.get().strip()
        if not phone:
            messagebox.showwarning("提示", "请先填写手机号", parent=win)
            return
        try:
            result = app.api.sms_send(phone)
        except ApiError as exc:
            messagebox.showerror("发送失败", str(exc), parent=win)
            return
        if result.get("dev_code"):
            code_e.delete(0, END)
            code_e.insert(0, result["dev_code"])
            hint.configure(text=f"开发模式验证码：{result['dev_code']}（已自动填入）")
        else:
            hint.configure(text="验证码已发送，请查收短信。")

    send_btn.configure(command=send_sms)

    def do_submit() -> None:
        app.cfg["server"] = server_e.get().strip() or store.DEFAULT_SERVER
        app.rebuild_api()
        current = mode.get()
        try:
            if current == "sms":
                phone = phone_e.get().strip()
                code = code_e.get().strip()
                if not phone or not code:
                    messagebox.showwarning("提示", "请输入手机号和验证码", parent=win)
                    return
                result = app.api.sms_login(phone, code)
            elif current == "register":
                username = user_e.get().strip()
                password = pwd_e.get()
                if len(username) < 3:
                    messagebox.showwarning("提示", "账号至少 3 个字符", parent=win)
                    return
                if len(password) < 6:
                    messagebox.showwarning("提示", "密码至少 6 位", parent=win)
                    return
                if password != confirm_e.get():
                    messagebox.showwarning("提示", "两次输入的密码不一致", parent=win)
                    return
                result = app.api.register(username, password, confirm_e.get())
            else:
                username = user_e.get().strip()
                password = pwd_e.get()
                if not username or not password:
                    messagebox.showwarning("提示", "请输入账号和密码", parent=win)
                    return
                result = app.api.login(username, password)
        except ApiError as exc:
            messagebox.showerror("操作失败", str(exc), parent=win)
            return
        win.destroy()
        app.on_login(result)

    submit.configure(command=do_submit)
    apply_mode()
    user_e.focus_set()


def _switch(app, win: Toplevel, username: str) -> None:
    account = store.switch_account(app.cfg, username)
    if not account:
        messagebox.showerror("切换失败", "账号信息不完整，请重新登录", parent=win)
        return
    win.destroy()
    app.rebuild_api()
    app.on_account_switched(account)


# --------------------------------------------------------------------------
# 城市选择（省 / 市 / 县区，带拼音快速索引）
# --------------------------------------------------------------------------

_REGION_CACHE: dict = {"base": "", "tree": [], "province": {}, "city": {}, "district": {}}


class CityField:
    """城市选择结果：code 为行政区编码，label 为省+市+区县的完整名称。"""

    def __init__(self, code: str = "", label: str = ""):
        self.code = code or ""
        self.label = label or ""


def _load_regions(app) -> list:
    base = app.api.base
    if _REGION_CACHE["tree"] and _REGION_CACHE["base"] == base:
        return _REGION_CACHE["tree"]
    data = app.api.get("/api/v1/regions", timeout=30)
    tree = data.get("provinces") or []
    province: dict = {}
    city: dict = {}
    district: dict = {}
    for p in tree:
        province[p["code"]] = p
        for c in p.get("cities") or []:
            city[c["code"]] = (p, c)
            for d in c.get("districts") or []:
                district[d["code"]] = (p, c, d)
    _REGION_CACHE.update({"base": base, "tree": tree, "province": province,
                          "city": city, "district": district})
    return tree


def _region_label(p: dict, c: dict, d: dict) -> str:
    parts = []
    for name in (p.get("name"), c.get("name"), d.get("name")):
        if name and (not parts or parts[-1] != name):
            parts.append(name)
    return "".join(parts)


def _city_field(parent, app, initial: CityField) -> CityField:
    """只读的城市选择行：点击「选择」弹出省/市/县区对话框，不接受手工输入。"""
    state = CityField(initial.code, initial.label)
    row = Frame(parent, bg=BG)
    row.pack(fill=X, padx=22, pady=5)
    Label(row, text="所在城市", bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
          width=9, anchor="w").pack(side=LEFT)
    holder = Frame(row, bg="#ffffff", highlightbackground=BORDER, highlightthickness=1)
    holder.pack(side=LEFT, fill=X, expand=True)
    text = Label(holder, text=state.label or "点击右侧「选择」", bg="#ffffff",
                 fg="#111827" if state.label else MUTED,
                 font=("Microsoft YaHei", 10), anchor="w", padx=6, pady=4)
    text.pack(side=LEFT, fill=X, expand=True)

    def apply_pick(code: str, label: str) -> None:
        state.code, state.label = code, label
        text.configure(text=label, fg="#111827")

    btn = _button(row, "选择",
                  lambda: open_city_picker(app, parent.winfo_toplevel(), state, apply_pick),
                  width=6)
    btn.pack(side=LEFT, padx=(8, 0))
    return state


def open_city_picker(app, parent_win, current: CityField, on_done) -> None:
    win = _dialog(app, "选择所在城市", 600, 640)
    _title(win, "选择所在城市",
           "省 → 市 → 县区逐级选择；也可输入汉字、全拼或首字母快速定位。只能从列表选择，不支持手工填写。")
    try:
        tree = _load_regions(app)
    except ApiError as exc:
        messagebox.showerror("无法读取城市列表", str(exc), parent=win)
        win.destroy()
        return

    search_var = StringVar()
    search_row = Frame(win, bg=BG)
    search_row.pack(fill=X, padx=22, pady=(0, 4))
    Label(search_row, text="快速索引", bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
          width=9, anchor="w").pack(side=LEFT)
    search_e = Entry(search_row, textvariable=search_var, font=("Microsoft YaHei", 10),
                     relief="solid", bd=1, highlightthickness=0)
    search_e.pack(side=LEFT, fill=X, expand=True, ipady=4)

    list_wrap = Frame(win, bg=BG)
    list_wrap.pack(fill=X, padx=22, pady=(2, 6))
    listbox = Listbox(list_wrap, height=6, font=("Microsoft YaHei", 9), activestyle="none")
    listbox.pack(side=LEFT, fill=X, expand=True)
    scroll = Scrollbar(list_wrap, command=listbox.yview)
    scroll.pack(side=RIGHT, fill=Y)
    listbox.configure(yscrollcommand=scroll.set)

    combos = Frame(win, bg=BG)
    combos.pack(fill=X, padx=22, pady=(2, 0))

    def combo_row(label: str):
        row = Frame(combos, bg=BG)
        row.pack(fill=X, pady=4)
        Label(row, text=label, bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
              width=9, anchor="w").pack(side=LEFT)
        cb = ttk.Combobox(row, state="readonly", font=("Microsoft YaHei", 9))
        cb.pack(side=LEFT, fill=X, expand=True)
        return cb

    prov_cb = combo_row("省 / 直辖市")
    city_cb = combo_row("城市")
    dist_cb = combo_row("县 / 区")
    preview = Label(win, text="未选择", bg=BG, fg=MUTED, font=("Microsoft YaHei", 8),
                    anchor="w", wraplength=520, justify="left")
    preview.pack(fill=X, padx=22, pady=(8, 0))

    results: list = []
    touched = {"v": bool(current.code) and current.code in _REGION_CACHE["district"]}

    def selected():
        pi, ci, di = prov_cb.current(), city_cb.current(), dist_cb.current()
        if pi < 0 or ci < 0 or di < 0:
            return None
        p = tree[pi]
        cities = p.get("cities") or []
        if ci >= len(cities):
            return None
        c = cities[ci]
        districts = c.get("districts") or []
        if di >= len(districts):
            return None
        return p, c, districts[di]

    def refresh_preview() -> None:
        if not touched["v"]:
            preview.configure(text="未选择", fg=MUTED)
            return
        hit = selected()
        if not hit:
            preview.configure(text="未选择", fg=MUTED)
            return
        preview.configure(text="已选：" + _region_label(*hit), fg="#111827")

    def on_province(_event=None) -> None:
        pi = prov_cb.current()
        if pi < 0:
            return
        cities = tree[pi].get("cities") or []
        city_cb.configure(values=[c["name"] for c in cities])
        city_cb.current(0 if cities else -1)
        on_city()

    def on_city(_event=None) -> None:
        hit = selected()
        p = tree[prov_cb.current()] if prov_cb.current() >= 0 else None
        ci = city_cb.current()
        cities = (p.get("cities") or []) if p else []
        districts = cities[ci].get("districts") or [] if 0 <= ci < len(cities) else []
        dist_cb.configure(values=[d["name"] for d in districts])
        dist_cb.current(0 if districts else -1)
        refresh_preview()

    def select_code(code: str) -> bool:
        hit = _REGION_CACHE["district"].get(code)
        if not hit:
            # 老数据可能只到“省/市”一级：定位到该级，由用户继续选县区
            province_hit = _REGION_CACHE["province"].get(code)
            if province_hit:
                try:
                    prov_cb.current(tree.index(province_hit))
                except ValueError:
                    return False
                touched["v"] = False
                on_province()
                return True
            city_hit = _REGION_CACHE["city"].get(code)
            if not city_hit:
                return False
            p, c = city_hit
            touched["v"] = False
            try:
                prov_cb.current(tree.index(p))
            except ValueError:
                return False
            on_province()
            cities = p.get("cities") or []
            city_cb.current([x["code"] for x in cities].index(c["code"]))
            on_city()
            return True
        touched["v"] = True
        p, c, d = hit
        try:
            prov_cb.current(tree.index(p))
        except ValueError:
            return False
        on_province()
        cities = p.get("cities") or []
        city_cb.current([x["code"] for x in cities].index(c["code"]))
        on_city()
        districts = c.get("districts") or []
        dist_cb.current([x["code"] for x in districts].index(d["code"]))
        refresh_preview()
        return True

    def apply_result(index: int) -> None:
        if not (0 <= index < len(results)):
            return
        item = results[index]
        if not select_code(item.get("code", "")):
            messagebox.showinfo("请再选一次", "这是省级条目，请在下拉框中继续选择城市与县区。", parent=win)
        search_e.delete(0, END)

    def run_search(*_args) -> None:
        query = search_var.get().strip()
        listbox.delete(0, END)
        results.clear()
        if not query:
            return
        try:
            data = app.api.get("/api/v1/regions/search",
                               {"q": query, "limit": 30}, timeout=10)
        except ApiError:
            return
        for item in data.get("items") or []:
            path = item.get("province") or ""
            if item.get("city") and item.get("city") != item.get("district"):
                path += " · " + item["city"]
            listbox.insert(END, (item.get("label") or "") + "    " + path)
            results.append(item)
        if results:
            listbox.selection_set(0)
            listbox.activate(0)

    def on_search_key(_event=None) -> None:
        job = getattr(win, "_search_job", None)
        if job:
            try:
                win.after_cancel(job)
            except Exception:  # noqa: BLE001
                pass
        win._search_job = win.after(260, run_search)

    search_e.bind("<KeyRelease>", on_search_key)
    search_e.bind("<Return>", lambda _e: run_search())
    def mark_touched(setter):
        def handler(event=None):
            touched["v"] = True
            setter(event)
        return handler

    prov_cb.bind("<<ComboboxSelected>>", mark_touched(on_province))
    city_cb.bind("<<ComboboxSelected>>", mark_touched(on_city))
    dist_cb.bind("<<ComboboxSelected>>", mark_touched(refresh_preview))
    listbox.bind("<Double-Button-1>", lambda _e: apply_result(listbox.curselection()[0] if listbox.curselection() else -1))
    listbox.bind("<Return>", lambda _e: apply_result(listbox.curselection()[0] if listbox.curselection() else -1))

    prov_cb.configure(values=[p["name"] for p in tree])
    if not (current.code and select_code(current.code)):
        if tree:
            prov_cb.current(0)
            on_province()

    def confirm() -> None:
        hit = selected() if touched["v"] else None
        if not hit:
            messagebox.showwarning("请选择完整", "请选择到县 / 区一级。", parent=win)
            return
        label = _region_label(*hit)
        on_done(hit[2]["code"], label)
        win.destroy()

    actions = Frame(win, bg=BG)
    actions.pack(fill=X, padx=22, pady=(10, 0))
    _button(actions, "取消", win.destroy, width=10).pack(side=RIGHT)
    _button(actions, "确定", confirm, primary=True, width=12).pack(side=RIGHT, padx=8)
    search_e.focus_set()


# --------------------------------------------------------------------------
# 首次配置
# --------------------------------------------------------------------------

def open_setup(app, force: bool = False) -> None:
    # 先拉取一次服务端资料，避免网页端已改过城市/唤醒词时这里仍显示旧值
    app.pull_profile_quick()
    win = _dialog(app, "首次配置", 460, 680)
    _title(win, "完善个人信息", "用于时间、天气、语音偏好与唤醒设置，之后可在设置中修改")
    city = _city_field(win, app, CityField(app.cfg.get("city_code", ""), app.cfg.get("city", "")))
    places_e = _field(win, "常用地点", "，".join(app.cfg.get("common_places") or []))
    lang_e = _field(win, "语言", app.cfg.get("language", "zh-CN"))
    voice_e = _field(win, "音色", app.cfg.get("voice", "标准女声"))
    wake_e = _field(win, "唤醒词", app.cfg.get("wake_word", "小爱同学"))
    hotkey = _hotkey_field(win, app.cfg.get("hotkey", "Alt+V"))

    top_var = BooleanVar(value=bool(app.cfg.get("topmost", True)))
    Checkbutton(win, text="窗口始终置顶", variable=top_var, bg=BG, fg="#374151",
                font=("Microsoft YaHei", 9), activebackground=BG).pack(anchor="w", padx=22, pady=(6, 0))
    child_var = BooleanVar(value=bool(app.cfg.get("child_mode", False)))
    Checkbutton(win, text="儿童模式（内容分级过滤、简化表达）", variable=child_var, bg=BG,
                fg="#374151", font=("Microsoft YaHei", 9),
                activebackground=BG).pack(anchor="w", padx=22, pady=(2, 6))

    box = Frame(win, bg="#f8fafc", highlightbackground=BORDER, highlightthickness=1)
    box.pack(fill=X, padx=22, pady=(4, 0))
    Label(box, text="小米账号授权（局域网设备控制）", bg="#f8fafc", fg="#111827",
          font=("Microsoft YaHei", 9, "bold")).pack(anchor="w", padx=10, pady=(8, 2))
    Label(box, text="演示环境：点击“获取授权码”，再把授权码填入即可完成设备绑定；"
                    "接入米家官方 OAuth 后此处将改为扫码授权。",
          bg="#f8fafc", fg=MUTED, font=("Microsoft YaHei", 8), wraplength=390,
          justify="left").pack(anchor="w", padx=10)
    code_e = _field(box, "授权码", "", width=18)
    auth_btn = _button(box, "获取并授权", lambda: None, primary=False, width=12)
    auth_btn.pack(anchor="e", padx=10, pady=(0, 8))

    def authorize() -> None:
        try:
            session = app.api.device_qr()
            code = session.get("code", "")
            code_e.delete(0, END)
            code_e.insert(0, code)
            result = app.api.device_auth(code)
            auth_btn.configure(text=f"已绑定 {len(result.get('devices', []))} 个设备")
        except ApiError as exc:
            messagebox.showerror("授权失败", str(exc), parent=win)

    auth_btn.configure(command=authorize)

    hint = Label(win, text="", bg=BG, fg="#16a34a", font=("Microsoft YaHei", 9))
    hint.pack(fill=X, padx=22, pady=(8, 0))

    def finish() -> None:
        try:
            if not city.code:
                messagebox.showwarning("请选择城市", "请在「所在城市」中选择省 / 市 / 县区。", parent=win)
                return
            if not hotkeys.is_valid(hotkey.spec):
                messagebox.showwarning("快捷键无效", "请点击快捷键输入框后重新按下组合键。", parent=win)
                return
            app.apply_profile({
                "city": city.label,
                "city_code": city.code,
                "common_places": [p.strip() for p in places_e.get().replace("，", ",").split(",") if p.strip()],
                "language": lang_e.get().strip() or "zh-CN",
                "voice": voice_e.get().strip() or "标准女声",
                "wake_word": wake_e.get().strip() or "小爱同学",
                "hotkey": hotkey.spec,
                "topmost": top_var.get(),
                "child_mode": child_var.get(),
            })
            app.cfg["setup_done"] = True
            app.save()
        except ApiError as exc:
            messagebox.showwarning(
                "已保存到本机",
                f"{exc}\n\n城市与偏好已写入本机，联网后会自动上传服务端。", parent=win)
        win.destroy()
        app.append("meta", "配置已保存。\n")

    _button(win, "完成配置", finish, primary=True, width=18).pack(pady=12, ipady=2)


# --------------------------------------------------------------------------
# 设置
# --------------------------------------------------------------------------

def open_settings(app) -> None:
    # 打开设置时先从服务端取最新资料：网页端改过城市/唤醒词后，这里立即看到新值
    app.pull_profile_quick()
    win = _dialog(app, "设置", 500, 660)
    _title(win, "设置", "城市与偏好双向同步：本机修改会写入服务端，服务端修改也会同步回本机")

    city = _city_field(win, app, CityField(app.cfg.get("city_code", ""), app.cfg.get("city", "")))
    places_e = _field(win, "常用地点", "，".join(app.cfg.get("common_places") or []))
    lang_e = _field(win, "语言", app.cfg.get("language", "zh-CN"))
    voice_e = _field(win, "音色", app.cfg.get("voice", "标准女声"))
    wake_e = _field(win, "唤醒词", app.cfg.get("wake_word", "小爱同学"))
    hotkey = _hotkey_field(win, app.cfg.get("hotkey", "Alt+V"))
    dnd_e = _field(win, "免打扰", f"{app.cfg.get('dnd_start', '')}-{app.cfg.get('dnd_end', '')}")
    music_e = _field(win, "音乐目录", app.cfg.get("music_dir", ""))

    top_var = BooleanVar(value=bool(app.cfg.get("topmost", True)))
    wake_var = BooleanVar(value=bool(app.cfg.get("wake_enabled", False)))
    tts_var = BooleanVar(value=bool(app.cfg.get("tts_enabled", True)))
    child_var = BooleanVar(value=bool(app.cfg.get("child_mode", False)))
    for text, var in (("窗口始终置顶", top_var), ("启用语音唤醒（需服务端配置 ASR）", wake_var),
                      ("朗读回答（语音播报）", tts_var), ("儿童模式", child_var)):
        Checkbutton(win, text=text, variable=var, bg=BG, fg="#374151",
                    font=("Microsoft YaHei", 9), activebackground=BG).pack(anchor="w", padx=22, pady=1)

    actions = Frame(win, bg=BG)
    actions.pack(fill=X, padx=22, pady=(10, 0))
    _button(actions, "声纹档案", lambda: open_voiceprints(app), width=9).pack(side=LEFT)
    _button(actions, "麦克风自检", lambda: open_mic_check(app), width=10).pack(side=LEFT, padx=6)
    _button(actions, "修改密码", lambda: open_password(app), width=9).pack(side=LEFT)
    _button(actions, "清空缓存", lambda: _clear_local(app, win), width=9).pack(side=LEFT, padx=6)

    def save() -> None:
        dnd_text = dnd_e.get().replace("－", "-").replace("—", "-").strip()
        start = end = ""
        if "-" in dnd_text:
            start, end = [part.strip() for part in dnd_text.split("-", 1)]
        if not city.code:
            messagebox.showwarning("请选择城市", "请在「所在城市」中选择省 / 市 / 县区。", parent=win)
            return
        if not hotkeys.is_valid(hotkey.spec):
            messagebox.showwarning("快捷键无效", "请点击快捷键输入框后重新按下组合键。", parent=win)
            return
        server_error = ""
        try:
            app.apply_profile({
                "city": city.label,
                "city_code": city.code,
                "common_places": [p.strip() for p in places_e.get().replace("，", ",").split(",") if p.strip()],
                "language": lang_e.get().strip() or "zh-CN",
                "voice": voice_e.get().strip() or "标准女声",
                "wake_word": wake_e.get().strip() or "小爱同学",
                "hotkey": hotkey.spec,
                "dnd_start": start, "dnd_end": end,
                "topmost": top_var.get(), "child_mode": child_var.get(),
            })
        except ApiError as exc:
            # apply_profile 已先写入本机并标记待上传，网络恢复后会自动同步
            server_error = str(exc)
        app.cfg.update({"wake_enabled": wake_var.get(), "tts_enabled": tts_var.get(),
                        "music_dir": music_e.get().strip()})
        app.save()
        app.apply_local_prefs()
        win.destroy()
        if server_error:
            app.append("meta", "设置已保存到本机，联网后会自动同步到服务端。\n")
            messagebox.showwarning(
                "已保存到本机",
                f"{server_error}\n\n城市与偏好已写入本机，联网后会自动上传服务端。", parent=app.root)
        else:
            app.append("meta", f"设置已更新并同步到服务端（城市：{city.label}）。\n")
        if not getattr(app, "hotkey_ok", True):
            messagebox.showwarning(
                "快捷键未生效",
                f"快捷键 {app.cfg.get('hotkey', '')} 注册失败，可能被其他程序占用。\n"
                "请重新设置一个组合键（读写文件通常需要管理员权限）。", parent=app.root)

    _button(win, "保存设置", save, primary=True, width=16).pack(pady=12, ipady=2)


def open_mic_check(app) -> None:
    """麦克风自检：列出全部输入端点，实测能否真正出数据，并可固定默认设备。"""
    win = _dialog(app, "麦克风自检", 580, 540)
    _title(win, "麦克风自检",
           "选中端点后点「测试所选设备」并说一句话；成功后点「设为默认输入设备」，下次录音会优先使用")

    devices = audio.list_input_devices()
    labels = ["自动探测（推荐）"] + [
        f"{d['index']}. {d['name']}（{d['api']}，{d['channels']}ch，{d['rate']}Hz）"
        for d in devices]
    if not devices:
        labels = ["自动探测（推荐）", "（系统未检测到任何音频输入设备）"]

    listbox = Listbox(win, font=("Microsoft YaHei", 9), height=7, activestyle="none")
    for text in labels:
        listbox.insert(END, text)
    current = app.cfg.get("input_device")
    selected = 0
    if isinstance(current, int):
        for pos, dev in enumerate(devices, start=1):
            if dev["index"] == current:
                selected = pos
    listbox.selection_set(selected)
    listbox.pack(fill=X, padx=22, pady=(2, 8))

    result = Label(win, text="尚未测试。", bg=BG, fg=MUTED, font=("Microsoft YaHei", 9),
                   wraplength=520, justify="left", anchor="w")
    result.pack(fill=X, padx=22)

    busy = {"flag": False}

    def chosen():
        selection = listbox.curselection()
        if not selection or selection[0] == 0 or not devices:
            return None
        return devices[selection[0] - 1]["index"]

    def chosen_label() -> str:
        selection = listbox.curselection()
        return labels[selection[0]] if selection else labels[0]

    def finish(text: str, color: str) -> None:
        busy["flag"] = False
        result.configure(text=text, fg=color)

    def test() -> None:
        if busy["flag"]:
            return
        busy["flag"] = True
        result.configure(text="正在测试… 请对着麦克风说一句话（最长 3 秒）", fg="#d97706")
        device = chosen()
        holder: dict = {"wav": None, "err": ""}
        done = threading.Event()

        def on_done(wav, err) -> None:
            holder["wav"], holder["err"] = wav, err
            done.set()

        def worker() -> None:
            recorder = audio.Recorder()
            recorder.start(on_done, max_seconds=3.0, silence_ms=800, auto_stop=False,
                           device=device, open_timeout=6.0)
            done.wait(10)
            recorder.cancel()
            wav, err = holder["wav"], holder["err"]
            label = getattr(recorder, "active_label", "") or "未确定端点"
            if wav:
                level = audio.rms_of(wav[44:]) if len(wav) > 44 else 0.0
                hint = "收音正常" if level >= 200 else "音量偏低，请靠近麦克风再说一次"
                text = (f"成功：{label}，录到 {audio.wav_duration(wav):.1f} 秒，"
                        f"音量 {level:.0f}（{hint}）")
                color = "#059669"
            else:
                text = f"失败：{err or '没有录到音频'}\n{getattr(recorder, 'last_diagnostic', '')}"
                color = "#dc2626"
            app.post(lambda: finish(text, color))

        threading.Thread(target=worker, daemon=True).start()

    def save() -> None:
        app.cfg["input_device"] = chosen()
        app.save()
        name = chosen_label()
        app.append("meta", f"输入设备已设为：{name}\n")
        # 换设备要重建常驻唤醒流，否则仍旧占用旧端点
        try:
            app._stop_wake_loop()
            app._start_wake_loop()
        except Exception:  # noqa: BLE001 - 设置页不应因此失败
            pass
        finish(f"已保存：{name}", "#059669")

    row = Frame(win, bg=BG)
    row.pack(fill=X, padx=22, pady=12)
    _button(row, "测试所选设备", test, primary=True, width=13).pack(side=LEFT)
    _button(row, "设为默认输入设备", save, width=15).pack(side=LEFT, padx=8)
    _button(row, "刷新列表", lambda: (win.destroy(), open_mic_check(app)), width=9).pack(side=LEFT)


def _clear_local(app, parent) -> None:
    if not messagebox.askyesno("清空本地缓存", "将清除本地设备缓存、对话内容与登录令牌以外的配置，"
                                               "服务端历史不受影响。继续吗？", parent=parent):
        return
    app.cfg["local_devices"] = {}
    app.cfg["conversation_id"] = ""
    app.local_devices = {}
    app.save()
    app.clear_chat()
    app.append("meta", "本地缓存已清空。\n")


def open_password(app) -> None:
    win = _dialog(app, "修改密码", 380, 300)
    _title(win, "修改密码")
    old_e = _field(win, "原密码", show="*")
    new_e = _field(win, "新密码", show="*")
    confirm_e = _field(win, "确认密码", show="*")

    def submit() -> None:
        if len(new_e.get()) < 6:
            messagebox.showwarning("提示", "新密码至少 6 位", parent=win)
            return
        if new_e.get() != confirm_e.get():
            messagebox.showwarning("提示", "两次输入的新密码不一致", parent=win)
            return
        try:
            app.api.change_password(old_e.get(), new_e.get(), confirm_e.get())
        except ApiError as exc:
            messagebox.showerror("修改失败", str(exc), parent=win)
            return
        messagebox.showinfo("成功", "密码已修改，请重新登录。", parent=win)
        win.destroy()
        app.logout()

    _button(win, "确认修改", submit, primary=True, width=14).pack(pady=14, ipady=2)


# --------------------------------------------------------------------------
# 历史
# --------------------------------------------------------------------------

def open_history(app) -> None:
    win = _dialog(app, "历史记录", 700, 480)
    _title(win, "历史记录", "支持按关键字检索，并可导出 CSV")
    bar = Frame(win, bg=BG)
    bar.pack(fill=X, padx=16, pady=(0, 6))
    keyword = Entry(bar, font=("Microsoft YaHei", 9), relief="solid", bd=1)
    keyword.pack(side=LEFT, fill=X, expand=True, ipady=3)
    tree = ttk.Treeview(win, columns=("time", "intent", "text", "status", "ms"),
                        show="headings", height=14)
    for key, label, width in (("time", "时间", 150), ("intent", "意图", 90),
                              ("text", "指令", 260), ("status", "状态", 70), ("ms", "耗时", 60)):
        tree.heading(key, text=label)
        tree.column(key, width=width, anchor="w")
    tree.pack(fill=BOTH, expand=True, padx=16)
    scroll = Scrollbar(win)
    scroll.pack(side=RIGHT, fill=Y)

    def load() -> None:
        for item in tree.get_children():
            tree.delete(item)
        try:
            rows = app.api.history(limit=200, keyword=keyword.get().strip())
        except ApiError as exc:
            messagebox.showerror("读取失败", str(exc), parent=win)
            return
        for row in rows:
            tree.insert("", END, values=(
                row["created_at"][:19].replace("T", " "), row["intent"],
                row["recognized_text"][:60], row["status"], row["latency_ms"],
            ))

    def export() -> None:
        try:
            data = app.api.export_history()
        except ApiError as exc:
            messagebox.showerror("导出失败", str(exc), parent=win)
            return
        path = app.root.tk.call("tk_getSaveFile", parent=win, defaultextension=".csv",
                                filetypes=[("CSV", "*.csv")], initialfile="dxa-history.csv")
        if not path:
            return
        with open(path, "wb") as file:
            file.write(data)
        messagebox.showinfo("导出成功", f"已保存到：{path}", parent=win)

    def clear() -> None:
        if not messagebox.askyesno("清空历史", "确定清空服务端全部指令历史？此操作不可恢复。", parent=win):
            return
        try:
            app.api.clear_history()
        except ApiError as exc:
            messagebox.showerror("清空失败", str(exc), parent=win)
            return
        load()

    _button(bar, "搜索", load, width=8).pack(side=LEFT, padx=6)
    _button(bar, "全部", lambda: (keyword.delete(0, END), load()), width=6).pack(side=LEFT)
    _button(bar, "导出", export, width=8).pack(side=LEFT, padx=6)
    _button(bar, "清空", clear, width=8).pack(side=LEFT)
    load()


# --------------------------------------------------------------------------
# 自定义技能
# --------------------------------------------------------------------------

def open_skills(app) -> None:
    win = _dialog(app, "自定义技能", 640, 500)
    _title(win, "自定义技能", "为固定问题配置答案，命中时优先于大模型回答")
    tree = ttk.Treeview(win, columns=("question", "answer", "enabled"), show="headings", height=12)
    for key, label, width in (("question", "问题", 220), ("answer", "答案", 320), ("enabled", "启用", 60)):
        tree.heading(key, text=label)
        tree.column(key, width=width, anchor="w")
    tree.pack(fill=BOTH, expand=True, padx=16, pady=(0, 6))
    cache: dict[str, dict] = {}

    def load() -> None:
        for item in tree.get_children():
            tree.delete(item)
        try:
            rows = app.api.skills()
        except ApiError as exc:
            messagebox.showerror("读取失败", str(exc), parent=win)
            return
        cache.clear()
        for row in rows:
            cache[row["id"]] = row
            tree.insert("", END, iid=row["id"], values=(
                row["question"], row["answer"][:60], "是" if row["enabled"] else "否"))

    def add_or_update() -> None:
        dialog = _dialog(app, "编辑技能", 420, 300)
        _title(dialog, "编辑技能")
        q_e = _field(dialog, "问题", "")
        a_e = _field(dialog, "答案", "")
        enabled = BooleanVar(value=True)
        Checkbutton(dialog, text="启用", variable=enabled, bg=BG,
                    font=("Microsoft YaHei", 9)).pack(anchor="w", padx=22)

        def save() -> None:
            if len(q_e.get().strip()) < 2 or len(a_e.get().strip()) < 1:
                messagebox.showwarning("提示", "问题和答案都要填写", parent=dialog)
                return
            try:
                app.api.create_skill(q_e.get().strip(), a_e.get().strip(), enabled.get())
            except ApiError as exc:
                messagebox.showerror("保存失败", str(exc), parent=dialog)
                return
            dialog.destroy()
            load()

        _button(dialog, "保存", save, primary=True, width=10).pack(pady=12)

    def toggle() -> None:
        selection = tree.selection()
        if not selection:
            return
        row = cache.get(selection[0])
        if not row:
            return
        try:
            app.api.update_skill(row["id"], row["question"], row["answer"], not row["enabled"])
        except ApiError as exc:
            messagebox.showerror("操作失败", str(exc), parent=win)
            return
        load()

    def remove() -> None:
        selection = tree.selection()
        if not selection:
            return
        if not messagebox.askyesno("删除技能", "确定删除选中的技能吗？", parent=win):
            return
        try:
            app.api.delete_skill(selection[0])
        except ApiError as exc:
            messagebox.showerror("删除失败", str(exc), parent=win)
            return
        load()

    bar = Frame(win, bg=BG)
    bar.pack(fill=X, padx=16, pady=(0, 12))
    _button(bar, "新增/修改", add_or_update, primary=True, width=12).pack(side=LEFT)
    _button(bar, "启用/停用", toggle, width=12).pack(side=LEFT, padx=6)
    _button(bar, "删除", remove, width=8).pack(side=LEFT)
    load()


# --------------------------------------------------------------------------
# 提醒与备忘
# --------------------------------------------------------------------------

def open_reminders(app) -> None:
    win = _dialog(app, "提醒与备忘", 620, 520)
    _title(win, "提醒与备忘", "闹钟、倒计时、定时提醒与日常待办")
    notebook = ttk.Notebook(win)
    notebook.pack(fill=BOTH, expand=True, padx=16, pady=(0, 10))

    reminder_tab = Frame(notebook, bg=BG)
    memo_tab = Frame(notebook, bg=BG)
    notebook.add(reminder_tab, text="提醒 / 闹钟")
    notebook.add(memo_tab, text="备忘 / 待办")

    r_tree = ttk.Treeview(reminder_tab, columns=("text", "due", "status"), show="headings", height=9)
    for key, label, width in (("text", "内容", 260), ("due", "时间", 160), ("status", "状态", 80)):
        r_tree.heading(key, text=label)
        r_tree.column(key, width=width, anchor="w")
    r_tree.pack(fill=BOTH, expand=True, padx=6, pady=6)
    r_bar = Frame(reminder_tab, bg=BG)
    r_bar.pack(fill=X, padx=6, pady=(0, 8))
    r_text = Entry(r_bar, font=("Microsoft YaHei", 9), relief="solid", bd=1)
    r_text.pack(side=LEFT, fill=X, expand=True, ipady=3)
    r_text.insert(0, "10 分钟后提醒我喝水")

    def load_reminders() -> None:
        for item in r_tree.get_children():
            r_tree.delete(item)
        try:
            rows = app.api.reminders()
        except ApiError as exc:
            messagebox.showerror("读取失败", str(exc), parent=win)
            return
        for row in rows:
            r_tree.insert("", END, iid=row["id"], values=(
                row["text"], row["due_at"][:19].replace("T", " "), row["status"]))

    def add_reminder() -> None:
        text = r_text.get().strip()
        if not text:
            return
        try:
            app.api.create_reminder(text)
        except ApiError as exc:
            messagebox.showerror("创建失败", str(exc), parent=win)
            return
        load_reminders()

    def delete_reminder() -> None:
        selection = r_tree.selection()
        if not selection:
            return
        try:
            app.api.delete_reminder(selection[0])
        except ApiError as exc:
            messagebox.showerror("删除失败", str(exc), parent=win)
            return
        load_reminders()

    _button(r_bar, "添加", add_reminder, primary=True, width=8).pack(side=LEFT, padx=6)
    _button(r_bar, "删除", delete_reminder, width=8).pack(side=LEFT)

    m_tree = ttk.Treeview(memo_tab, columns=("content", "created"), show="headings", height=9)
    m_tree.heading("content", text="内容")
    m_tree.column("content", width=380, anchor="w")
    m_tree.heading("created", text="创建时间")
    m_tree.column("created", width=150, anchor="w")
    m_tree.pack(fill=BOTH, expand=True, padx=6, pady=6)
    m_bar = Frame(memo_tab, bg=BG)
    m_bar.pack(fill=X, padx=6, pady=(0, 8))
    m_text = Entry(m_bar, font=("Microsoft YaHei", 9), relief="solid", bd=1)
    m_text.pack(side=LEFT, fill=X, expand=True, ipady=3)
    cache: dict[str, dict] = {}

    def load_memos() -> None:
        for item in m_tree.get_children():
            m_tree.delete(item)
        try:
            rows = app.api.memos()
        except ApiError as exc:
            messagebox.showerror("读取失败", str(exc), parent=win)
            return
        cache.clear()
        for row in rows:
            cache[row["id"]] = row
            m_tree.insert("", END, iid=row["id"], values=(row["content"], row["created_at"][:19]))

    def add_memo() -> None:
        content = m_text.get().strip()
        if not content:
            return
        try:
            app.api.create_memo(content)
        except ApiError as exc:
            messagebox.showerror("保存失败", str(exc), parent=win)
            return
        m_text.delete(0, END)
        load_memos()

    def finish_memo() -> None:
        selection = m_tree.selection()
        if not selection or selection[0] not in cache:
            return
        row = cache[selection[0]]
        try:
            app.api.finish_memo(row["id"], row["content"])
        except ApiError as exc:
            messagebox.showerror("操作失败", str(exc), parent=win)
            return
        load_memos()

    def delete_memo() -> None:
        selection = m_tree.selection()
        if not selection:
            return
        try:
            app.api.delete_memo(selection[0])
        except ApiError as exc:
            messagebox.showerror("删除失败", str(exc), parent=win)
            return
        load_memos()

    _button(m_bar, "添加", add_memo, primary=True, width=8).pack(side=LEFT, padx=6)
    _button(m_bar, "完成", finish_memo, width=8).pack(side=LEFT)
    _button(m_bar, "删除", delete_memo, width=8).pack(side=LEFT, padx=6)

    load_reminders()
    load_memos()


# --------------------------------------------------------------------------
# 声纹档案
# --------------------------------------------------------------------------

def open_voiceprints(app) -> None:
    win = _dialog(app, "声纹档案", 460, 440)
    _title(win, "声纹档案", "为家庭成员登记声纹后，对话会标注说话人（轻量特征，仅本地保存）")
    name_e = _field(win, "成员称呼", "")
    listbox = Listbox(win, height=8)
    listbox.pack(fill=BOTH, expand=True, padx=22, pady=6)
    status = Label(win, text="", bg=BG, fg=MUTED, font=("Microsoft YaHei", 9))
    status.pack(fill=X, padx=22)

    def refresh() -> None:
        listbox.delete(0, END)
        for item in app.cfg.get("voiceprints", []):
            listbox.insert(END, item.get("name", ""))

    recorder = audio.Recorder()
    samples: list[list[float]] = []

    def record() -> None:
        name = name_e.get().strip()
        if not name:
            messagebox.showwarning("提示", "请先填写成员称呼", parent=win)
            return
        if not recorder.available:
            messagebox.showerror("无法录音", "当前环境未安装 sounddevice，无法录制声纹", parent=win)
            return
        samples.clear()
        status.configure(text="请连续朗读 3 句话，正在录音…", fg="#dc2626")

        def capture(index: int) -> None:
            if index >= 3:
                save(name)
                return
            status.configure(text=f"第 {index + 1}/3 段录音中，请说话…", fg="#dc2626")

            def done(wav, error) -> None:
                if wav:
                    samples.append(audio.voiceprint_vector(wav))
                app.post(lambda: capture(index + 1))

            recorder.start(done, max_seconds=4, silence_ms=600)

        capture(0)

    def save(name: str) -> None:
        vectors = [v for v in samples if v]
        if len(vectors) < 2:
            status.configure(text="录音样本不足，请重试", fg="#dc2626")
            return
        averaged = [round(sum(column) / len(vectors), 5) for column in zip(*vectors)]
        profiles = [p for p in app.cfg.get("voiceprints", []) if p.get("name") != name]
        profiles.append({"name": name, "vector": averaged,
                         "created_at": datetime.now().isoformat(timespec="seconds")})
        app.cfg["voiceprints"] = profiles
        app.save()
        try:
            app.api.update_profile(voiceprints=profiles)
        except ApiError:
            pass
        status.configure(text=f"已保存 {name} 的声纹", fg="#16a34a")
        refresh()

    def remove() -> None:
        selection = listbox.curselection()
        if not selection:
            return
        name = listbox.get(selection[0])
        app.cfg["voiceprints"] = [p for p in app.cfg.get("voiceprints", []) if p.get("name") != name]
        app.save()
        try:
            app.api.update_profile(voiceprints=app.cfg["voiceprints"])
        except ApiError:
            pass
        refresh()

    bar = Frame(win, bg=BG)
    bar.pack(fill=X, padx=22, pady=10)
    _button(bar, "录音登记", record, primary=True, width=12).pack(side=LEFT)
    _button(bar, "删除", remove, width=8).pack(side=LEFT, padx=6)
    refresh()
