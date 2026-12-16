"""问答编排：本地技能优先，其次自定义技能，最后才交给大模型。

顺序是刻意的——能确定性回答的直接回，避免“现在几点”这种问题还要等模型加载几秒。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Optional

from . import skills
from .db import Store
from .llm import LLMClient, LLMError
from .settings import Settings


class EngineError(RuntimeError):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint


class Engine:
    def __init__(self, settings: Settings, store: Store):
        self.settings = settings
        self.store = store

    # ------------------------------------------------------------------
    def llm(self) -> LLMClient:
        s = self.settings
        return LLMClient(
            base=str(s.get("llm_base")),
            model=str(s.get("llm_model")),
            api_key=s.llm_key,
            timeout=float(s.get("llm_timeout", 90)),
            temperature=float(s.get("llm_temperature", 0.6)),
            max_tokens=int(s.get("llm_max_tokens", 800)),
        )

    def _system_prompt(self) -> str:
        now = datetime.now()
        parts = [str(self.settings.get("llm_system") or "")]
        parts.append(f"现在是 {now.strftime('%Y-%m-%d %H:%M')}，星期{WEEKDAYS_CN[now.weekday()]}。")
        city = str(self.settings.get("city") or "")
        if city:
            parts.append(f"用户所在城市：{city}。")
        nickname = str(self.settings.get("nickname") or "")
        if nickname:
            parts.append(f"称呼用户为“{nickname}”。")
        pending = self.store.list_reminders(status="pending")
        memos = self.store.list_memos(done=False)
        if pending:
            names = "、".join(item["text"] for item in pending[:3])
            parts.append(f"用户当前有 {len(pending)} 条待触发提醒（{names}），被问到可以提一句。")
        if memos:
            parts.append(f"用户有 {len(memos)} 条未完成备忘。")
        parts.append("不要输出 Markdown 标记，不要用列表符号，像说话一样回答。")
        return "\n".join(part for part in parts if part)

    # ------------------------------------------------------------------
    def ask(self, text: str, conversation_id: str = "", history: Optional[list] = None,
            speaker: str = "") -> dict:
        question = (text or "").strip()
        if not question:
            raise EngineError("没有输入内容")
        started = time.perf_counter()

        # 1) 自定义技能（用户自己配的固定问答）
        answer = self.store.match_skill(question)
        if answer:
            return self._finish(question, answer, "skill", conversation_id, speaker, started)

        # 2) 内置技能
        result = skills.route(question, self.store, settings=self.settings)
        if result:
            payload = self._finish(question, result.text, result.intent, conversation_id,
                                   speaker, started)
            payload["reminder"] = result.reminder
            payload["memo"] = result.memo
            payload["suggestions"] = result.suggestions
            return payload

        # 3) 大模型
        client = self.llm()
        messages = [{"role": "system", "content": self._system_prompt()}]
        for item in (history or [])[-8:]:
            role = item.get("role")
            content = (item.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content[:2000]})
        if not any(item.get("role") == "user" and item.get("content", "").strip() == question
                   for item in (history or [])):
            messages.append({"role": "user", "content": question})
        try:
            answer = client.chat(messages)
        except LLMError as exc:
            raise EngineError(exc.message, exc.hint) from exc
        return self._finish(question, answer, "qa", conversation_id, speaker, started)

    # ------------------------------------------------------------------
    def _finish(self, question: str, answer: str, intent: str, conversation_id: str,
                speaker: str, started: float) -> dict:
        latency = int((time.perf_counter() - started) * 1000)
        conv, log_id = self.store.record(conversation_id, question, answer, intent, latency)
        return {
            "text": answer,
            "intent": intent,
            "log_id": log_id,
            "conversation_id": conv,
            "latency_ms": latency,
            "speaker": speaker,
            "suggestions": [],
            "actions": [],
            "reminder": False,
            "memo": False,
        }


WEEKDAYS_CN = ["一", "二", "三", "四", "五", "六", "日"]
