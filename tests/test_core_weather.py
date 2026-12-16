"""天气数据源测试：解析、缓存、旧数据降级、和风配置与技能措辞，全部离线（HTTP 用替身）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "client"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import regions, skills, weather  # noqa: E402
from core.db import Store  # noqa: E402
from core.engine import Engine  # noqa: E402
from core.settings import Settings  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_weather_cache():
    weather.clear_cache()
    yield
    weather.clear_cache()


@pytest.fixture
def home_settings(tmp_path: Path) -> Settings:
    settings = Settings(tmp_path / "settings.json")
    loc = regions.best_match("北京")
    settings.update(city=loc["label"], city_code=loc["code"])
    return settings


OPEN_METEO_SAMPLE = {
    "current": {
        "temperature_2m": 5.2, "relative_humidity_2m": 40, "apparent_temperature": 2.1,
        "weather_code": 3, "wind_speed_10m": 16.0, "wind_direction_10m": 45,
    },
    "daily": {
        "time": ["2026-12-16", "2026-12-17", "2026-12-18"],
        "weather_code": [3, 61, 0],
        "temperature_2m_max": [8.0, 9.0, 10.0],
        "temperature_2m_min": [1.0, 2.0, 0.0],
        "precipitation_probability_max": [20, 60, 10],
    },
}


def test_open_meteo_parses_current_and_daily(home_settings: Settings, monkeypatch) -> None:
    urls: list[str] = []

    def fake_get_json(url: str, timeout: float) -> dict:
        urls.append(url)
        return OPEN_METEO_SAMPLE

    monkeypatch.setattr(weather, "_get_json", fake_get_json)
    report = weather.get_weather(home_settings, days=3, use_cache=False)

    assert "api.open-meteo.com/v1/forecast" in urls[0]
    assert "forecast_days=3" in urls[0]
    assert report.source == "builtin"
    assert report.city == "北京市" or "北京" in report.city
    assert report.text == "阴"
    assert report.temp == pytest.approx(5.2)
    assert report.feels_like == pytest.approx(2.1)
    assert report.humidity == 40
    assert report.wind == "东北风 3 级"
    assert report.precip_prob == 20
    assert [day.text for day in report.daily] == ["阴", "小雨", "晴"]
    assert report.daily[1].temp_max == 9.0
    assert report.daily[1].precip_prob == 60
    summary = weather.brief(report)
    assert "今天 1~8°C" in summary and "降水概率 20%" in summary


def test_cache_avoids_duplicate_requests(home_settings: Settings, monkeypatch) -> None:
    calls = {"n": 0}

    def fake_get_json(url: str, timeout: float) -> dict:
        calls["n"] += 1
        return OPEN_METEO_SAMPLE

    monkeypatch.setattr(weather, "_get_json", fake_get_json)
    first = weather.get_weather(home_settings, days=3)
    second = weather.get_weather(home_settings, days=3)
    assert first is second
    assert calls["n"] == 1
    weather.get_weather(home_settings, days=3, use_cache=False)
    assert calls["n"] == 2


def test_stale_fallback_marks_age(home_settings: Settings, monkeypatch) -> None:
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(weather, "_now", lambda: clock["now"])
    monkeypatch.setattr(weather, "_get_json",
                        lambda url, timeout: OPEN_METEO_SAMPLE)
    fresh = weather.get_weather(home_settings, days=3)
    assert fresh.stale is False

    clock["now"] += 1000  # 超过 10 分钟缓存，且网络断了

    def broken(url: str, timeout: float) -> dict:
        raise weather.WeatherError("连不上天气服务，检查一下网络")

    monkeypatch.setattr(weather, "_get_json", broken)
    stale = weather.get_weather(home_settings, days=3)
    assert stale.stale is True
    assert stale.age_minutes == 16
    assert stale.temp == pytest.approx(5.2)
    assert "旧数据" in weather.brief(stale)


def test_no_network_and_no_history_raises(home_settings: Settings, monkeypatch) -> None:
    def broken(url: str, timeout: float) -> dict:
        raise weather.WeatherError("天气服务超时，检查一下网络")

    monkeypatch.setattr(weather, "_get_json", broken)
    with pytest.raises(weather.WeatherError, match="超时"):
        weather.get_weather(home_settings, days=3)


def test_missing_city_gives_actionable_error(tmp_path: Path, monkeypatch) -> None:
    settings = Settings(tmp_path / "settings.json")
    called = {"n": 0}

    def fake_get_json(url: str, timeout: float) -> dict:
        called["n"] += 1
        return {}

    monkeypatch.setattr(weather, "_get_json", fake_get_json)
    with pytest.raises(weather.WeatherError, match="城市"):
        weather.get_weather(settings, days=1)
    assert called["n"] == 0, "没选城市不应该发请求"


def test_qweather_uses_saved_key_and_host(home_settings: Settings, monkeypatch) -> None:
    home_settings.set_weather_key("secret-abc")
    home_settings.update(weather_source="qweather", weather_host="myhost.qweatherapi.com")
    urls: list[str] = []

    def fake_get_json(url: str, timeout: float) -> dict:
        urls.append(url)
        if "/v7/weather/now" in url:
            return {"code": "200", "now": {
                "temp": "6", "feelsLike": "3", "text": "多云", "humidity": "52",
                "windDir": "东北风", "windScale": "3", "precip": "0.0"}}
        return {"code": "200", "daily": [
            {"fxDate": "2026-12-16", "textDay": "多云", "tempMax": "8", "tempMin": "1", "precip": "0.0"},
            {"fxDate": "2026-12-17", "textDay": "小雨", "tempMax": "9", "tempMin": "2", "precip": "3.2"},
        ]}

    monkeypatch.setattr(weather, "_get_json", fake_get_json)
    report = weather.get_weather(home_settings, days=3, use_cache=False)

    assert urls[0].startswith("https://myhost.qweatherapi.com/v7/weather/now?")
    assert urls[1].startswith("https://myhost.qweatherapi.com/v7/weather/3d?")
    assert "key=secret-abc" in urls[0]
    assert "location=" in urls[0]
    assert report.source == "qweather"
    assert report.text == "多云"
    assert report.temp == 6.0
    assert report.wind == "东北风 3 级"
    assert report.daily[1].text == "小雨"
    assert report.daily[1].precip == pytest.approx(3.2)
    assert "secret-abc" not in weather.brief(report)


def test_qweather_requires_key_and_reports_error_code(home_settings: Settings, monkeypatch) -> None:
    with pytest.raises(weather.WeatherError, match="Key"):
        weather.get_weather(home_settings, days=1, source="qweather", key="", use_cache=False)

    monkeypatch.setattr(weather, "_get_json",
                        lambda url, timeout: {"code": "401"})
    with pytest.raises(weather.WeatherError, match="401"):
        weather.get_weather(home_settings, days=1, source="qweather",
                            key="bad-key", use_cache=False)


def _fake_report(*, rainy: bool = True, stale: bool = False) -> weather.Weather:
    return weather.Weather(
        city="北京市朝阳区", source="builtin", text="阴", temp=5.2, feels_like=2.1,
        humidity=40, wind="东北风 3 级", precip_prob=20 if not rainy else 60,
        daily=[
            weather.Daily("2026-12-16", "阴", 8.0, 1.0, 20),
            weather.Daily("2026-12-17", "小雨" if rainy else "晴", 9.0, 2.0, 60 if rainy else 10),
            weather.Daily("2026-12-18", "晴", 10.0, 0.0, 5),
        ],
        stale=stale, age_minutes=20 if stale else 0,
    )


def test_skill_phrases_weather_without_llm(tmp_path: Path, home_settings: Settings, monkeypatch) -> None:
    store = Store(tmp_path / "dxa.db")
    monkeypatch.setattr(weather, "get_weather", lambda *a, **k: _fake_report(rainy=True))

    today = skills.route("今天天气怎么样", store, settings=home_settings)
    assert today.intent == "weather"
    assert "北京市朝阳区今天阴" in today.text
    assert "现在 5 度" in today.text
    assert "体感 2 度" in today.text
    assert "气温 1 到 8 度" in today.text

    rainy = skills.route("明天会下雨吗", store, settings=home_settings)
    assert rainy.intent == "weather"
    assert "明天小雨" in rainy.text
    assert "出门记得带伞" in rainy.text

    whole = skills.route("未来三天天气", store, settings=home_settings)
    assert "未来三天" in whole.text and "后天晴" in whole.text
    store.close()


def test_skill_says_will_not_rain_and_marks_stale(tmp_path: Path, home_settings: Settings, monkeypatch) -> None:
    store = Store(tmp_path / "dxa.db")
    monkeypatch.setattr(weather, "get_weather", lambda *a, **k: _fake_report(rainy=False))
    result = skills.route("明天会下雨吗", store, settings=home_settings)
    assert "基本不会下雨" in result.text

    monkeypatch.setattr(weather, "get_weather", lambda *a, **k: _fake_report(rainy=True, stale=True))
    stale = skills.route("今天天气怎么样", store, settings=home_settings)
    assert "20 分钟前" in stale.text and "没连上天气服务" in stale.text
    store.close()


def test_skill_without_city_or_network_reports_error(tmp_path: Path, monkeypatch) -> None:
    store = Store(tmp_path / "dxa.db")
    settings = Settings(tmp_path / "settings.json")
    result = skills.route("今天天气怎么样", store, settings=settings)
    assert result.intent == "weather_error"
    assert "城市" in result.text

    def broken(*args, **kwargs):
        raise weather.WeatherError("天气服务超时，检查一下网络")

    monkeypatch.setattr(weather, "get_weather", broken)
    failed = skills.route("明天天气怎么样", store, settings=settings)
    assert failed.intent == "weather_error"
    assert "超时" in failed.text
    store.close()


def test_engine_passes_settings_to_weather_skill(tmp_path: Path, home_settings: Settings, monkeypatch) -> None:
    store = Store(tmp_path / "dxa.db")
    monkeypatch.setattr(weather, "get_weather", lambda *a, **k: _fake_report(rainy=False))
    engine = Engine(home_settings, store)
    result = engine.ask("明天天气怎么样", history=[])
    assert result["intent"] == "weather"
    assert "北京市朝阳区明天" in result["text"]
    store.close()


def test_settings_encrypts_and_masks_weather_key(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    settings = Settings(path)
    settings.set_weather_key("wx-secret-123")

    raw = path.read_text(encoding="utf-8")
    assert "wx-secret-123" not in raw, "Key 不能明文落盘"
    assert settings.weather_key == "wx-secret-123"
    view = settings.public_view()
    assert view["weather_key_set"] is True
    assert "wx-secret-123" not in str(view)

    reloaded = Settings(path)
    assert reloaded.weather_key == "wx-secret-123"
    reloaded.set_weather_key("")
    assert reloaded.weather_key == ""
