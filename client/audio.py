"""客户端音频能力：VAD 录音、WAV 处理、本地解码播放与轻量声纹特征。"""
from __future__ import annotations

import array
import ctypes
import io
import math
import os
import queue
import struct
import sys
import tempfile
import threading
import time
import wave
from typing import Callable, Optional

try:
    import sounddevice as sd  # type: ignore
except Exception:  # noqa: BLE001
    sd = None

try:
    # MP3/FLAC 等解码：纯本地、不经过 DirectShow，见 decode_to_pcm 的说明
    import miniaudio  # type: ignore
except Exception:  # noqa: BLE001 - 源码环境没装时退回旧的 MCI 路径
    miniaudio = None

try:
    import winsound  # type: ignore
except Exception:  # noqa: BLE001
    winsound = None

SAMPLE_RATE = 16_000
BLOCK = 800  # 50ms
DEFAULT_OPEN_TIMEOUT = 5.0  # 打开麦克风的总预算：设备多时逐个试，别过早放弃
ATTEMPT_TIMEOUT = 0.9  # 单个候选最长等待首帧时间
SILENT_RMS = 120.0  # 低于这个能量的片段按静音处理，不做唤醒上传


def rms_of(pcm: bytes) -> float:
    if not pcm:
        return 0.0
    count = len(pcm) // 2
    if count == 0:
        return 0.0
    total = 0
    for value in struct.unpack("<%dh" % count, pcm[:count * 2]):
        total += value * value
    return math.sqrt(total / count)


def is_silent(pcm: bytes, threshold: float = SILENT_RMS) -> bool:
    """静音判定：唤醒检测只处理有能量的片段，静音一律不上传。"""
    return rms_of(pcm) < threshold


