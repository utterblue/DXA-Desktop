"""客户端对话框：设置（模型 / 语音 / 界面）、历史、自定义技能、提醒与备忘、麦克风自检。

单机版没有登录、账号、设备授权这些概念，所有参数都写在本机 settings.json 与
client.json 里，不存在任何服务端交互。
"""
from __future__ import annotations

import os
import threading
from tkinter import (
    BOTH, DISABLED, END, HORIZONTAL, LEFT, NORMAL, RIGHT, X, Y, BooleanVar, Button,
    Checkbutton, Entry, Frame, Label, Listbox, Scale, Scrollbar, StringVar, Toplevel,
    filedialog, messagebox, ttk,
)

import audio
import dpi
import hotkeys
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
    # 宽高按当前 DPI 等比放大；再按屏幕留余量，避免 150% 屏上固定高度的弹窗超出屏幕
    width, height = dpi.clamp_to_screen(win, dpi.px(width), dpi.px(height))
    _center(win, width, height)
    return win


def _title(win, text: str, sub: str = "") -> None:
    Label(win, text=text, bg=BG, fg="#111827",
          font=("Microsoft YaHei", 13, "bold")).pack(anchor="w", padx=22, pady=(18, 2))
    if sub:
        Label(win, text=sub, bg=BG, fg=MUTED, font=("Microsoft YaHei", 9),
              wraplength=dpi.px(420), justify="left").pack(anchor="w", padx=22, pady=(0, 10))


def _field(win, label: str, value: str = "", show: str = "", width: int = 26) -> Entry:
    row = Frame(win, bg=BG)
    row.pack(fill=X, padx=22, pady=4)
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
        row.pack(fill=X, padx=22, pady=4)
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
    row.pack(fill=X, padx=22, pady=4)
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
                    anchor="w", wraplength=dpi.px(520), justify="left")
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
# 设置
# --------------------------------------------------------------------------

def _hint(parent, text: str, color: str = MUTED) -> Label:
    label = Label(parent, text=text, bg=BG, fg=color, font=("Microsoft YaHei", 8),
                  wraplength=dpi.px(500), justify="left", anchor="w")
    label.pack(fill=X, padx=22, pady=(0, 2))
    return label


def _combo_row(parent, label: str, values: list[str], current: str,
               editable: bool = False) -> StringVar:
    """一行「标签 + 下拉框」。editable 时允许手输，音色和模型名常不在预设里。"""
    row = Frame(parent, bg=BG)
    row.pack(fill=X, padx=22, pady=4)
    Label(row, text=label, bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
          width=9, anchor="w").pack(side=LEFT)
    var = StringVar(value=current)
    combo = ttk.Combobox(row, textvariable=var, values=values,
                         state="normal" if editable else "readonly",
                         font=("Microsoft YaHei", 9))
    combo.pack(side=LEFT, fill=X, expand=True, ipady=3)
    return var


TTS_VOICES = [
    "zh-CN-XiaoxiaoNeural",   # 晓晓，女声，默认
    "zh-CN-XiaoyiNeural",     # 晓伊，女声，偏年轻
    "zh-CN-YunxiNeural",      # 云希，男声
    "zh-CN-YunjianNeural",    # 云健，男声，浑厚
    "zh-CN-YunyangNeural",    # 云扬，男声，播音腔
]


