"""本地技能路由：先从一句话里认出“不需要大模型就能办”的事。

原则是能确定性回答的不要交给模型——问时间、设提醒、记备忘这类操作，模型既慢又可能编。
认不出来才回退给大模型。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


@dataclass
class SkillResult:
    text: str
    intent: str
    reminder: bool = False
    memo: bool = False
    suggestions: list[str] = field(default_factory=list)


def _period_hour(text: str, hour: int) -> int:
    if any(word in text for word in ("下午", "晚上", "傍晚")) and hour < 12:
        return hour + 12
    if "中午" in text and hour < 11:
        return hour + 12
    return hour


def _parse_due(text: str, now: datetime) -> tuple[Optional[datetime], str]:
    """从“3分钟后 / 明天8点 / 今晚9点半”里取出时间点，返回 (时间, 去掉时间描述后的正文)。"""
    relative = re.search(r"(\d+)\s*(秒钟|秒|分钟|分|小时|钟头|天)\s*(?:之后|以后|后)", text)
    if relative:
        amount = int(relative.group(1))
        unit = relative.group(2)
        if unit in ("秒钟", "秒"):
            due = now + timedelta(seconds=amount)
        elif unit in ("分钟", "分"):
            due = now + timedelta(minutes=amount)
        elif unit in ("小时", "钟头"):
            due = now + timedelta(hours=amount)
        else:
            due = now + timedelta(days=amount)
        return due, (text[:relative.start()] + text[relative.end():])

    clock = re.search(r"(今天|明天|后天|今晚|明晚)?\s*(早上|上午|中午|下午|傍晚|晚上)?\s*"
                      r"(\d{1,2})\s*(?:点|时|:|：)\s*(\d{1,2})?\s*分?", text)
    if clock:
        day_word, period, hour_text, minute_text = clock.groups()
        hour = _period_hour(period or day_word or "", int(hour_text))
        minute = int(minute_text) if minute_text else 0
        if hour > 23 or minute > 59:
            return None, text
        day_offset = {"明天": 1, "明晚": 1, "后天": 2}.get(day_word or "", 0)
        due = (now + timedelta(days=day_offset)).replace(hour=hour, minute=minute,
                                                         second=0, microsecond=0)
        if due <= now and day_offset == 0:
            due += timedelta(days=1)
        return due, (text[:clock.start()] + text[clock.end():])
    return None, text


def _clean(text: str) -> str:
    """把“提醒我”“记一下”这类口头语与标点洗掉。"""
    text = re.sub(r"^(请你|帮我|给我|麻烦)\s*", "", text.strip())
    text = re.sub(r"(提醒我|提醒一下|记得提醒我|叫我|通知我)", "", text)
    text = re.sub(r"(记一下|记一笔|记录一下|帮我记住|记住|备忘)", "", text)
    text = text.lstrip(" ：:，,。、")
    return text.strip(" ：:。，,、！!？?")


def route(text: str, store, now: Optional[datetime] = None) -> Optional[SkillResult]:
    question = (text or "").strip()
    if not question:
        return None
    now = now or datetime.now()
    compact = question.replace(" ", "")

    # ---------- 时间与日期 ----------
    if re.search(r"(几点|什么时间|现在时间|多少点)", compact):
        return SkillResult(f"现在是 {now.strftime('%H:%M')}。", "time",
                           suggestions=["今天几号", "提醒我 10 分钟后喝水"])
    if re.search(r"(几号|什么日期|今天星期|今天礼拜|星期几)", compact):
        return SkillResult(f"今天是 {now.strftime('%Y 年 %m 月 %d 日')}，{WEEKDAYS[now.weekday()]}。",
                           "time")

    # ---------- 提醒：先判断“查看”，否则“我的提醒”会被当成新建 ----------
    if re.search(r"(我的|查看|看看|有什么|有哪些|列一下).{0,4}(提醒|待办)", compact):
        pending = store.list_reminders(status="pending")
        if not pending:
            return SkillResult("现在没有待触发的提醒。", "reminder_list")
        lines = []
        for item in pending[:3]:
            when = item["due_at"][5:16].replace("T", " ") if item["due_at"] else "未设时间"
            lines.append(f"{when} {item['text']}")
        more = f"，另外还有 {len(pending) - 3} 条" if len(pending) > 3 else ""
        return SkillResult("共有 %d 条提醒：%s%s。" % (len(pending), "；".join(lines), more),
                           "reminder_list")

    if "提醒" in compact or "叫我" in compact:
        due, rest = _parse_due(compact, now)
        body = _clean(rest) or _clean(compact)
        if not body:
            return SkillResult("要提醒你什么？可以说“10 分钟后提醒我喝水”。", "reminder_help")
        item = store.add_reminder(body, due.strftime("%Y-%m-%dT%H:%M:%S") if due else "")
        when = f"{due.strftime('%H:%M')}" if due else "你下次打开时"
        if due and due.date() != now.date():
            when = f"{due.strftime('%m 月 %d 日 %H:%M')}"
        return SkillResult(f"好，{when} 提醒你{body}。", "reminder", reminder=True,
                           suggestions=["看看我的提醒"])

    # ---------- 备忘：同样先“查看”后“新建” ----------
    if re.search(r"(我的|查看|看看|有什么|有哪些|列一下).{0,4}备忘", compact):
        memos = store.list_memos(done=False)
        if not memos:
            return SkillResult("备忘是空的。", "memo_list")
        lines = [item["content"] for item in memos[:3]]
        more = f"，还有 {len(memos) - 3} 条" if len(memos) > 3 else ""
        return SkillResult("有 %d 条备忘：%s%s。" % (len(memos), "；".join(lines), more),
                           "memo_list")

    if "完成备忘" in compact:
        memos = store.list_memos(done=False)
        if not memos:
            return SkillResult("没有需要完成的备忘。", "memo_done")
        store.finish_memo(memos[0]["id"])
        return SkillResult(f"已把「{memos[0]['content']}」标为完成。", "memo_done", memo=True)

    if re.search(r"(记一下|记一笔|记录一下|备忘|记住)", compact):
        body = _clean(compact)
        if not body:
            return SkillResult("要记什么？可以说“记一下：明天买牛奶”。", "memo_help")
        store.add_memo(body)
        return SkillResult(f"记下了：{body}。", "memo", memo=True,
                           suggestions=["我的备忘"])

    # ---------- 自我介绍 ----------
    if re.search(r"(你是谁|你叫什么|你能做什么|会什么)", compact):
        return SkillResult("我是 DXA 单机版，跑在你这台电脑上的语音助手：可以聊天、回答、"
                           "设提醒、记备忘，模型和语音都在本机，不经过任何服务器。", "about",
                           suggestions=["现在几点", "10 分钟后提醒我休息"])

    # ---------- 天气：单机版未内置气象数据源 ----------
    if "天气" in compact:
        return SkillResult("单机版还没有接入天气数据源，这一项留到下一版；"
                           "现在问我时间、提醒和备忘都可以。", "weather_missing")

    return None
