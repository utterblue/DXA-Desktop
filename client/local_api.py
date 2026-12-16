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

from core import regions, weather
from core.asr import ASRError, OnlineRecognizer, Recognizer, SpeechRecognizer, wav_duration
from core.db import Store
from core.engine import Engine, EngineError
from core.settings import Settings, models_dir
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
    def recognizer(self) -> SpeechRecognizer:
        if self._recognizer is None:
            s = self.settings
            language = str(s.get("asr_language"))
            local = Recognizer(
                model_size=str(s.get("asr_model_size") or "base"),
                language=language,
                device=str(s.get("asr_device")),
                # 模型缓存在数据目录下，卸载时删掉 .dxa-desktop 即可清干净
                models_dir=models_dir(),
            )
            base = str(s.get("asr_base") or "").strip() or str(s.get("llm_base") or "")
            online = OnlineRecognizer(
                base=base,
                model=str(s.get("asr_model") or "whisper-1"),
                api_key=s.llm_key,
                language=language,
                timeout=min(float(s.get("llm_timeout", 90)), 60),
            )
            self._recognizer = SpeechRecognizer(local, online, str(s.get("asr_engine") or "auto"))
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
        weather.clear_cache()  # 城市/数据源/Key 可能变了，旧缓存不再可信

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
            "local": True,
        }

    def stats(self) -> dict:
        return self.store.stats()

    # ------------------------------------------------------------------
    # 语音
    # ------------------------------------------------------------------
    def recognize(self, wav_bytes: bytes, filename: str = "audio.wav") -> dict:
        if not self.recognizer.available:
            raise ApiError(
                "没有可用的语音识别：轻量版没内置本地识别，请在「设置 → 语音」里"
                "检查识别方式与在线识别地址，或直接输入文字")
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

    def finish_reminder(self, reminder_id: str) -> dict:
        """到点提醒完成后置 done：以前 DB 里有这个方法但全项目没人调用，状态永远 pending。"""
        self.store.finish_reminder(reminder_id)
        return {"ok": True}

    def memos(self, done: bool = False) -> list:
        return self.store.list_memos(done=done)

    def create_memo(self, content: str) -> dict:
        return self.store.add_memo(content)

    def finish_memo(self, memo_id: str, content: str) -> dict:
        return {"ok": self.store.finish_memo(memo_id, content)}

    def delete_memo(self, memo_id: str) -> dict:
        return {"ok": self.store.delete_memo(memo_id)}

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
