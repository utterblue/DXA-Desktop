"""单机版内核回归测试：技能路由、提醒/备忘、历史、LocalApi 兼容层。

不依赖网络与麦克风：大模型调用用替身，语音只测“不可用时是否给出可读提示”。
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "client"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import skills  # noqa: E402
from core.db import Store  # noqa: E402
from core.engine import Engine, EngineError  # noqa: E402
from core.llm import LLMClient, LLMError  # noqa: E402
from core.settings import Settings  # noqa: E402


def _fixture(tmp_path: Path):
    settings = Settings(tmp_path / "settings.json")
    store = Store(tmp_path / "dxa.db")
    return settings, store, Engine(settings, store)


def test_time_and_date_are_answered_locally(tmp_path: Path) -> None:
    _settings, store, engine = _fixture(tmp_path)
    result = engine.ask("现在几点", history=[])
    assert result["intent"] == "time"
    assert ":" in result["text"]

    result = engine.ask("今天几号", history=[])
    assert result["intent"] == "time"
    assert "星期" in result["text"]
    store.close()


def test_reminder_parses_relative_time(tmp_path: Path) -> None:
    _settings, store, engine = _fixture(tmp_path)
    result = engine.ask("10分钟后提醒我喝水", history=[])
    assert result["intent"] == "reminder"
    assert result["reminder"] is True

    rows = store.list_reminders(status="pending")
    assert len(rows) == 1
    assert rows[0]["text"] == "喝水"
    assert rows[0]["due_at"], "相对时间必须换算成具体时刻"
    store.close()


def test_reminder_query_does_not_create_new_one(tmp_path: Path) -> None:
    """“我的提醒”曾经被当成新建提醒，是这套路由最容易踩的坑。"""
    _settings, store, engine = _fixture(tmp_path)
    engine.ask("我的提醒", history=[])
    assert store.list_reminders(status="pending") == []

    engine.ask("10分钟后提醒我喝水", history=[])
    listing = engine.ask("我的提醒", history=[])
    assert listing["intent"] == "reminder_list"
    assert "喝水" in listing["text"]
    assert len(store.list_reminders(status="pending")) == 1
    store.close()


def test_memo_lifecycle(tmp_path: Path) -> None:
    _settings, store, engine = _fixture(tmp_path)
    engine.ask("记一下：明天买牛奶", history=[])
    memos = store.list_memos()
    assert [item["content"] for item in memos] == ["明天买牛奶"]

    listing = engine.ask("我的备忘", history=[])
    assert listing["intent"] == "memo_list"
    assert "明天买牛奶" in listing["text"]

    engine.ask("完成备忘", history=[])
    assert store.list_memos(done=False) == []
    store.close()


def test_custom_skill_wins_over_llm(tmp_path: Path, monkeypatch) -> None:
    _settings, store, engine = _fixture(tmp_path)
    store.add_skill("公司 wifi 密码", "在茶水间白板上")

    def boom(*_args, **_kwargs):
        raise AssertionError("命中自定义技能时不应该调用大模型")

    monkeypatch.setattr(LLMClient, "chat", boom)
    result = engine.ask("公司 wifi 密码是多少", history=[])
    assert result["intent"] == "skill"
    assert result["text"] == "在茶水间白板上"
    store.close()


def test_llm_failure_is_reported_with_hint(tmp_path: Path, monkeypatch) -> None:
    _settings, store, engine = _fixture(tmp_path)

    def refuse(self, *_args, **_kwargs):
        raise LLMError("无法连接模型服务：Connection refused", 0,
                       hint="确认 Ollama 等运行时已在运行")

    monkeypatch.setattr(LLMClient, "chat", refuse)
    try:
        engine.ask("帮我写一句自我介绍", history=[])
    except EngineError as exc:
        assert "无法连接" in exc.message
        assert "Ollama" in exc.hint
    else:
        raise AssertionError("模型不可用时应抛出 EngineError，而不是返回空答案")
    store.close()


def test_history_records_each_exchange(tmp_path: Path) -> None:
    _settings, store, engine = _fixture(tmp_path)
    engine.ask("现在几点", history=[])
    rows = store.history()
    assert len(rows) == 1
    assert rows[0]["recognized_text"] == "现在几点"
    assert rows[0]["answer"]
    assert set(rows[0]) >= {"created_at", "intent", "recognized_text", "status", "latency_ms"}
    store.close()


def test_local_api_routes_regions_and_tts(tmp_path: Path, monkeypatch) -> None:
    import local_api

    settings, store, _engine = _fixture(tmp_path)
    api = local_api.LocalApi(settings=settings, store=store)

    tree = api.get("/api/v1/regions")
    assert tree["provinces"], "省市数据必须随包提供"
    hits = api.get("/api/v1/regions/search", {"q": "杭州"})["items"]
    assert hits, "拼音/汉字检索应能命中"

    stream = api.get("/api/v1/voice/stream", {"text": "你好"})
    url = stream["segments"][0]["url"]
    assert url.startswith("local-tts://")

    monkeypatch.setattr(local_api.LocalApi, "speaker",
                        property(lambda self: type("S", (), {
                            "available": True,
                            "synthesize": lambda _self, text: (b"RIFFfake", "audio/wav")})()))
    assert api.download(url) == b"RIFFfake"

    # 识别器把本地模型缓存指到数据目录（曾经误写成 settings.models_dir()，构造即崩），
    # 并且外层统一封装成“本地优先、在线兜底”的 SpeechRecognizer
    from core.settings import models_dir
    assert api.recognizer.local.models_dir == models_dir()
    assert api.recognizer.online is not None

    # 单机版没有设备与场景：这些接口在 v2.0 已经删掉，调不到才是预期
    assert not hasattr(api, "devices")
    assert not hasattr(api, "scenes")
    store.close()


def test_skill_time_parser_handles_tomorrow_morning() -> None:
    now = datetime(2026, 12, 12, 21, 30)
    due, rest = skills._parse_due("明天早上8点提醒我开会", now)
    assert due == datetime(2026, 12, 13, 8, 0)
    assert "提醒" in rest


def test_wav_to_array_decodes_downmixes_and_resamples() -> None:
    """识别前的解码自己用 wave + numpy 完成，绕开 PyAV 的版本兼容问题。"""
    import pytest

    np = pytest.importorskip("numpy")
    from core.asr import pcm_to_wav, wav_to_array

    signal = (np.sin(np.linspace(0, 200, 32000)) * 16384).astype("<i2")
    arr = wav_to_array(pcm_to_wav(signal.tobytes(), 16000, 1), 16000)
    assert arr.dtype == np.float32
    assert len(arr) == 32000
    assert 0.3 < float(np.abs(arr).max()) < 0.6, "16 位满幅一半应映射到 ±0.5"

    stereo = np.stack([signal, signal], axis=1).reshape(-1)
    assert len(wav_to_array(pcm_to_wav(stereo.tobytes(), 16000, 2), 16000)) == 32000

    wide = wav_to_array(pcm_to_wav(np.tile(signal, 3).tobytes(), 48000, 1), 16000)
    assert abs(len(wide) - 32000) < 8, "48k 转 16k 应按比例重采样"
    assert wav_to_array(b"", 16000).size == 0


def test_local_model_state_and_prepare_helpers(tmp_path) -> None:
    """设置页的「下载/检查模型」靠这两个属性判断状态，不能靠加载模型。"""
    from core.asr import Recognizer

    rec = Recognizer(model_size="base", models_dir=tmp_path)
    assert rec.model_present is False
    assert rec.model_size_mb == 0.0

    folder = tmp_path / "base"
    folder.mkdir()
    (folder / "model.bin").write_bytes(b"x" * 2048)
    (folder / "config.json").write_text("{}", encoding="utf-8")
    assert rec.model_present is True
    assert rec.model_size_mb > 0

    # 只认 base：换个模型规格就是另一份权重
    assert Recognizer(model_size="small", models_dir=tmp_path).model_present is False
    assert Recognizer(model_size="base").model_present is False


def test_speech_recognizer_local_mode_never_falls_back(monkeypatch) -> None:
    """识别方式设成 local 时只走本地，避免偷偷上传录音。"""
    import pytest

    from core.asr import ASRError, SpeechRecognizer

    class Local:
        available = True
        label = "local-mock"

        def transcribe(self, audio, sample_rate=16000):
            raise ASRError("本地坏了")

    class Online:
        available = True
        label = "online-mock"

        def transcribe(self, audio, sample_rate=16000):  # pragma: no cover - 不该被调用
            raise AssertionError("local 模式不应该调用在线识别")

    recognizer = SpeechRecognizer(Local(), Online(), mode="local")
    with pytest.raises(ASRError, match="本地坏了"):
        recognizer.transcribe(b"RIFF")


def test_av_shim_when_package_removed(monkeypatch) -> None:
    """全量版把 av 从包里剔了，faster-whisper 顶层 import 要靠空壳顶住。"""
    import importlib.util
    import sys

    from core.asr import install_av_shim

    monkeypatch.delitem(sys.modules, "av", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "av" else importlib.util.find_spec(name))
    assert install_av_shim() is True
    assert sys.modules["av"].__doc__.startswith("shim")
    # 再调一次应该认出来已存在，不重复注入
    assert install_av_shim() is False
