"""本地技能路由：先从一句话里认出“不需要大模型就能办”的事。

原则是能确定性回答的不要交给模型——问时间、设提醒、记备忘这类操作，模型既慢又可能编。
认不出来才回退给大模型。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from . import weather

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


@dataclass
class SkillResult:
    text: str
    intent: str
    reminder: bool = False
    memo: bool = False
    suggestions: list[str] = field(default_factory=list)
    kind: str = "reminder"  # reminder / alarm / countdown


def _period_hour(text: str, hour: int) -> int:
    if any(word in text for word in ("下午", "晚上", "傍晚")) and hour < 12:
        return hour + 12
    if "中午" in text and hour < 11:
        return hour + 12
    return hour


_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_to_int(text: str) -> Optional[int]:
    """把「七」「十二」「二十三」这种口语数字转成 int，转不了返回 None。

    语音识别出来的时间几乎都是中文数字（“明早七点”），只认阿拉伯数字会漏掉一大半，
    用户会看到“要定几点的闹钟”这种莫名其妙的追问。
    """
    text = (text or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = _CN_DIGIT.get(head, 1) if head else 1
        ones = _CN_DIGIT.get(tail, 0) if tail else 0
        if head and head not in _CN_DIGIT:
            return None
        if tail and tail not in _CN_DIGIT:
            return None
        return tens * 10 + ones
    if len(text) == 1 and text in _CN_DIGIT:
        return _CN_DIGIT[text]
    return None


_NUM = r"(\d{1,2}|[零一二两三四五六七八九十]{1,3})"


def _parse_due(text: str, now: datetime) -> tuple[Optional[datetime], str]:
    """从“3分钟后 / 明天8点 / 今晚9点半 / 明早七点”里取出时间点，
    返回 (时间, 去掉时间描述后的正文)。"""
    relative = re.search(_NUM + r"\s*(秒钟|秒|分钟|分|小时|钟头|天)\s*(?:之后|以后|后)", text)
    if relative:
        amount = _cn_to_int(relative.group(1))
        unit = relative.group(2)
        if amount is None:
            return None, text
        if unit in ("秒钟", "秒"):
            due = now + timedelta(seconds=amount)
        elif unit in ("分钟", "分"):
            due = now + timedelta(minutes=amount)
        elif unit in ("小时", "钟头"):
            due = now + timedelta(hours=amount)
        else:
            due = now + timedelta(days=amount)
        return due, (text[:relative.start()] + text[relative.end():])

    clock = re.search(r"(今天|明天|后天|今晚|明晚|明早|今早|明晨)?\s*"
                      r"(早上|上午|中午|下午|傍晚|晚上)?\s*"
                      + _NUM + r"\s*(?:点|时|:|：)\s*" + _NUM + r"?\s*分?", text)
    if clock:
        day_word, period, hour_text, minute_text = clock.groups()
        hour = _cn_to_int(hour_text)
        if hour is None:
            return None, text
        hour = _period_hour(period or day_word or "", hour)
        minute = _cn_to_int(minute_text) if minute_text else 0
        if minute is None:
            minute = 0
        if hour > 23 or minute > 59:
            return None, text
        day_offset = {"明天": 1, "明晚": 1, "明早": 1, "明晨": 1, "后天": 2}.get(day_word or "", 0)
        due = (now + timedelta(days=day_offset)).replace(hour=hour, minute=minute,
                                                         second=0, microsecond=0)
        if due <= now and day_offset == 0:
            due += timedelta(days=1)
        return due, (text[:clock.start()] + text[clock.end():])

    # 只有时长、没有“后”的说法（“倒计时5分钟”“定时半小时”）
    duration = re.search(_NUM + r"\s*(秒钟|秒|分钟|分|小时|钟头)", text)
    if duration:
        amount = _cn_to_int(duration.group(1))
        if amount is not None:
            unit = duration.group(2)
            delta = (timedelta(seconds=amount) if unit in ("秒钟", "秒") else
                     timedelta(minutes=amount) if unit in ("分钟", "分") else
                     timedelta(hours=amount))
            return now + delta, (text[:duration.start()] + text[duration.end():])
    return None, text


def _clean(text: str) -> str:
    """把“提醒我”“记一下”这类口头语与标点洗掉。"""
    text = re.sub(r"^(请你|帮我|给我|麻烦)\s*", "", text.strip())
    text = re.sub(r"(提醒我|提醒一下|记得提醒我|叫我|通知我)", "", text)
    text = re.sub(r"(记一下|记一笔|记录一下|帮我记住|记住|备忘)", "", text)
    # 闹钟类说法：把“定个…的闹钟”“设个倒计时”里的动作词与名词都剥掉，只留正文
    text = re.sub(r"(定个|设个|加个|建个|来个|定|设|加|建)\s*(一个|个)?\s*(的)?\s*"
                  r"(闹钟|定时|倒计时|计时器)", "", text)
    text = re.sub(r"(闹钟|定时|倒计时|计时器)", "", text)
    text = re.sub(r"^(定|设|加|建|来|要)\s*", "", text)
    text = text.lstrip(" ：:，,。、")
    body = text.strip(" ：:。，,、！!？?").strip("个的 ")
    return body


# ---------- 天气播报文案：数字、口语化，不交给大模型编 ----------

def _deg(value: Optional[float]) -> str:
    n = int(round(float(value)))
    return f"零下 {abs(n)}" if n < 0 else str(n)


def _is_rainy(day: Optional[weather.Daily], report: weather.Weather) -> bool:
    if day is not None:
        if any(word in (day.text or "") for word in ("雨", "雪", "雷", "阵雨", "冰雹")):
            return True
        if day.precip_prob is not None and day.precip_prob >= 50:
            return True
        if day.precip is not None and day.precip > 0:
            return True
    return any(word in (report.text or "") for word in ("雨", "雪", "雷"))


def _comfort_tip(low: Optional[float], high: Optional[float]) -> str:
    if low is None or high is None:
        return ""
    if low <= 0:
        return "很冷，注意保暖"
    if low <= 10:
        return "早晚偏凉，注意添衣"
    if high >= 32:
        return "天气炎热，注意防暑"
    return ""


def _weather_reply(compact: str, settings, now: datetime) -> SkillResult:
    day_index = 2 if "后天" in compact else 1 if "明天" in compact else 0
    whole_range = bool(re.search(r"(未来|这几天|三天|几天|接下来)", compact))
    asks_rain = bool(re.search(r"(下雨|下雪|带伞|雨伞|雨具)", compact))
    days = 3 if whole_range else max(1, day_index + 1)
    try:
        report = weather.get_weather(settings, days=days)
    except weather.WeatherError as exc:
        return SkillResult(f"{exc}", "weather_error",
                           suggestions=["打开设置"])

    city = report.city or "你那儿"
    day = report.daily[day_index] if day_index < len(report.daily) else (
        report.daily[0] if report.daily else None)

    if whole_range and report.daily:
        parts = []
        for i, item in enumerate(report.daily[:3]):
            name = ("今天", "明天", "后天")[i]
            span = ""
            if item.temp_min is not None and item.temp_max is not None:
                span = f" {_deg(item.temp_min)} 到 {_deg(item.temp_max)} 度"
            parts.append(f"{name}{item.text}{span}")
        text = f"{city}未来三天：" + "；".join(parts) + "。"
    else:
        day_name = ("今天", "明天", "后天")[day_index] if day_index < 3 else "今天"
        head = f"{city}{day_name}{day.text if day else report.text}"
        bits: list[str] = []
        if day_index == 0:
            if report.temp is not None:
                bits.append(f"现在 {_deg(report.temp)} 度")
            if (report.feels_like is not None and report.temp is not None
                    and abs(report.feels_like - report.temp) >= 2):
                bits.append(f"体感 {_deg(report.feels_like)} 度")
        if day is not None and day.temp_min is not None and day.temp_max is not None:
            bits.append(f"气温 {_deg(day.temp_min)} 到 {_deg(day.temp_max)} 度")
        prob = day.precip_prob if day is not None else report.precip_prob
        if prob is not None and prob >= 10:
            bits.append(f"降水概率 {prob}%")
        if (day is not None and day.precip is not None and day.precip > 0
                and prob is None):
            bits.append(f"预计降水 {day.precip:g} 毫米")
        text = head + ("，" + "，".join(bits) if bits else "") + "。"

        rainy = _is_rainy(day, report)
        if asks_rain:
            kind = "下雪" if ("雪" in compact and "雨" not in compact) else "下雨"
            if rainy:
                text = text[:-1] + f"，有可能{kind}，出门记得带伞。"
            else:
                text = text[:-1] + f"，基本不会{kind}。"
        elif rainy:
            text = text[:-1] + "，出门记得带伞。"
        elif day is not None:
            tip = _comfort_tip(day.temp_min, day.temp_max)
            if tip:
                text = text[:-1] + "，" + tip + "。"

    if report.stale:
        if report.age_minutes > 0:
            text += f"（天气数据是 {report.age_minutes} 分钟前的，刚才没连上天气服务）"
        else:
            text += "（刚才没连上天气服务，这是上一次的天气数据）"
    return SkillResult(text, "weather", suggestions=["明天天气怎么样"])


_WEATHER_RE = re.compile(
    r"(天气|气温|下雨|下雪|带伞|雨伞|冷不冷|热不热|刮风|风大|空气质量|雾霾|"
    r"(今天|明天|后天|现在|外面).{0,4}(多少度|几度))"
)


def route(text: str, store, now: Optional[datetime] = None, settings=None) -> Optional[SkillResult]:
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

    if re.search(r"提醒|叫我|闹钟|定时|倒计时|计时器", compact):
        due, rest = _parse_due(compact, now)
        if "闹钟" in compact or re.search(r"叫我起床|叫我起来", compact):
            kind = "alarm"
        elif "倒计时" in compact or "计时器" in compact:
            kind = "countdown"
        else:
            kind = "reminder"
        body = _clean(rest) or _clean(compact)
        # 闹钟/倒计时通常没有“事项”，洗完之后剩下的往往还是时间本身，给一个有意义的默认名
        if kind == "alarm" and (not body or re.search(r"点|时|:|：", body)):
            body = "闹钟"
        elif kind == "countdown" and (not body or re.search(r"分钟|秒|小时|钟头", body)):
            body = "计时结束"
        if kind == "alarm" and not due:
            return SkillResult("要定几点的闹钟？可以说“定个明早七点的闹钟”。", "reminder_help")
        if kind == "countdown" and not due:
            return SkillResult("要计时多久？可以说“倒计时 5 分钟”。", "reminder_help")
        if not body:
            return SkillResult("要提醒你什么？可以说“10 分钟后提醒我喝水”。", "reminder_help")
        store.add_reminder(body, due.strftime("%Y-%m-%dT%H:%M:%S") if due else "", kind)
        when = f"{due.strftime('%H:%M')}" if due else "你下次打开时"
        if due and due.date() != now.date():
            when = f"{due.strftime('%m 月 %d 日 %H:%M')}"
        if kind == "alarm":
            text = f"好，闹钟定在 {when}。"
        elif kind == "countdown":
            text = f"好，倒计时到 {when} 结束，到点我叫你。"
        else:
            text = f"好，{when} 提醒你{body}。"
        return SkillResult(text, kind, reminder=True,
                           suggestions=["看看我的提醒"], kind=kind)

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
                           "设提醒、记备忘、查天气，模型和语音都在本机，不经过任何服务器。",
                           "about",
                           suggestions=["现在几点", "今天天气怎么样"])

    # ---------- 天气：确定性技能优先，不让大模型编温度 ----------
    if _WEATHER_RE.search(compact):
        if settings is None:
            return SkillResult("天气要先在设置里选好城市。", "weather_error")
        return _weather_reply(compact, settings, now)

    return None