def open_settings(app) -> None:
    """单机版设置：模型 / 语音 / 界面 / 天气四页，全部写本机文件；只有点「测试」才联网。"""
    settings = app.api.settings
    win = _dialog(app, "设置", 620, 720)
    _title(win, "设置", f"全部保存在本机：{settings.path}")

    footer = Frame(win, bg=BG)
    footer.pack(side="bottom", fill=X, padx=22, pady=(6, 14))
    nb = ttk.Notebook(win)
    nb.pack(fill=BOTH, expand=True, padx=16, pady=(0, 2))
    model_page = Frame(nb, bg=BG)
    voice_page = Frame(nb, bg=BG)
    ui_page = Frame(nb, bg=BG)
    weather_page = Frame(nb, bg=BG)
    nb.add(model_page, text="  模型  ")
    nb.add(voice_page, text="  语音  ")
    nb.add(ui_page, text="  界面  ")
    nb.add(weather_page, text="  天气  ")

    # ------------------------------------------------------------------
    # 模型
    # ------------------------------------------------------------------
    base_e = _field(model_page, "服务地址", str(settings.get("llm_base") or ""))
    _hint(model_page, "填在线服务兼容 OpenAI 的 /v1 地址，例如 https://api.deepseek.com/v1、"
                      "https://api.siliconflow.cn/v1；本机 Ollama 则是 http://127.0.0.1:11434/v1。")
    model_e = _field(model_page, "模型名", str(settings.get("llm_model")))
    key_e = _field(model_page, "API Key", show="*")
    key_state = settings.public_view()
    key_hint = _hint(model_page, ("已保存：" + key_state["llm_key"]) if key_state["llm_key_set"]
                     else "未设置。本地 Ollama 一般不需要 Key；留空表示保持现状。")

    temp_e = _field(model_page, "温度", str(settings.get("llm_temperature")))
    tokens_e = _field(model_page, "回复上限", str(settings.get("llm_max_tokens")))
    timeout_e = _field(model_page, "超时秒", str(settings.get("llm_timeout")))

    models_box = Listbox(model_page, height=4, font=("Microsoft YaHei", 9), activestyle="none")
    models_box.pack(fill=X, padx=22, pady=(8, 0))
    result = _hint(model_page, "点「测试连接」可确认地址与模型是否可用。")
    busy = {"flag": False}

    def fill_model(_event=None) -> None:
        selection = models_box.curselection()
        if selection:
            model_e.delete(0, END)
            model_e.insert(0, models_box.get(selection[0]))

    models_box.bind("<Double-Button-1>", fill_model)

    def finish(text: str, color: str) -> None:
        busy["flag"] = False
        result.configure(text=text, fg=color)

    def test_connection() -> None:
        if busy["flag"]:
            return
        busy["flag"] = True
        result.configure(text="正在连接模型服务…", fg="#d97706")
        base = base_e.get().strip()
        model = model_e.get().strip()
        key = key_e.get().strip() or settings.llm_key

        def worker() -> None:
            from core.llm import LLMClient, LLMError
            client = LLMClient(base, model, key, timeout=15)
            try:
                names = client.models()
            except LLMError as exc:
                app.post(lambda: finish(f"连不上：{exc.message} {exc.hint}".strip(), "#dc2626"))
                return

            def apply_result() -> None:
                models_box.delete(0, END)
                for name in names:
                    models_box.insert(END, name)
                if not names:
                    finish("服务可达，但还没有下载任何模型（ollama pull 一个再来）。", "#d97706")
                elif model and model not in names:
                    finish(f"服务可达，但列表里没有 {model}；双击下面可用模型填入。", "#d97706")
                else:
                    finish(f"连接正常，可用模型 {len(names)} 个。", "#059669")

            app.post(apply_result)

        threading.Thread(target=worker, daemon=True).start()

    model_actions = Frame(model_page, bg=BG)
    model_actions.pack(fill=X, padx=22, pady=(6, 0))
    _button(model_actions, "测试连接", test_connection, primary=True, width=11).pack(side=LEFT)

    def clear_key() -> None:
        settings.set_llm_key("")
        key_e.delete(0, END)
        key_hint.configure(text="已清除本机保存的 API Key。", fg="#059669")

    _button(model_actions, "清除已存 Key", clear_key, width=12).pack(side=LEFT, padx=8)

    # ------------------------------------------------------------------
    # 语音
    # ------------------------------------------------------------------
    wake_var = BooleanVar(value=bool(app.cfg.get("wake_enabled", True)))
    tts_var = BooleanVar(value=bool(app.cfg.get("tts_enabled", True)))
    toggle_row = Frame(voice_page, bg=BG)
    toggle_row.pack(fill=X, padx=22, pady=(2, 0))
    for text, var in (("语音唤醒（说唤醒词开始对话）", wake_var),
                      ("朗读回答", tts_var)):
        Checkbutton(toggle_row, text=text, variable=var,
                    bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
                    activebackground=BG).pack(side=LEFT, padx=(0, 16))
    wake_e = _field(voice_page, "唤醒词", app.cfg.get("wake_word", "小爱同学"))

    Label(voice_page, text="语音识别", bg=BG, fg="#111827",
          font=("Microsoft YaHei", 9, "bold")).pack(anchor="w", padx=22, pady=(5, 0))
    asr_engine = _combo_row(voice_page, "识别方式", ["auto", "online", "local", "off"],
                            str(settings.get("asr_engine") or "auto"))
    asr_base = _field(voice_page, "在线识别地址", str(settings.get("asr_base") or ""))
    asr_model = _field(voice_page, "在线识别模型", str(settings.get("asr_model") or "whisper-1"))
    asr_size = _combo_row(voice_page, "本地模型", ["tiny", "base", "small", "medium"],
                          str(settings.get("asr_model_size") or "base"))
    lang_e = _field(voice_page, "识别语言", str(settings.get("asr_language")))
    asr_device = _combo_row(voice_page, "本地识别设备", ["auto", "cpu", "cuda"],
                            str(settings.get("asr_device")))
    _hint(voice_page, "auto = 有本地识别就用本地，否则在线；off 只用打字。"
                      "在线地址留空 = 跟大模型同一个服务。"
                      "本地模型 base 最快；识别错字多就换 small（约 460 MB，更准也慢些）。")

    local_rec = getattr(app.api.recognizer, "local", None)

    def local_state() -> tuple[str, str]:
        if local_rec is None or not getattr(local_rec, "available", False):
            return ("这个 exe 没内置本地识别（轻量版）：可换全量版，或填在线识别地址。", "#d97706")
        if local_rec.model_present:
            return (f"本机识别就绪：{local_rec.label}，模型 {local_rec.model_size_mb:.0f} MB，"
                    "录音不出本机。", "#059669")
        return ("本机识别已内置，模型待下载（首次识别自动下；base 约 150 MB、"
                "small 约 460 MB，也可点右侧按钮）。", "#d97706")

    status_row = Frame(voice_page, bg=BG)
    status_row.pack(fill=X, padx=22, pady=(0, 2))
    status_text, status_color = local_state()
    status_label = Label(status_row, text=status_text, bg=BG, fg=status_color,
                         font=("Microsoft YaHei", 8), wraplength=dpi.px(430), justify="left",
                         anchor="w")
    status_label.pack(side=LEFT, fill=X, expand=True)

    def prepare_local() -> None:
        if local_rec is None:
            return
        prepare_btn.configure(text="准备中…", state=DISABLED)

        def worker() -> None:
            try:
                detail = local_rec.prepare()
                message, color = f"本机识别已就绪：{detail}", "#059669"
            except Exception as exc:  # noqa: BLE001 - 下载或加载失败要如实回报
                message, color = f"本地模型准备失败：{str(exc)[:180]}", "#b91c1c"

            def apply() -> None:
                status_label.configure(text=message, fg=color)
                prepare_btn.configure(text="下载/检查模型", state=NORMAL)

            app.post(apply)

        threading.Thread(target=worker, daemon=True).start()

    prepare_btn = _button(status_row, "下载/检查模型", prepare_local, width=13)
    prepare_btn.pack(side=RIGHT, padx=(6, 0))
    _hint(voice_page, f"当前生效：{app.api.recognizer.label}", "#2563eb")

    Label(voice_page, text="语音合成", bg=BG, fg="#111827",
          font=("Microsoft YaHei", 9, "bold")).pack(anchor="w", padx=22, pady=(5, 0))
    tts_engine = _combo_row(voice_page, "播报引擎", ["edge", "sapi"], str(settings.get("tts_engine")))
    voice_e = _combo_row(voice_page, "音色", TTS_VOICES, str(settings.get("tts_voice")),
                         editable=True)
    _hint(voice_page, "edge 音质好但需要联网，失败会自动改用 Windows 自带的 sapi（离线可用）。")

    voice_actions = Frame(voice_page, bg=BG)
    voice_actions.pack(fill=X, padx=22, pady=(4, 0))
    _button(voice_actions, "麦克风自检", lambda: open_mic_check(app), width=11).pack(side=LEFT)
    _button(voice_actions, "试听", lambda: _test_voice(app, win, voice_e.get().strip(),
                                                     tts_engine.get().strip(), tts_var.get()),
            width=8).pack(side=LEFT, padx=8)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    nick_e = _field(ui_page, "称呼", str(settings.get("nickname")))
    _hint(ui_page, "称呼用于模型回答时的语气；留空就直接称呼“你”。")
    city = _city_field(ui_page, app, CityField(app.cfg.get("city_code") or
                                               str(settings.get("city_code") or ""),
                                               app.cfg.get("city") or str(settings.get("city") or "")))

    vol_row = Frame(ui_page, bg=BG)
    vol_row.pack(fill=X, padx=22, pady=5)
    Label(vol_row, text="播报音量", bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
          width=9, anchor="w").pack(side=LEFT)
    volume_scale = Scale(vol_row, from_=0, to=100, orient=HORIZONTAL, bg=BG,
                         highlightthickness=0, length=200, showvalue=True)
    volume_scale.set(int(app.cfg.get("volume", 60)))
    volume_scale.pack(side=LEFT)

    top_var = BooleanVar(value=bool(app.cfg.get("topmost", True)))
    Checkbutton(ui_page, text="窗口始终置顶", variable=top_var, bg=BG, fg="#374151",
                font=("Microsoft YaHei", 9), activebackground=BG).pack(anchor="w", padx=22, pady=2)

    hotkey = _hotkey_field(ui_page, app.cfg.get("hotkey", "Alt+V"))

    dnd_e = _field(ui_page, "免打扰", f"{app.cfg.get('dnd_start', '')}-{app.cfg.get('dnd_end', '')}")
    _hint(ui_page, "免打扰时段内不播报（例如 22:30-07:00）；留空表示全天播报。")

    music_row = Frame(ui_page, bg=BG)
    music_row.pack(fill=X, padx=22, pady=5)
    Label(music_row, text="音乐目录", bg=BG, fg="#374151", font=("Microsoft YaHei", 9),
          width=9, anchor="w").pack(side=LEFT)
    music_e = Entry(music_row, font=("Microsoft YaHei", 9), relief="solid", bd=1,
                    highlightthickness=0)
    music_e.insert(0, str(app.cfg.get("music_dir", "")))
    music_e.pack(side=LEFT, fill=X, expand=True, ipady=4)
    _button(music_row, "浏览", lambda: _pick_dir(music_e), width=6).pack(side=LEFT, padx=(8, 0))

    data_actions = Frame(ui_page, bg=BG)
    data_actions.pack(fill=X, padx=22, pady=(10, 0))
    _button(data_actions, "清空对话", lambda: (app.clear_chat(), win.destroy()), width=9).pack(side=LEFT)
    _button(data_actions, "打开数据目录", lambda: os.startfile(str(settings.path.parent)),
            width=12).pack(side=LEFT, padx=8)

    # ------------------------------------------------------------------
    # 天气
    # ------------------------------------------------------------------
    w_source = _combo_row(weather_page, "数据源", ["builtin", "qweather"],
                          str(settings.get("weather_source") or "builtin"))
    _hint(weather_page, "builtin = 内置 Open-Meteo，免 Key、打开就能用；"
                        "qweather = 和风天气，需要填 Key（免费额度以官网为准）。"
                        "城市在「界面」页选择，天气按所选城市的区县经纬度查询，结果缓存 10 分钟。")
    w_host_e = _field(weather_page, "和风 Host", str(settings.get("weather_host") or ""))
    _hint(weather_page, "和风账号若给了项目专属 API Host（形如 https://xxx.qweatherapi.com），填这里；"
                        "留空用 https://devapi.qweather.com。")
    w_key_e = _field(weather_page, "和风 Key", show="*")
    w_state = settings.public_view()
    w_key_hint = _hint(weather_page, ("已保存：" + w_state["weather_key"]) if w_state["weather_key_set"]
                       else "仅 qweather 源需要；Key 加密保存在本机，留空表示保持现状。")
    w_result = _hint(weather_page, "点「测试天气」用当前填的值查一次（无需先保存；"
                                   "城市以「界面」页当前选择为准）。")
    w_busy = {"flag": False}

    def test_weather() -> None:
        if w_busy["flag"]:
            return
        w_busy["flag"] = True
        w_result.configure(text="正在查询天气…", fg="#d97706")
        source = w_source.get().strip() or "builtin"
        key = w_key_e.get().strip() or settings.weather_key
        host = w_host_e.get().strip()

        def worker() -> None:
            from core import weather as weather_mod
            try:
                report = weather_mod.get_weather(
                    settings, days=1, timeout=5, use_cache=False,
                    source=source, key=key, host=host,
                    city_code=city.code or "", city_name=city.label)
                message, color = weather_mod.brief(report), "#059669"
            except weather_mod.WeatherError as exc:
                message, color = f"查询失败：{exc}", "#dc2626"
            except Exception as exc:  # noqa: BLE001 - 测试按钮要如实显示原因
                message, color = f"查询失败：{type(exc).__name__}: {str(exc)[:120]}", "#dc2626"

            def apply() -> None:
                w_busy["flag"] = False
                w_result.configure(text=message, fg=color)

            app.post(apply)

        threading.Thread(target=worker, daemon=True).start()

    w_actions = Frame(weather_page, bg=BG)
    w_actions.pack(fill=X, padx=22, pady=(6, 0))
    _button(w_actions, "测试天气", test_weather, primary=True, width=11).pack(side=LEFT)

    def clear_weather_key() -> None:
        settings.set_weather_key("")
        w_key_e.delete(0, END)
        w_key_hint.configure(text="已清除本机保存的和风天气 Key。", fg="#059669")

    _button(w_actions, "清除已存 Key", clear_weather_key, width=12).pack(side=LEFT, padx=8)

    # ------------------------------------------------------------------
    # 保存
    # ------------------------------------------------------------------
    def save() -> None:
        base = base_e.get().strip()
        model = model_e.get().strip()
        if not base:
            messagebox.showwarning("需要服务地址",
                                   "请填写兼容 OpenAI 的服务地址，\n"
                                   "例如 https://api.deepseek.com/v1", parent=win)
            return
        if not model:
            messagebox.showwarning("需要模型名", "请填写模型名，例如 deepseek-chat。", parent=win)
            return
        if not hotkeys.is_valid(hotkey.spec):
            messagebox.showwarning("快捷键无效", "请点击快捷键输入框后重新按下组合键。", parent=win)
            return
        try:
            temperature = max(0.0, min(2.0, float(temp_e.get().strip() or 0.6)))
            max_tokens = max(64, int(float(tokens_e.get().strip() or 800)))
            timeout = max(10, int(float(timeout_e.get().strip() or 90)))
        except ValueError:
            messagebox.showwarning("数值无效", "温度、回复上限、超时都要填数字。", parent=win)
            return
        dnd_text = dnd_e.get().replace("－", "-").replace("—", "-").strip()
        dnd_start = dnd_end = ""
        if "-" in dnd_text:
            dnd_start, dnd_end = [part.strip() for part in dnd_text.split("-", 1)]
        city_label = city.label or str(settings.get("city") or "")

        settings.update(
            llm_base=base, llm_model=model, llm_temperature=temperature,
            llm_max_tokens=max_tokens, llm_timeout=timeout,
            asr_engine=asr_engine.get().strip() or "auto",
            asr_base=asr_base.get().strip(),
            asr_model=asr_model.get().strip() or "whisper-1",
            asr_model_size=asr_size.get().strip() or "base",
            asr_language=lang_e.get().strip() or "zh",
            asr_device=asr_device.get().strip() or "auto",
            tts_engine=tts_engine.get().strip() or "edge",
            tts_voice=voice_e.get().strip() or "zh-CN-XiaoxiaoNeural",
            nickname=nick_e.get().strip(),
            city=city_label, city_code=city.code or "",
            weather_source=w_source.get().strip() or "builtin",
            weather_host=w_host_e.get().strip(),
        )
        if key_e.get().strip():
            settings.set_llm_key(key_e.get().strip())
        if w_key_e.get().strip():
            settings.set_weather_key(w_key_e.get().strip())
        app.cfg.update({
            "wake_enabled": bool(wake_var.get()),
            "wake_word": wake_e.get().strip() or "小爱同学",
            "tts_enabled": bool(tts_var.get()),
            "topmost": bool(top_var.get()),
            "volume": int(volume_scale.get()),
            "hotkey": hotkey.spec,
            "dnd_start": dnd_start, "dnd_end": dnd_end,
            "music_dir": music_e.get().strip(),
            "city": city_label, "city_code": city.code or "",
        })
        app.save()
        app.rebuild_api()
        app.media.set_volume(int(volume_scale.get()))
        app.apply_local_prefs()
        win.destroy()
        app.append("meta", f"设置已保存：模型 {model}，播报{'开' if tts_var.get() else '关'}，"
                           f"唤醒{'开' if wake_var.get() else '关'}。\n")
        if not getattr(app, "hotkey_ok", True):
            messagebox.showwarning(
                "快捷键未生效",
                f"快捷键 {app.cfg.get('hotkey', '')} 注册失败，可能被其他程序占用。\n"
                "请重新设置一个组合键（读写按键通常需要管理员权限）。", parent=app.root)

    _button(footer, "取消", win.destroy, width=9).pack(side=RIGHT)
    _button(footer, "保存设置", save, primary=True, width=14).pack(side=RIGHT, padx=8)


def _pick_dir(entry) -> None:
    """选目录并回填到输入框。"""
    path = filedialog.askdirectory(initialdir=entry.get().strip() or os.path.expanduser("~"))
    if path:
        entry.delete(0, END)
        entry.insert(0, os.path.normpath(path))


def _test_voice(app, parent, voice: str, engine: str, enabled: bool) -> None:
    """按当前页面上填的音色试播一句，不用先保存。"""
    if not enabled:
        messagebox.showinfo("播报已关闭", "先勾选「朗读回答」再试听。", parent=parent)
        return
    text = "你好，我是 DXA，语音设置已经生效。"

    def worker() -> None:
        from core.tts import Speaker, TTSError
        try:
            data, mime = Speaker(engine, voice).synthesize(text)
        except TTSError as exc:
            app.post(lambda: messagebox.showerror("试听失败", str(exc), parent=parent))
            return
        audio.AudioPlayer().play(data, mime, int(app.cfg.get("volume", 60)))

    threading.Thread(target=worker, daemon=True).start()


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
                   wraplength=dpi.px(520), justify="left", anchor="w")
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
        if not messagebox.askyesno("清空历史", "确定清空本机全部指令历史？此操作不可恢复。", parent=win):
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
