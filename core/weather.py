"""天气数据源：默认内置 Open-Meteo（免 Key），设置里可换成和风天气。

天气数据必须实时联网，这里说的“内置”是内置默认数据源与解析，不是内置气象数据。
不引入第三方 HTTP 库；结果按城市缓存 10 分钟，连不上时退回上一次成功的数据并标明
是多久前的，绝不编造温度。城市坐标来自 core.regions 的区划库（区县优先）。
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from typing import Any, Optional

from . import regions

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
DEFAULT_QWEATHER_HOST = "https://devapi.qweather.com"
CACHE_TTL = 600  # 秒：天气变化没那么快，10 分钟内不重复打接口
USER_AGENT = "DXA-Desktop/1.0"

# WMO 天气代码 → 中文天气现象（Open-Meteo 用代码，播报必须说人话）
WMO_CODES: dict[int, str] = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "有雾", 48: "雾凇",
    51: "毛毛雨", 53: "小雨", 55: "中雨", 56: "冻雨", 57: "冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "强阵雨", 82: "暴雨", 85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷暴",
}

_WIND_DIRS = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")
# 蒲福风级上限（km/h）：1 级最高 5，2 级最高 11…… 小于 1 km/h 记 0 级
_BEAUFORT_KMH = (5, 11, 19, 28, 38, 49, 61, 74, 88, 102, 117)


class WeatherError(RuntimeError):
    """可以直接展示给用户的天气错误（不含 URL / Key）。"""


@dataclass
class Daily:
    date: str
    text: str
    temp_max: Optional[float] = None
    temp_min: Optional[float] = None
    precip_prob: Optional[int] = None
    precip: Optional[float] = None


@dataclass
class Weather:
    city: str
    source: str                 # builtin / qweather
    text: str = ""
    temp: Optional[float] = None
    feels_like: Optional[float] = None
    humidity: Optional[int] = None
    wind: str = ""
    precip_prob: Optional[int] = None
    daily: list[Daily] = field(default_factory=list)
    fetched_at: float = 0.0
    stale: bool = False
    age_minutes: int = 0


_cache: dict[tuple, tuple[float, Weather]] = {}
_last_good: dict[tuple, tuple[float, Weather]] = {}
_lock = threading.Lock()


def _now() -> float:
    return time.time()


def clear_cache() -> None:
    """换了数据源/Key/Host 或城市后调用，避免拿到旧配置查出来的结果。"""
    with _lock:
        _cache.clear()
        _last_good.clear()


# ----------------------------------------------------------------------
# 小工具：容错取值与单位换算
# ----------------------------------------------------------------------

def _float(value: Any) -> Optional[float]:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> Optional[int]:
    try:
        return None if value is None or value == "" else int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _wind_level(speed_kmh: float) -> int:
    if speed_kmh < 1:
        return 0
    for level, upper in enumerate(_BEAUFORT_KMH, start=1):
        if speed_kmh <= upper:
            return level
    return 12


def _direction_text(degrees: Optional[float]) -> str:
    if degrees is None:
        return ""
    idx = int(((degrees % 360) + 22.5) // 45) % 8
    return _WIND_DIRS[idx] + "风"


def _wind_text(speed: Optional[float], degrees: Optional[float]) -> str:
    if speed is None:
        return ""
    level = _wind_level(speed)
    if level <= 0:
        return "微风"
    direction = _direction_text(degrees)
    return f"{direction} {level} 级" if direction else f"{level} 级风"


# ----------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------

def _get_json(url: str, timeout: float) -> dict:
    """请求 JSON。报错只给可读原因，不带 URL（和风的 Key 在查询串里）。"""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
    except urllib.error.HTTPError as exc:
        raise WeatherError(f"天气服务返回 HTTP {exc.code}，稍后再试") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise WeatherError("天气服务超时，检查一下网络") from exc
        raise WeatherError("连不上天气服务，检查一下网络") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise WeatherError("天气服务超时，检查一下网络") from exc
    except OSError as exc:
        raise WeatherError("连不上天气服务，检查一下网络") from exc
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WeatherError("天气服务返回的不是有效数据") from exc
    if not isinstance(data, dict):
        raise WeatherError("天气服务返回的不是有效数据")
    return data


# ----------------------------------------------------------------------
# 定位
# ----------------------------------------------------------------------

def _locate(settings, city_code: Optional[str] = None,
            city_name: Optional[str] = None) -> Optional[dict]:
    """按编码取坐标；编码缺失或换城市未保存时，用城市名兜底匹配。"""
    code = str(city_code if city_code is not None else settings.get("city_code") or "").strip()
    name = str(city_name if city_name is not None else settings.get("city") or "").strip()
    loc = regions.resolve(code) if code else None
    if loc is None:
        loc = regions.best_match(name)
    if not loc or loc.get("lat") is None or loc.get("lon") is None:
        return None
    return loc


# ----------------------------------------------------------------------
# 两个数据源
# ----------------------------------------------------------------------

def _fetch_open_meteo(city: str, lat: float, lon: float, days: int, timeout: float) -> Weather:
    params = {
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "current": ("temperature_2m,relative_humidity_2m,apparent_temperature,"
                    "weather_code,wind_speed_10m,wind_direction_10m"),
        "daily": ("weather_code,temperature_2m_max,temperature_2m_min,"
                  "precipitation_probability_max"),
        "timezone": "auto",
        "forecast_days": max(1, min(int(days), 7)),
        "language": "zh",
    }
    data = _get_json(OPEN_METEO_URL + "?" + urllib.parse.urlencode(params), timeout)
    cur = data.get("current") or {}
    daily_raw = data.get("daily") or {}
    times = daily_raw.get("time") or []
    codes = daily_raw.get("weather_code") or []
    highs = daily_raw.get("temperature_2m_max") or []
    lows = daily_raw.get("temperature_2m_min") or []
    probs = daily_raw.get("precipitation_probability_max") or []

    daily: list[Daily] = []
    for i, day in enumerate(times):
        daily.append(Daily(
            date=str(day),
            text=WMO_CODES.get(_int(codes[i]) if i < len(codes) else None, "未知天气"),
            temp_max=_float(highs[i]) if i < len(highs) else None,
            temp_min=_float(lows[i]) if i < len(lows) else None,
            precip_prob=_int(probs[i]) if i < len(probs) else None,
        ))
    if not daily and cur.get("temperature_2m") is None:
        raise WeatherError("天气服务返回的内容不完整")

    return Weather(
        city=city,
        source="builtin",
        text=WMO_CODES.get(_int(cur.get("weather_code")), "未知天气"),
        temp=_float(cur.get("temperature_2m")),
        feels_like=_float(cur.get("apparent_temperature")),
        humidity=_int(cur.get("relative_humidity_2m")),
        wind=_wind_text(_float(cur.get("wind_speed_10m")), _float(cur.get("wind_direction_10m"))),
        precip_prob=daily[0].precip_prob if daily else None,
        daily=daily,
        fetched_at=_now(),
    )


def _qweather_base(host: str) -> str:
    base = (host or "").strip().rstrip("/")
    if not base:
        base = DEFAULT_QWEATHER_HOST
    if not base.startswith(("http://", "https://")):
        base = "https://" + base
    return base


def _check_qweather(data: dict) -> None:
    code = str(data.get("code") or "").strip()
    if code and code != "200":
        raise WeatherError(f"和风天气返回错误码 {code}（检查 Key 与 API Host）")


def _fetch_qweather(city: str, lat: float, lon: float, days: int, timeout: float,
                    key: str, host: str) -> Weather:
    if not key:
        raise WeatherError("和风天气需要 API Key：到「设置 → 天气」填好，或把数据源改回内置")
    base = _qweather_base(host)
    location = f"{lon:.2f},{lat:.2f}"
    query = urllib.parse.urlencode({"location": location, "key": key})
    now_data = _get_json(f"{base}/v7/weather/now?{query}", timeout)
    _check_qweather(now_data)
    cur = now_data.get("now")
    if not isinstance(cur, dict):
        raise WeatherError("和风天气返回的内容不完整")
    # 今日高低温在日预报里，所以哪怕只问今天也取 3d 再截断
    days_data = _get_json(f"{base}/v7/weather/3d?{query}", timeout)
    _check_qweather(days_data)
    daily_raw = days_data.get("daily") or []
    daily_data = daily_raw[:min(int(days), 3)]

    daily = [Daily(
        date=str(item.get("fxDate") or ""),
        text=str(item.get("textDay") or "未知天气"),
        temp_max=_float(item.get("tempMax")),
        temp_min=_float(item.get("tempMin")),
        precip=_float(item.get("precip")),
    ) for item in daily_data if isinstance(item, dict)]
    wind_dir = str(cur.get("windDir") or "")
    wind_scale = str(cur.get("windScale") or "")
    wind = " ".join(x for x in (wind_dir, f"{wind_scale} 级" if wind_scale else "") if x)

    return Weather(
        city=city,
        source="qweather",
        text=str(cur.get("text") or "未知天气"),
        temp=_float(cur.get("temp")),
        feels_like=_float(cur.get("feelsLike")),
        humidity=_int(cur.get("humidity")),
        wind=wind,
        precip_prob=None,  # 和风 3d 不返回降水概率，只给降水量
        daily=daily,
        fetched_at=_now(),
    )


# ----------------------------------------------------------------------
# 对外入口
# ----------------------------------------------------------------------

def get_weather(settings, days: int = 3, timeout: float = 5.0, use_cache: bool = True,
                source: Optional[str] = None, key: Optional[str] = None,
                host: Optional[str] = None, city_code: Optional[str] = None,
                city_name: Optional[str] = None) -> Weather:
    """查询天气。source/key/host/city_* 用于设置页“测试”按钮在保存前试新配置。

    settings 需提供 .get(key, default) 与 .weather_key 属性（core.settings.Settings）。
    """
    src = (source if source is not None else str(settings.get("weather_source") or "builtin"))
    src = src.strip() or "builtin"
    if src not in ("builtin", "qweather"):
        raise WeatherError(f"不认识的天气数据源：{src}")

    loc = _locate(settings, city_code, city_name)
    if loc is None:
        raise WeatherError("还没选城市：到「设置 → 界面」选一下所在城市，再问天气")

    city = str(loc.get("label") or loc.get("city") or "")
    lat, lon = float(loc["lat"]), float(loc["lon"])
    days = max(1, min(int(days), 7))
    cache_key = (src, str(loc.get("code") or f"{lat:.2f},{lon:.2f}"), days)
    now = _now()

    with _lock:
        hit = _cache.get(cache_key)
    if use_cache and hit and now - hit[0] < CACHE_TTL:
        return hit[1]

    def stale_or_raise(err: WeatherError) -> Weather:
        with _lock:
            old = _last_good.get(cache_key)
        if old is None:
            raise err
        ts, cached = old
        return replace(cached, stale=True, age_minutes=max(0, int((now - ts) // 60)))

    try:
        if src == "builtin":
            report = _fetch_open_meteo(city, lat, lon, days, timeout)
        else:
            api_key = (key if key is not None else settings.weather_key).strip()
            api_host = (host if host is not None
                        else str(settings.get("weather_host") or "")).strip()
            report = _fetch_qweather(city, lat, lon, days, timeout, api_key, api_host)
    except WeatherError as exc:
        return stale_or_raise(exc)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        return stale_or_raise(WeatherError("天气服务返回的数据格式变了，稍后再试"))

    with _lock:
        _cache[cache_key] = (now, report)
        _last_good[cache_key] = (now, report)
    return report


def brief(report: Weather) -> str:
    """单行摘要，给设置页「测试天气」、自检和日志用。"""
    parts = [report.city or "—", report.text or "—"]
    if report.temp is not None:
        parts.append(f"现在 {report.temp:.0f}°C")
    if report.daily:
        day = report.daily[0]
        if day.temp_min is not None and day.temp_max is not None:
            parts.append(f"今天 {day.temp_min:.0f}~{day.temp_max:.0f}°C")
        if day.precip_prob is not None:
            parts.append(f"降水概率 {day.precip_prob}%")
    if report.humidity is not None:
        parts.append(f"湿度 {report.humidity}%")
    if report.wind:
        parts.append(report.wind)
    tail = "（旧数据，%d 分钟前；刚才没连上天气服务）" % report.age_minutes if report.stale else ""
    return " · ".join(parts) + tail


def source_label(source: str) -> str:
    return "和风天气" if source == "qweather" else "Open-Meteo"
