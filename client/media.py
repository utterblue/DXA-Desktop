"""本地媒体播放：扫描音乐目录、播放控制与进度轮询。"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from audio import AudioPlayer


class MediaPlayer:
    def __init__(self, volume: int = 60, on_change: Optional[Callable[[dict], None]] = None) -> None:
        self.player = AudioPlayer()
        self.volume = max(0, min(100, int(volume)))
        self.playlist: list[str] = []
        self.index = -1
        self.playing = False
        self.on_change = on_change
        self._monitor: Optional[threading.Thread] = None
        self._monitor_stop = threading.Event()
        self._paused_at = 0

    # ---------- 列表 ----------
    def load_directory(self, directory: str) -> list[str]:
        base = Path(directory)
        if not base.exists():
            self.playlist = []
            return []
        files = sorted(
            str(p) for p in base.iterdir()
            if p.is_file() and p.suffix.lower() in (".wav", ".mp3", ".m4a", ".wma")
        )
        self.playlist = files
        if self.index >= len(files):
            self.index = -1
        self._notify()
        return files

    @property
    def track(self) -> str:
        if 0 <= self.index < len(self.playlist):
            return os.path.basename(self.playlist[self.index])
        return ""

    def _notify(self) -> None:
        if self.on_change:
            try:
                self.on_change(self.state())
            except Exception:  # noqa: BLE001
                pass

    def state(self) -> dict:
        return {
            "playing": self.playing, "volume": self.volume,
            "track": self.track, "playlist": [os.path.basename(p) for p in self.playlist],
            "index": self.index, "position": self.player.position(),
            "length": self.player.length(),
        }

    # ---------- 播放 ----------
    def play_index(self, index: int) -> bool:
        if not (0 <= index < len(self.playlist)):
            self.playing = False
            self._notify()
            return False
        path = self.playlist[index]
        try:
            data = Path(path).read_bytes()
        except OSError:
            return False
        media_type = "audio/mpeg" if path.lower().endswith(".mp3") else "audio/wav"
        ok = self.player.play(data, media_type, self.volume)
        self.index = index
        self.playing = ok
        if ok:
            self._start_monitor()
        self._notify()
        return ok

    def play(self) -> bool:
        if self.index < 0 and self.playlist:
            return self.play_index(0)
        return self.play_index(self.index)

    def pause(self) -> None:
        self.player.stop()
        self.playing = False
        self._notify()

    def toggle(self) -> bool:
        if self.playing:
            self.pause()
            return False
        return self.play()

    def next(self) -> bool:
        if not self.playlist:
            return False
        return self.play_index((self.index + 1) % len(self.playlist))

    def prev(self) -> bool:
        if not self.playlist:
            return False
        return self.play_index((self.index - 1) % len(self.playlist))

    def set_volume(self, value: int) -> int:
        self.volume = max(0, min(100, int(value)))
        if self.playing and self.index >= 0:
            self.play_index(self.index)
        else:
            self._notify()
        return self.volume

    def stop(self) -> None:
        self._monitor_stop.set()
        self.player.stop()
        self.playing = False
        self._notify()

    def _start_monitor(self) -> None:
        if self._monitor and self._monitor.is_alive():
            return
        self._monitor_stop.clear()

        def worker() -> None:
            while not self._monitor_stop.is_set():
                time.sleep(0.6)
                if not self.playing:
                    continue
                length = self.player.length()
                position = self.player.position()
                if length > 0 and position >= max(0, length - 250):
                    self.next()
                    break
        self._monitor = threading.Thread(target=worker, daemon=True)
        self._monitor.start()
