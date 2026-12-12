"""单机版数据访问层：方法名与原来的 HTTP 客户端一一对应，界面代码几乎不用改。

设计上这就是“假 API”——它不发任何网络请求，全部落到本机 core：
对话走 core.engine，语音走 core.asr/tts，数据走 core.db，配置走 core.settings。
"""
from __future__ import annotations

import threading
import urllib.parse
from typing import Any, Optional

import version
from api import ApiError

from core import regions
from core.asr import ASRError, Recognizer, wav_duration
from core.db import Store
from core.engine import Engine, EngineError
from core.settings import Settings
from core.tts import Speaker, TTSError


class LocalApi:
    """替代 ApiClient 的本地实现。"""

    base = "local"
    token = "local"

    def __init__(self, settings: Optional[Settings] = None, store: Optional[Store] = None):
        self.settings = settings or Settings()
        self._store = store
        self._engine: Optional[Engine] = None
        self._recognizer: Optional[Recognizer] = None
        self._speaker: Optional[Speaker] = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # 基础设施
    # ------------------------------------------------------------------
    @property
    def store(self) -> Store:
        if self._store is None:
            with self._lock:
                if self._store is None:
                    self._store = Store()
        return self._store

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            with self._lock:
                if self._engine is None:
                    self._engine = Engine(self.settings, self.store)
        return self._engine

    @property
    def recognizer(self) -> Recognizer:
        if self._recognizer is None:
            self._recognizer = Recognizer(
                model_size=str(self.settings.get("asr_model")),
                language=str(self.settings.get("asr_language")),
                device=str(self.settings.get("asr_device")),
            )
        return self._recognizer

    @property
    def speaker(self) -> Speaker:
        if self._speaker is None:
            self._speaker = Speaker(
                engine=str(self.settings.get("tts_engine")),
                voice=str(self.settings.get("tts_voice")),
            )
        return self._speaker

    def apply_settings(self) -> None:
        """设置页保存后调用：模型地址/语音引擎换了要重建实例。"""
        with self._lock:
            self._engine = None
            self._recognizer = None
            self._speaker = None

    # ------------------------------------------------------------------
    # 账号（单机版没有账号体系，保留接口只为兼容界面）
    # ------------------------------------------------------------------
    def login(self, username: str = "本机用户", password: str = "") -> dict:
        return {"access_token": "local", "refresh_token": "local",
                "username": username or "本机用户", "expires_in": 0}

    def register(self, username: str = "", password: str = "", confirm: str = "",
                 phone: str = "") -> dict:
        return self.login(username or "本机用户")

    def sms_send(self, phone: str) -> dict:
        raise ApiError("单机版没有短信登录，直接用本机即可")

    def sms_login(self, phone: str, code: str) -> dict:
        raise ApiError("单机版没有短信登录，直接用本机即可")

    def refresh(self) -> bool:
        return True

    def logout(self) -> None:
        return None

    def change_password(self, old: str, new: str, confirm: str) -> dict:
        raise ApiError("单机版没有账号密码，无需修改")

    def profile(self, timeout: float = 15.0) -> dict:
        s = self.settings
        return {
            "username": "本机用户",
            "nickname": s.get("nickname", ""),
            "city": s.get("city", ""),
            "province": s.get("province", ""),
            "district": s.get("district", ""),
            "city_code": s.get("city_code", ""),
            "common_places": [],
            "language": "zh-CN",
            "voice": s.get("tts_voice"),
            "wake_word": s.get("wake_word"),
            "hotkey": s.get("hotkey"),
            "dnd_start": "",
            "dnd_end": "",
            "child_mode": False,
            "voiceprints": [],
        }

    def update_profile(self, **fields: Any) -> dict:
        mapping = {"city": "city", "province": "province", "district": "district",
                   "city_code": "city_code", "nickname": "nickname",
                   "wake_word": "wake_word", "hotkey": "hotkey"}
        for source, target in mapping.items():
            if source in fields and fields[source] is not None:
                self.settings.set(target, fields[source], save=False)
        self.settings.save()
        return self.profile()

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    def health(self) -> dict:
        return {"status": "ok", "version": version.APP_VERSION, "mode": "local"}

    def capabilities(self) -> dict:
        s = self.settings
        return {
            "tts": self.speaker.available,
            "asr": self.recognizer.available,
            "llm_model": s.get("llm_model"),
            "llm_base": s.get("llm_base"),
            "devices": False,
            "scenes": False,
            "multi_user": False,
            "local": True,
        }

    def stats(self) -> dict:
        return self.store.stats()

    # ------------------------------------------------------------------
    # 语音
    # ------------------------------------------------------------------
    def recognize(self, wav_bytes: bytes, filename: str = "audio.wav") -> dict:
        if not self.recognizer.available:
            raise ApiError("未安装本地语音识别（faster-whisper），可在设置里切到仅文字模式")
        try:
            text = self.recognizer.transcribe(wav_bytes)
        except ASRError as exc:
            raise ApiError(str(exc)) from exc
        return {"text": text, "engine": self.recognizer.label,
                "duration": round(wav_duration(wav_bytes), 2)}

    def wake_check(self, word: str, wav_bytes: bytes) -> dict:
        """本地唤醒：识别出来的人声里是否包含唤醒词，纯本地、不上传。"""
        text = self.recognize(wav_bytes).get("text", "")
        compact = (text or "").replace(" ", "")
        matched = bool(compact) and (word or "").replace(" ", "") in compact
        command = ""
        if matched:
            command = compact.split((word or "").replace(" ", ""), 1)[-1].lstrip("，,。 ")
        return {"matched": matched, "text": text, "command": command}

    def download(self, path: str, timeout: float = 30) -> bytes:
        if path.startswith("local-tts://"):
            text = urllib.parse.unquote(path[len("local-tts://"):])
            try:
                data, _mime = self.speaker.synthesize(text)
            except TTSError as exc:
                raise ApiError(str(exc)) from exc
            return data
        raise ApiError(f"单机版没有这个资源：{path}", 404)

    # ------------------------------------------------------------------
    # 本地“接口”：只服务少数几处按旧路径调用的界面代码
    # ------------------------------------------------------------------
    def get(self, path: str, params: Optional[dict] = None, timeout: float = 15.0) -> Any:
        params = params or {}
        if path == "/api/v1/regions":
            return {"provinces": regions.provinces()}
        if path == "/api/v1/regions/search":
            return {"items": regions.search(str(params.get("q", "")),
                                            int(params.get("limit", 30)))}
        if path == "/api/v1/voice/stream":
            text = str(params.get("text", ""))[:400]
            return {"segments": [{"url": "local-tts://" + urllib.parse.quote(text)}]}
        raise ApiError(f"单机版没有接口 {path}", 404)

    # ------------------------------------------------------------------
    # 问答
    # ------------------------------------------------------------------
    def ask(self, text: str, conversation_id: str = "", history: Optional[list] = None,
            speaker: str = "", timeout: float = 40) -> dict:
        try:
            return self.engine.ask(text, conversation_id=conversation_id,
                                   history=history or [], speaker=speaker)
        except EngineError as exc:
            message = exc.message if not exc.hint else f"{exc.message}（{exc.hint}）"
            raise ApiError(message) from exc

    def feedback(self, log_id: str, helpful: bool) -> dict:
        return {"ok": True, "log_id": log_id, "helpful": bool(helpful)}

    # ------------------------------------------------------------------
    # 设备与场景：单机版明确不支持
    # ------------------------------------------------------------------
    def devices(self) -> list:
        return []

    def device_status(self, device_id: str) -> dict:
        raise ApiError("单机版不提供设备状态", 404)

    def control(self, device_id: str, action: str, value: Any = None) -> dict:
        raise ApiError("单机版不提供设备控制", 404)

    def report(self, device_id: str, action: str, status: str = "success",
               detail: str = "", value: Any = None) -> dict:
        raise ApiError("单机版不提供设备控制", 404)

    def device_qr(self) -> dict:
        raise ApiError("单机版不需要设备授权", 404)

    def device_auth(self, code: str) -> dict:
        raise ApiError("单机版不需要设备授权", 404)

    def scenes(self) -> list:
        return []

    def create_scene(self, name: str, actions: list) -> dict:
        raise ApiError("单机版不提供场景联动", 404)

    def delete_scene(self, scene_id: str) -> dict:
        raise ApiError("单机版不提供场景联动", 404)

    def run_scene(self, scene_id: str) -> dict:
        raise ApiError("单机版不提供场景联动", 404)

    # ------------------------------------------------------------------
    # 提醒与备忘
    # ------------------------------------------------------------------
    def reminders(self) -> list:
        return self.store.list_reminders()

    def create_reminder(self, text: str, due_at: str = "", kind: str = "reminder") -> dict:
        return self.store.add_reminder(text, due_at, kind)

    def delete_reminder(self, reminder_id: str) -> dict:
        return {"ok": self.store.delete_reminder(reminder_id)}

    def due_reminders(self) -> list:
        return self.store.due_reminders()

    def snooze(self, reminder_id: str, minutes: int = 5) -> dict:
        return self.store.snooze(reminder_id, minutes)

    def memos(self, done: bool = False) -> list:
        return self.store.list_memos(done=done)

    def create_memo(self, content: str) -> dict:
        return self.store.add_memo(content)

    def finish_memo(self, memo_id: str, content: str) -> dict:
        return {"ok": self.store.finish_memo(memo_id, content)}

    def delete_memo(self, memo_id: str) -> dict:
        return {"ok": self.store.delete_memo(memo_id)}

    # ------------------------------------------------------------------
    # 媒体（音量等由客户端本地模块处理，这里只报成功）
    # ------------------------------------------------------------------
    def media_state(self) -> dict:
        return {"volume": int(self.settings.get("volume", 70)), "playing": False}

    def media_command(self, action: str, value: Any = None, track: str = "") -> dict:
        return {"ok": True, "action": action, "value": value}

    # ------------------------------------------------------------------
    # 自定义技能与历史
    # ------------------------------------------------------------------
    def skills(self) -> list:
        return [{**row, "enabled": bool(row["enabled"])} for row in self.store.list_skills()]

    def create_skill(self, question: str, answer: str, enabled: bool = True) -> dict:
        return self.store.add_skill(question, answer, enabled)

    def update_skill(self, skill_id: str, question: str, answer: str, enabled: bool) -> dict:
        return {"ok": self.store.update_skill(skill_id, question, answer, enabled)}

    def delete_skill(self, skill_id: str) -> dict:
        return {"ok": self.store.delete_skill(skill_id)}

    def history(self, limit: int = 50, keyword: str = "") -> list:
        return self.store.history(limit=limit, keyword=keyword)

    def clear_history(self) -> dict:
        return {"ok": True, "removed": self.store.clear_history()}

    def export_history(self) -> bytes:
        return self.store.export_history()
