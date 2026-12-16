"""播放链路回归：MP3 必须本地解码后走 waveaudio，绝不能再走 DirectShow 的 mpegvideo。

mpegvideo 会加载系统里的 LAV Audio Decoder，每播一次都在系统状态栏留一个
LAV 图标（用户截图里那一排），所以这条约束要锁死。
"""
from __future__ import annotations

import array
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "client"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import audio  # noqa: E402


def test_apply_gain_scales_pcm16() -> None:
    pcm = array.array("h", [1000, -2000, 3000]).tobytes()
    scaled = audio.apply_gain_pcm16(pcm, 0.5)
    assert array.array("h", scaled) == array.array("h", [500, -1000, 1500])
    assert audio.apply_gain_pcm16(pcm, 1.0) is pcm, "满音量不该多拷一份"


def test_wav_input_gets_volume_applied() -> None:
    pcm = array.array("h", [4000, -4000] * 100).tobytes()
    wav = audio.pcm16_wav(pcm, 16000)
    out = audio._decode_to_wav(wav, "audio/wav", 50)
    parsed = audio.parse_wav_pcm16(out)
    assert parsed is not None
    data, rate, channels, width = parsed
    assert (rate, channels, width) == (16000, 1, 2)
    assert array.array("h", data)[0] == 2000


def test_mp3_is_decoded_in_process_and_played_as_waveaudio(monkeypatch) -> None:
    class Decoded:
        samples = array.array("h", [100, -100] * 200)
        sample_rate = 44100
        nchannels = 1

    fake = types.SimpleNamespace(
        SampleFormat=types.SimpleNamespace(SIGNED16=2),
        decode=lambda *a, **k: Decoded(),
    )
    monkeypatch.setattr(audio, "miniaudio", fake)

    wav = audio._decode_to_wav(b"\xff\xfb\x90\x00fake-mp3-frame", "audio/mpeg", 70)
    assert wav is not None and wav[:4] == b"RIFF"

    commands: list[str] = []
    player = audio.AudioPlayer()
    monkeypatch.setattr(player, "_mci", lambda cmd: (commands.append(cmd), "")[1])
    monkeypatch.setattr(player, "_write_temp", lambda data, suffix: f"C:/tmp/x{suffix}")
    assert player.play(b"\xff\xfb\x90\x00fake-mp3-frame", "audio/mpeg", 70) is True

    joined = " | ".join(commands)
    assert "type waveaudio" in joined
    assert "mpegvideo" not in joined, "走 mpegvideo 就会拉起 LAV 解码器图标"
    assert "setaudio" not in joined, "音量已在解码时做进 PCM，不再依赖设备混音"
    assert "play dxa_audio" in joined


def test_fallback_when_no_miniaudio_keeps_old_path(monkeypatch) -> None:
    """源码环境没装 miniaudio 时退回旧路径，不能直接崩。"""
    monkeypatch.setattr(audio, "miniaudio", None)
    assert audio._decode_to_wav(b"\xff\xfb\x90\x00mp3", "audio/mpeg", 70) is None
    # 16bit WAV 仍然可以走软件增益，不依赖 miniaudio
    wav = audio.pcm16_wav(array.array("h", [100] * 20).tobytes(), 16000)
    assert audio._decode_to_wav(wav, "audio/wav", 70) is not None