def wav_from_pcm(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buf.getvalue()


def wav_duration(data: bytes) -> float:
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            rate = handle.getframerate() or SAMPLE_RATE
            return handle.getnframes() / float(rate)
    except Exception:  # noqa: BLE001
        return 0.0


def list_input_devices() -> list[dict]:
    """列出系统音频输入端点，供自动探测与「麦克风自检」共用。"""
    if sd is None:
        return []
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:  # noqa: BLE001
        return []
    result: list[dict] = []
    for index, dev in enumerate(devices):
        try:
            channels = int(dev.get("max_input_channels", 0) or 0)
        except (TypeError, ValueError):
            channels = 0
        if channels <= 0:
            continue
        api = ""
        try:
            if dev.get("hostapi", 0) < len(hostapis):
                api = str(hostapis[dev["hostapi"]]["name"])
        except Exception:  # noqa: BLE001
            api = ""
        try:
            rate = int(dev.get("default_samplerate") or SAMPLE_RATE)
        except (TypeError, ValueError):
            rate = SAMPLE_RATE
        result.append({"index": index, "name": str(dev.get("name", "")),
                       "api": api, "channels": channels, "rate": rate})
    return result


def _device_name(index) -> str:
    if index is None:
        return "系统默认输入"
    try:
        return str(sd.query_devices(index).get("name", "")) or f"设备 {index}"
    except Exception:  # noqa: BLE001
        return f"设备 {index}"


def _first_channel(pcm: bytes, channels: int) -> bytes:
    """多声道数据只取第 0 声道，后续 RMS / 识别才按单声道处理。"""
    if channels <= 1:
        return pcm
    step = 2 * channels
    return b"".join(pcm[i:i + 2] for i in range(0, len(pcm) - 1, step))


def desktop_locked() -> bool:
    """当前会话是否被锁屏 / 处于安全桌面（登录界面、UAC）。

    锁屏时占着麦克风既没有意义，又会让音频驱动长期处于工作状态；
    常驻唤醒监听据此主动让路，解锁后再重新打开设备。
    """
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.OpenInputDesktop.restype = ctypes.c_void_p
        user32.OpenInputDesktop.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        user32.CloseDesktop.argtypes = [ctypes.c_void_p]
        handle = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
        if not handle:
            return True
        user32.CloseDesktop(handle)
        return False
    except Exception:  # noqa: BLE001 - 判定失败时按“未锁屏”处理，别误伤唤醒
        return False


def open_stream(callback, index, rate: int, channels: int, wait: float,
                stop_event: Optional[threading.Event] = None):
    """打开单个候选端点并 start()，拿到首帧数据即返回 (成功, stream, 说明)。

    sounddevice 的流创建后不会自动开始，必须显式 start()，否则只会
    「打开成功但永远没有数据」——这正是 v1.6.1 语音全废的根因。
    """
    if sd is None:
        return False, None, "未安装 sounddevice"
    stop_event = stop_event or threading.Event()
    name = _device_name(index)
    tag = f"{name} @{int(rate)}Hz/{channels}ch"
    try:
        sd.check_input_settings(device=index, samplerate=rate,
                                channels=channels, dtype="int16")
    except Exception as exc:  # noqa: BLE001
        return False, None, f"{tag}：端点不支持（{str(exc)[:60]}）"
    first = threading.Event()

    def cb(indata, frames, time_info, status):  # noqa: ANN001
        try:
            callback(_first_channel(bytes(indata), channels))
        finally:
            first.set()

    stream = None
    try:
        stream = sd.RawInputStream(samplerate=rate, blocksize=BLOCK, channels=channels,
                                   dtype="int16", callback=cb,
                                   **({"device": index} if index is not None else {}))
        if not getattr(stream, "active", False):
            stream.start()
        deadline = time.time() + max(0.05, wait)
        while time.time() < deadline:
            if stop_event.is_set():
                break
            if first.wait(min(0.05, max(0.01, deadline - time.time()))):
                return True, stream, tag
        try:
            stream.close()
        except Exception:  # noqa: BLE001
            pass
        return False, None, f"{tag}：能打开但没有音频数据"
    except Exception as exc:  # noqa: BLE001
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass
        return False, None, f"{tag}：{str(exc)[:70]}"


def _input_candidates(preferred=None):
    """按命中概率排序生成 (设备索引, 采样率, 声道) 候选。

    顺序：指定设备 → 系统默认输入 → MME → DirectSound → WASAPI/WDM-KS。
    同一设备按「设备默认采样率 / 16k / 48k / 44.1k」依次尝试；
    WASAPI 共享模式要求原生声道数，故单声道失败后补一次原生声道。
    """
    devices = list_input_devices()
    if not devices:
        return [(None, SAMPLE_RATE, 1)]

    default_in = None
    try:
        default_in = sd.default.device[0]
    except Exception:  # noqa: BLE001
        default_in = None
    if not isinstance(default_in, int) or default_in < 0:
        try:
            default_in = sd.query_hostapis(sd.default.hostapi)["default_input_device"]
        except Exception:  # noqa: BLE001
            default_in = None

    def rank(dev: dict) -> int:
        if preferred is not None and dev["index"] == preferred:
            return 0
        if dev["index"] == default_in:
            return 1
        if "MME" in dev["api"]:
            return 2
        if "DirectSound" in dev["api"]:
            return 3
        if "WASAPI" in dev["api"]:
            return 4
        return 5

    seen: set = set()
    ordered: list[tuple] = []
    for dev in sorted(devices, key=lambda d: (rank(d), d["index"])):
        rates: list[int] = []
        for rate in (dev["rate"], SAMPLE_RATE, 48000, 44100):
            if 8000 <= rate <= 192000 and rate not in rates:
                rates.append(int(rate))
        chans = [1]
        if dev["channels"] > 1 and ("WASAPI" in dev["api"] or "WDM-KS" in dev["api"]):
            chans.append(dev["channels"])
        for rate in rates:
            for ch in chans:
                key = (dev["index"], rate, ch)
                if key in seen:
                    continue
                seen.add(key)
                ordered.append(key)
    # 不指定设备（PortAudio 默认端点）兜底
    for rate in (SAMPLE_RATE, 48000, 44100):
        key = (None, rate, 1)
        if key not in seen:
            seen.add(key)
            ordered.append(key)
    return ordered


class Recorder:
    """录音器：callback + 队列模式，彻底避免阻塞 read() 导致的界面卡死。"""

    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._active = False
        self._result: Optional[bytes] = None
        self._error: str = ""
        self._level_cb: Optional[Callable[[float], None]] = None
        self._stream = None
        self._epoch = 0
        self._device = None
        self._open_timeout = DEFAULT_OPEN_TIMEOUT
        self.last_diagnostic: str = ""
        self.active_label: str = ""

    @property
    def available(self) -> bool:
        return sd is not None

    @property
    def active(self) -> bool:
        return self._active

    def set_level_callback(self, callback: Optional[Callable[[float], None]]) -> None:
        self._level_cb = callback

    def _try_stream(self, index, rate, channels, callback, wait: float):
        """打开单个候选端点，拿到首帧即成功。返回 (成功, stream, 说明)。"""
        return open_stream(callback, index, rate, channels, wait, self._stop)

    def open(self, callback, device=None, open_timeout: float = DEFAULT_OPEN_TIMEOUT):
        """逐个探测候选端点，返回首个真正送出音频的 (stream, rate, index)。"""
        if sd is None:
            raise RuntimeError("未安装 sounddevice，无法使用麦克风")
        self._device = device
        self._open_timeout = open_timeout
        self.active_label = ""
        deadline = time.time() + max(1.0, open_timeout)
        errors: list[str] = []
        attempts = 0
        for index, rate, channels in _input_candidates(device):
            if self._stop.is_set():
                break
            remaining = deadline - time.time()
            if remaining <= 0.1 or attempts >= 16:
                break
            attempts += 1
            ok, stream, detail = self._try_stream(
                index, rate, channels, callback, min(ATTEMPT_TIMEOUT, remaining))
            if ok:
                self.active_label = detail
                self.last_diagnostic = ""
                return stream, rate, index
            errors.append(detail)
        if self._stop.is_set():
            raise RuntimeError("录音已取消")
        raise RuntimeError(self._failure_message(errors))

    def _failure_message(self, errors: list[str]) -> str:
        """状态栏放一句话，完整清单存进 last_diagnostic 供聊天区展示。"""
        devices = list_input_devices()
        details = "；".join(errors[:4]) if errors else "所有候选端点均无法打开"
        self.last_diagnostic = (
            "麦克风诊断\n"
            f"· 系统输入设备 {len(devices)} 个："
            + ("、".join(f"{d['index']}. {d['name']}（{d['api']}，{d['channels']}ch，"
                         f"{d['rate']}Hz）" for d in devices) or "无") + "\n"
            + f"· 已尝试 {len(errors)} 个端点：{details}\n"
            "· 排查建议：① Windows 设置 → 隐私和安全性 → 麦克风，打开「允许桌面应用访问麦克风」；"
            "② 蓝牙耳机先在系统里连好并设为默认输入；③ 打开「设置 → 麦克风自检」手动选定可用设备后重试。")
        if not devices:
            return "未检测到麦克风：系统里没有任何音频输入设备，请接入麦克风或耳机后重试"
        return (f"没有可用的麦克风输入（{len(devices)} 个输入端点都未成功）"
                f"：{errors[0] if errors else ''}；详见聊天区诊断")

    def start(self, on_done: Callable[[Optional[bytes], str], None],
              max_seconds: float = 15.0, silence_ms: int = 800,
              min_seconds: float = 0.4, auto_stop: bool = True,
              sensitivity: float = 1.0, device=None,
              open_timeout: float = DEFAULT_OPEN_TIMEOUT) -> bool:
        if self._active:
            return False
        if sd is None:
            on_done(None, "未安装 sounddevice，无法使用麦克风")
            return False
        self._stop.clear()
        self._result = None
        self._error = ""
        self._active = True
        epoch = self._epoch

        def worker() -> None:
            frames: list[bytes] = []
            noise_samples: list[float] = []
            speech_started = False
            silence_blocks = 0
            silence_limit = max(1, int(silence_ms / 50))
            started_at = time.time()
            stream = None
            sample_rate = SAMPLE_RATE
            audio_queue: "queue.Queue[bytes]" = queue.Queue()

            def collect(pcm: bytes) -> None:
                audio_queue.put(pcm)

            try:
                stream, sample_rate, _index = self.open(collect, device, open_timeout)
                self._stream = stream
                last_data_at = time.time()
                # 流已在 open() 内 start()，这里只消费队列，结束后统一 abort
                while not self._stop.is_set():
                    try:
                        pcm = audio_queue.get(timeout=0.1)
                    except queue.Empty:
                        # 设备长时间不送数据：主动退出，绝不无限等待
                        if time.time() - last_data_at > 2.0:
                            self._error = "麦克风已停止传输数据，请检查蓝牙耳机或换用其他麦克风"
                            break
                        continue
                    last_data_at = time.time()
                    frames.append(pcm)
                    level = rms_of(pcm)
                    elapsed = time.time() - started_at
                    if len(noise_samples) < 8:
                        noise_samples.append(level)
                        dynamic_threshold = 600.0
                    else:
                        baseline = sum(noise_samples) / len(noise_samples)
                        dynamic_threshold = max(320.0, baseline * 3.2) / max(0.4, sensitivity)
                    if self._level_cb:
                        try:
                            self._level_cb(min(1.0, level / 4000.0))
                        except Exception:  # noqa: BLE001
                            pass
                    if not speech_started:
                        if level > dynamic_threshold and elapsed > 0.15:
                            speech_started = True
                    else:
                        if level < dynamic_threshold * 0.6:
                            silence_blocks += 1
                        else:
                            silence_blocks = 0
                    if auto_stop and speech_started and silence_blocks >= silence_limit \
                            and elapsed >= min_seconds:
                        break
                    if elapsed >= max_seconds:
                        break
            except Exception as exc:  # noqa: BLE001
                if not self._stop.is_set():
                    self._error = f"录音失败：{exc}"
            finally:
                self._stream = None
                self._active = False
                if stream is not None:
                    try:
                        stream.abort()
                    except Exception:  # noqa: BLE001
                        pass
                pcm = b"".join(frames)
                duration = len(pcm) / 2 / sample_rate
                if epoch != self._epoch:
                    return
                if self._error:
                    on_done(None, self._error)
                elif duration < 0.25 and self._stop.is_set():
                    on_done(None, "录音已停止（未捕获到音频）")
                elif duration < 0.25:
                    on_done(None, "录音时间太短，请再试一次")
                elif not speech_started and auto_stop and not self._stop.is_set():
                    on_done(None, "没有检测到说话声，请靠近麦克风再说一次")
                else:
                    on_done(wav_from_pcm(pcm, sample_rate), "")

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        """立即打断并置停止标记，确保回调能回到界面线程。"""
        self._stop.set()
        stream = self._stream
        if stream is not None:
            try:
                stream.abort()
            except Exception:  # noqa: BLE001
                pass

    def cancel(self) -> None:
        """作废当前会话：即使底层线程卡住，也不让它回调覆盖新状态。"""
        self._epoch += 1
        self.stop()


class WakeListener:
    """常驻唤醒采样：整机只打开一次麦克风，按固定时长连续切块交给上层。

    旧做法每轮唤醒检测都 open/close 一次设备（3 秒一次，约 1200 次/小时），
    高频开关会让内核态音频驱动长期处于过渡态，是「整机假死但无蓝屏」的
    可疑诱因。这里改成一次打开、持续切块；锁屏或设备被系统挂起时自动让路，
    恢复后再重新打开。
    """

    SUSPEND_AFTER = 20.0  # 连续这么久收不到帧，视为设备被待机挂起
    LOCK_POLL = 2.0  # 锁屏轮询间隔（秒）
    MAX_BUFFER = 6 * 48_000 * 2  # 回调阻塞时最多缓存 6 秒音频，绝不无限增长

    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._running = False
        self._stream = None
        self._buffer = bytearray()
        self._lock = threading.Lock()
        self._paused_for_lock = False
        self._paused_for_error = False
        self._opens = 0
        self.last_diagnostic: str = ""
        self.active_label: str = ""

    @property
    def available(self) -> bool:
        return sd is not None

    @property
    def active(self) -> bool:
        return self._running

    @property
    def opens(self) -> int:
        """累计打开麦克风的次数：常驻模式下应长期保持为 1 级别。"""
        return self._opens

    def start(self, on_chunk, chunk_seconds: float = 3.0, device=None,
              open_timeout: float = DEFAULT_OPEN_TIMEOUT,
              on_state: Optional[Callable[[bool, str], None]] = None) -> bool:
        if self._running or sd is None:
            return False
        self._stop = threading.Event()
        with self._lock:
            self._buffer = bytearray()
        self._paused_for_lock = False
        self._paused_for_error = False
        self._running = True
        self._thread = threading.Thread(
            target=self._run,
            args=(on_chunk, chunk_seconds, device, open_timeout, on_state),
            daemon=True)
        self._thread.start()
        return True

    def stop(self, timeout: float = 3.0) -> None:
        """停止监听并释放麦克风；手动录音前必须先调用。"""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        self._running = False
        self._thread = None
        self._close_stream()

    # ------------------------------------------------------------------
    def _notify(self, on_state, paused: bool, message: str) -> None:
        if on_state is None:
            return
        try:
            on_state(paused, message)
        except Exception:  # noqa: BLE001 - 界面回调异常不能影响采样线程
            pass

    def _push(self, pcm: bytes) -> None:
        """PortAudio 回调：只做入队，绝不阻塞音频线程。"""
        with self._lock:
            overflow = len(self._buffer) + len(pcm) - self.MAX_BUFFER
            if overflow > 0:
                del self._buffer[:overflow]
            self._buffer += pcm

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        for method in ("abort", "close"):
            try:
                getattr(stream, method)()
            except Exception:  # noqa: BLE001
                pass

    def _run(self, on_chunk, chunk_seconds, device, open_timeout, on_state) -> None:
        stop = self._stop
        while not stop.is_set():
            if desktop_locked():
                if not self._paused_for_lock:
                    self._paused_for_lock = True
                    self._notify(on_state, True, "锁屏中，唤醒监听已暂停")
                stop.wait(self.LOCK_POLL)
                continue
            if self._paused_for_lock:
                self._paused_for_lock = False
                self._notify(on_state, False, "")
            try:
                _stream, rate, _channels = self._open(device, open_timeout)
                self._opens += 1
                self._paused_for_error = False
                self._consume(rate, chunk_seconds, on_chunk)
            except Exception as exc:  # noqa: BLE001 - 设备异常不能结束整个监听
                self.last_diagnostic = str(exc)
                if not stop.is_set() and not self._paused_for_error:
                    self._paused_for_error = True
                    self._notify(on_state, True, f"唤醒监听暂停：{exc}")
            finally:
                self._close_stream()
            if not stop.is_set():
                stop.wait(1.0)

    def _open(self, device, open_timeout: float):
        errors: list[str] = []
        deadline = time.time() + max(1.0, open_timeout)
        attempts = 0
        for index, rate, channels in _input_candidates(device):
            if self._stop.is_set() or time.time() >= deadline - 0.1 or attempts >= 12:
                break
            attempts += 1
            ok, stream, detail = open_stream(
                self._push, index, rate, channels,
                min(ATTEMPT_TIMEOUT, deadline - time.time()), self._stop)
            if ok:
                self._stream = stream
                self.active_label = detail
                self.last_diagnostic = ""
                return stream, rate, channels
            errors.append(detail)
        raise RuntimeError("没有可用的麦克风：" + ("；".join(errors[:3]) or "所有端点都失败"))

    def _consume(self, rate: int, chunk_seconds: float, on_chunk) -> None:
        chunk_bytes = max(2, int(chunk_seconds * rate)) * 2
        pending = bytearray()
        last_data = time.time()
        ticks = 0
        while not self._stop.is_set():
            self._stop.wait(0.05)
            with self._lock:
                if self._buffer:
                    pending += self._buffer
                    del self._buffer[:]
            if pending:
                last_data = time.time()
            elif time.time() - last_data > self.SUSPEND_AFTER:
                # 待机 / 设备被挂起：主动释放，等系统恢复后由外层重新打开
                self.last_diagnostic = "麦克风长时间没有数据（系统待机或设备被挂起）"
                return
            while len(pending) >= chunk_bytes:
                chunk = bytes(pending[:chunk_bytes])
                del pending[:chunk_bytes]
                try:
                    on_chunk(chunk, rate)
                except Exception:  # noqa: BLE001
                    pass
                if self._stop.is_set():
                    return
            if len(pending) > chunk_bytes * 3:
                del pending[:len(pending) - chunk_bytes]
            ticks += 1
            if ticks % 20 == 0 and desktop_locked():
                return


# --------------------------------------------------------------------------
# 播放（Windows MCI，支持 wav / mp3，可停止与调音量）
# --------------------------------------------------------------------------

class EnergyGate:
    """自适应能量门控：只有明显高出环境底噪的片段才值得上传唤醒检测。

    固定阈值在真实房间里没用——麦克风阵列 + AGC 的底噪常年在 150~350，
    比“静音阈值”高得多，于是每 3 秒仍然上传一次。这里按底噪自适应抬高门槛：
    稳态噪声被挡掉，突然出现的说话声（通常是底噪的数倍）才放行。
    """

    MIN_RMS = 120.0  # 绝对下限：再低就是纯静音
    RATIO = 1.8  # 相对底噪的倍数
    SPEECH_RMS = 360.0  # 首块没有底噪基准时的保底判断
    BASELINE_CAP = 400.0  # 首块若是喊话，不拿它当底噪

    def __init__(self) -> None:
        self._floor = 0.0

    @property
    def floor(self) -> float:
        return self._floor

    def accept(self, pcm: bytes) -> bool:
        level = rms_of(pcm)
        floor = self._floor
        if floor <= 0.0:
            # 第一块做基准：安静房间按实测，很响时按保守值起步，避免一次喊话把门槛锁死
            self._floor = min(max(level, self.MIN_RMS * 2), self.BASELINE_CAP)
            return level >= max(self.SPEECH_RMS, self.MIN_RMS * 3)
        threshold = max(self.MIN_RMS, floor * self.RATIO)
        accepted = level >= threshold
        if accepted:
            # 慢抬：连续说话不会把门槛迅速抬上去
            self._floor = floor + 0.02 * (level - floor)
        else:
            # 快降：安静下来底噪立刻回落
            self._floor = 0.85 * floor + 0.15 * level
        return accepted


def apply_gain_pcm16(pcm: bytes, gain: float) -> bytes:
    """按音量线性缩放 16bit PCM（原地换值）。TTS 片段几秒，纯 Python 循环足够快。"""
    if gain >= 0.999 or not pcm:
        return pcm
    if len(pcm) % 2:
        pcm = pcm[:-1]
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    for index, value in enumerate(samples):
        samples[index] = int(value * gain)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def parse_wav_pcm16(data: bytes) -> Optional[tuple[bytes, int, int, int]]:
    """拆 WAV 头，返回 (PCM, 采样率, 声道数, 位宽字节)；不是 WAV 返回 None。"""
    if len(data) < 44 or data[:4] != b"RIFF":
        return None
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            return (handle.readframes(handle.getnframes()), handle.getframerate(),
                    handle.getnchannels(), handle.getsampwidth())
    except Exception:  # noqa: BLE001
        return None


def pcm16_wav(pcm: bytes, rate: int, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def _decode_to_wav(data: bytes, media_type: str, volume: int) -> Optional[bytes]:
    """把播放数据统一成 16bit WAV（已按音量增益处理），解不了返回 None。

    MP3 用 miniaudio 在进程内解码，**不走 MCI 的 mpegvideo**：那条路是 DirectShow，
    会拉起系统里装的 LAV Audio Decoder 等滤镜，每播一次就在系统状态栏留一个
    LAV 图标。解码后统一交给 winmm 的 waveaudio 设备播，与第三方滤镜无关。
    """
    gain = max(0.0, min(100.0, float(volume))) / 100.0
    parsed = parse_wav_pcm16(data)
    if parsed is not None:
        pcm, rate, channels, width = parsed
        if width != 2:
            return None  # 非 16bit（极少见）：原样播，不做软件增益
        return pcm16_wav(apply_gain_pcm16(pcm, gain), rate, channels)
    if data[:4] == b"RIFF" or miniaudio is None:
        return None
    decoded = miniaudio.decode(
        data,
        output_format=miniaudio.SampleFormat.SIGNED16,
        nchannels=1,
        sample_rate=44100,
    )  # 输出统一 44.1kHz 单声道，任何声卡都放得了
    pcm = decoded.samples.tobytes()
    return pcm16_wav(apply_gain_pcm16(pcm, gain), int(decoded.sample_rate),
                     int(decoded.nchannels))


class AudioPlayer:
    _ALIAS = "dxa_audio"

    def __init__(self) -> None:
        self._winmm = None
        self._temp_files: list[str] = []
        self._lock = threading.Lock()
        self._opened = False
        if os.name == "nt":
            try:
                self._winmm = ctypes.windll.winmm
            except Exception:  # noqa: BLE001
                self._winmm = None

    def _mci(self, command: str) -> str:
        if not self._winmm:
            return ""
        buffer = ctypes.create_unicode_buffer(512)
        code = self._winmm.mciSendStringW(command, buffer, 511, None)
        if code != 0:
            error = ctypes.create_unicode_buffer(512)
            self._winmm.mciGetErrorStringW(code, error, 511)
            return error.value or f"mci error {code}"
        return ""

    def _write_temp(self, data: bytes, suffix: str) -> str:
        handle, path = tempfile.mkstemp(prefix="dxa-play-", suffix=suffix)
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        self._temp_files.append(path)
        # 播放结束即回收；MCI 仍占用当前文件，超出上限的旧文件可直接删除。
        while len(self._temp_files) > 3:
            old = self._temp_files.pop(0)
            try:
                os.remove(old)
            except OSError:  # noqa: BLE001
                pass
        return path

    def play(self, data: bytes, media_type: str = "audio/wav", volume: int = 70) -> bool:
        if not data:
            return False
        try:
            decoded = _decode_to_wav(data, media_type, volume)
        except Exception:  # noqa: BLE001 - 解码失败不致命，退回原样播
            decoded = None
        if decoded is not None:
            payload, suffix, legacy = decoded, ".wav", False
        else:
            # 兜底路径：非 16bit WAV 或源码环境没装 miniaudio（此时 MP3 仍走 mpegvideo）
            payload = data
            legacy = ("mpeg" in media_type or "mp3" in media_type) and data[:4] != b"RIFF"
            suffix = ".mp3" if legacy else ".wav"
        if self._winmm:
            try:
                path = self._write_temp(payload, suffix)
                with self._lock:
                    self.stop()
                    if legacy:
                        # 只在“没解码能力”的老路径上才会走到这里
                        error = self._mci(f'open "{path}" type mpegvideo alias {self._ALIAS}')
                        if not error:
                            self._mci(
                                f"setaudio {self._ALIAS} volume to "
                                f"{max(0, min(100, volume)) * 10}")
                    else:
                        error = self._mci(f'open "{path}" type waveaudio alias {self._ALIAS}')
                    if error:
                        return self._fallback(payload)
                    self._opened = True
                    self._mci(f"play {self._ALIAS}")
                return True
            except Exception:  # noqa: BLE001
                return self._fallback(payload)
        return self._fallback(payload)

    def _fallback(self, data: bytes) -> bool:
        if winsound is None:
            return False
        try:
            winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC)
            return True
        except Exception:  # noqa: BLE001
            return False

    def stop(self) -> None:
        if self._winmm and self._opened:
            self._mci(f"stop {self._ALIAS}")
            self._mci(f"close {self._ALIAS}")
            self._opened = False
        if winsound is not None:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:  # noqa: BLE001
                pass

    def position(self) -> int:
        if not (self._winmm and self._opened):
            return 0
        buffer = ctypes.create_unicode_buffer(64)
        if self._winmm.mciSendStringW(f"status {self._ALIAS} position", buffer, 63, None) == 0:
            try:
                return int(buffer.value)
            except ValueError:
                return 0
        return 0

    def length(self) -> int:
        if not (self._winmm and self._opened):
            return 0
        buffer = ctypes.create_unicode_buffer(64)
        if self._winmm.mciSendStringW(f"status {self._ALIAS} length", buffer, 63, None) == 0:
            try:
                return int(buffer.value)
            except ValueError:
                return 0
        return 0

    def cleanup(self) -> None:
        self.stop()
        for path in self._temp_files:
            try:
                os.remove(path)
            except OSError:
                pass
        self._temp_files.clear()


# --------------------------------------------------------------------------
# 声纹特征（Goertzel 频带能量，轻量且无需第三方库）
# --------------------------------------------------------------------------

BANDS = (200, 320, 500, 800, 1250, 1900, 2800)


def _goertzel(pcm: bytes, freq: float, sample_rate: int = SAMPLE_RATE) -> float:
    count = len(pcm) // 2
    if count < 64:
        return 0.0
    samples = struct.unpack("<%dh" % count, pcm[:count * 2])
    step = max(1, count // 8000)  # 控制计算量
    samples = samples[::step]
    n = len(samples)
    k = int(0.5 + (n * freq) / sample_rate)
    omega = (2.0 * math.pi * k) / n
    coeff = 2.0 * math.cos(omega)
    s0 = s1 = s2 = 0.0
    for value in samples:
        s0 = value + coeff * s1 - s2
        s2, s1 = s1, s0
    power = s1 * s1 + s2 * s2 - coeff * s1 * s2
    return max(0.0, power)


def voiceprint_vector(wav_bytes: bytes) -> list[float]:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as handle:
            pcm = handle.readframes(handle.getnframes())
            rate = handle.getframerate() or SAMPLE_RATE
    except Exception:  # noqa: BLE001
        return []
    energies = [_goertzel(pcm, freq, rate) for freq in BANDS]
    total = sum(energies) or 1.0
    return [round(value / total, 5) for value in energies]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1e-9
    nb = math.sqrt(sum(y * y for y in b)) or 1e-9
    return dot / (na * nb)
