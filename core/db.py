"""单机版本地数据库：SQLite 单文件，单用户，没有权限表、没有设备表。

原来服务端那套 users / user_device_acl / sessions 全部不需要了——本机只有一个使用者，
“我是谁”由 Windows 账户决定。这里只保留真正有长期价值的数据：对话记录、提醒、备忘、
自定义技能。
"""
from __future__ import annotations

import csv
import io
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from .settings import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    intent TEXT NOT NULL DEFAULT 'qa',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'success',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at DESC);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'reminder',
    due_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memos (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    done_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


class Store:
    """所有写操作走同一个连接 + 锁，读也复用，避免 Windows 上并发写锁死。"""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "dxa.db"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # 对话
    # ------------------------------------------------------------------
    def record(self, conversation_id: str, question: str, answer: str, intent: str = "qa",
               latency_ms: int = 0, status: str = "success") -> tuple[str, str]:
        """写入一轮问答，返回 (conversation_id, log_id)。"""
        conv = conversation_id or uuid.uuid4().hex[:16]
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO messages (conversation_id, role, content, intent, latency_ms, status, created_at)"
                " VALUES (?, 'user', ?, ?, ?, ?, ?)",
                (conv, question, intent, latency_ms, status, now))
            cursor = self._conn.execute(
                "INSERT INTO messages (conversation_id, role, content, intent, latency_ms, status, created_at)"
                " VALUES (?, 'assistant', ?, ?, ?, ?, ?)",
                (conv, answer, intent, latency_ms, status, now))
            self._conn.commit()
            return conv, str(cursor.lastrowid)

    def history(self, limit: int = 50, keyword: str = "") -> list[dict]:
        """按“一问一答”成对返回，字段名沿用旧客户端的历史表格。"""
        query = ("SELECT question, answer, intent, latency_ms, status, created_at FROM ("
                 "SELECT u.id AS qid, u.content AS question, a.content AS answer, u.intent AS intent,"
                 " u.latency_ms AS latency_ms, u.status AS status, u.created_at AS created_at "
                 "FROM messages u LEFT JOIN messages a ON a.id = u.id + 1 AND a.role = 'assistant' "
                 "WHERE u.role = 'user') ")
        params: list[Any] = []
        if keyword:
            query += "WHERE question LIKE ? OR answer LIKE ? "
            like = f"%{keyword}%"
            params.extend([like, like])
        query += "ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [{
            "id": f"{row['created_at']}-{index}",
            "created_at": row["created_at"],
            "intent": row["intent"] or "qa",
            "recognized_text": row["question"] or "",
            "answer": row["answer"] or "",
            "status": row["status"] or "success",
            "latency_ms": row["latency_ms"] or 0,
        } for index, row in enumerate(rows)]

    def recent_pairs(self, limit: int = 6) -> list[dict]:
        """给大模型做上下文用的最近几轮。"""
        rows = self.history(limit=limit)
        messages: list[dict] = []
        for row in reversed(rows):
            messages.append({"role": "user", "content": row["recognized_text"]})
            if row["answer"]:
                messages.append({"role": "assistant", "content": row["answer"]})
        return messages

    def clear_history(self) -> int:
        with self._lock:
            count = self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            self._conn.execute("DELETE FROM messages")
            self._conn.commit()
            return int(count)

    def export_history(self) -> bytes:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["时间", "意图", "指令", "回答", "状态", "耗时(ms)"])
        for row in reversed(self.history(limit=100000)):
            writer.writerow([row["created_at"], row["intent"], row["recognized_text"],
                             row["answer"], row["status"], row["latency_ms"]])
        return ("\ufeff" + buffer.getvalue()).encode("utf-8")

    def stats(self) -> dict:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM messages WHERE role='user'").fetchone()[0]
            today_count = self._conn.execute(
                "SELECT COUNT(*) FROM messages WHERE role='user' AND created_at LIKE ?",
                (f"{today}%",)).fetchone()[0]
            reminders = self._conn.execute(
                "SELECT COUNT(*) FROM reminders WHERE status='pending'").fetchone()[0]
            memos = self._conn.execute("SELECT COUNT(*) FROM memos WHERE done=0").fetchone()[0]
        return {"total": total, "today": today_count, "reminders": reminders, "memos": memos}

    # ------------------------------------------------------------------
    # 提醒
    # ------------------------------------------------------------------
    def list_reminders(self, status: Optional[str] = None) -> list[dict]:
        query = "SELECT * FROM reminders"
        params: list[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY (due_at = '') ASC, due_at ASC, created_at DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def add_reminder(self, text: str, due_at: str = "", kind: str = "reminder") -> dict:
        item = {"id": uuid.uuid4().hex[:12], "text": text.strip(), "kind": kind,
                "due_at": due_at or "", "status": "pending", "created_at": _now()}
        with self._lock:
            self._conn.execute(
                "INSERT INTO reminders (id, text, kind, due_at, status, created_at)"
                " VALUES (:id, :text, :kind, :due_at, :status, :created_at)", item)
            self._conn.commit()
        return item

    def delete_reminder(self, reminder_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def due_reminders(self) -> list[dict]:
        now = _now()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE status='pending' AND due_at != '' AND due_at <= ?"
                " ORDER BY due_at ASC", (now,)).fetchall()
        return [dict(row) for row in rows]

    def snooze(self, reminder_id: str, minutes: int = 5) -> dict:
        due = (datetime.now() + timedelta(minutes=max(1, minutes))).replace(microsecond=0).isoformat()
        with self._lock:
            self._conn.execute("UPDATE reminders SET due_at=?, status='pending' WHERE id=?",
                               (due, reminder_id))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,)).fetchone()
        return dict(row) if row else {}

    def finish_reminder(self, reminder_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE reminders SET status='done' WHERE id=?", (reminder_id,))
            self._conn.commit()

    # ------------------------------------------------------------------
    # 备忘
    # ------------------------------------------------------------------
    def list_memos(self, done: bool = False) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memos WHERE done = ? ORDER BY created_at DESC",
                (1 if done else 0,)).fetchall()
        return [dict(row) for row in rows]

    def add_memo(self, content: str) -> dict:
        item = {"id": uuid.uuid4().hex[:12], "content": content.strip(), "done": 0,
                "created_at": _now(), "done_at": ""}
        with self._lock:
            self._conn.execute(
                "INSERT INTO memos (id, content, done, created_at, done_at)"
                " VALUES (:id, :content, :done, :created_at, :done_at)", item)
            self._conn.commit()
        return item

    def finish_memo(self, memo_id: str, content: str = "") -> bool:
        with self._lock:
            if content:
                self._conn.execute("UPDATE memos SET content=?, done=1, done_at=? WHERE id=?",
                                   (content, _now(), memo_id))
            else:
                self._conn.execute("UPDATE memos SET done=1, done_at=? WHERE id=?",
                                   (_now(), memo_id))
            self._conn.commit()
        return True

    def delete_memo(self, memo_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM memos WHERE id=?", (memo_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # 自定义技能
    # ------------------------------------------------------------------
    def list_skills(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM skills ORDER BY created_at DESC").fetchall()
        return [dict(row) for row in rows]

    def add_skill(self, question: str, answer: str, enabled: bool = True) -> dict:
        item = {"id": uuid.uuid4().hex[:12], "question": question.strip(),
                "answer": answer.strip(), "enabled": 1 if enabled else 0, "created_at": _now()}
        with self._lock:
            self._conn.execute(
                "INSERT INTO skills (id, question, answer, enabled, created_at)"
                " VALUES (:id, :question, :answer, :enabled, :created_at)", item)
            self._conn.commit()
        return item

    def update_skill(self, skill_id: str, question: str, answer: str, enabled: bool) -> bool:
        with self._lock:
            self._conn.execute(
                "UPDATE skills SET question=?, answer=?, enabled=? WHERE id=?",
                (question.strip(), answer.strip(), 1 if enabled else 0, skill_id))
            self._conn.commit()
        return True

    def delete_skill(self, skill_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM skills WHERE id=?", (skill_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def match_skill(self, question: str) -> Optional[str]:
        """命中规则：完全相同 > 问题出现在用户话里 > 用户话出现在问题里。"""
        text = (question or "").strip()
        if not text:
            return None
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM skills WHERE enabled=1").fetchall()
        best: tuple[int, str] = (0, "")
        for row in rows:
            key = (row["question"] or "").strip()
            if not key:
                continue
            if key == text:
                return row["answer"]
            if key in text:
                score = len(key)
            elif len(text) >= 2 and text in key:
                score = len(text) - 1
            else:
                continue
            if score > best[0]:
                best = (score, row["answer"])
        return best[1] or None
