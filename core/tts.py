"""语音合成：默认 Edge 免费语音（音质接近真人在线），断网时回落 Windows SAPI。

两者产出格式不同（mp3 / wav），所以返回 (数据, MIME)，由播放端按第一个字节判断怎么播。
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


class TTSError(RuntimeError):
    pass


class Speaker:
    def __init__(self, engine: str = "edge", voice: str = "zh-CN-XiaoxiaoNeural",
                 rate: str = "+0%"):
        self.engine = (engine or "edge").lower()
        self.voice = voice or "zh-CN-XiaoxiaoNeural"
        self.rate = rate
        self._lock = threading.Lock()
        self.last_engine = ""

    @property
    def available(self) -> bool:
        if self.engine == "sapi":
            return sys.platform == "win32"
        return True  # edge 走网络，失败会自动回落

    # ------------------------------------------------------------------
    def synthesize(self, text: str) -> tuple[bytes, str]:
        """返回 (音频字节, MIME)。优先所选引擎，失败后自动换另一个。"""
        clean = (text or "").strip()
        if not clean:
            raise TTSError("没有要播报的文字")
        clean = clean[:400]
        order = ["edge", "sapi"] if self.engine != "sapi" else ["sapi", "edge"]
        errors: list[str] = []
        for engine in order:
            try:
                data = self._edge(clean) if engine == "edge" else self._sapi(clean)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{engine}: {str(exc)[:80]}")
                continue
            if data:
                self.last_engine = engine
                return data, ("audio/mpeg" if engine == "edge" else "audio/wav")
        raise TTSError("语音合成失败：" + "；".join(errors))

    # ------------------------------------------------------------------
    def _edge(self, text: str) -> bytes:
        try:
            import edge_tts
        except ImportError as exc:
            raise TTSError("未安装 edge-tts") from exc
        path = tempfile.mktemp(suffix=".mp3")
        try:
            async def run() -> None:
                communicate = edge_tts.Communicate(text, self.voice, rate=self.rate)
                await communicate.save(path)

            try:
                asyncio.get_running_loop()
            except RuntimeError:
                asyncio.run(run())
            else:  # 已经在事件循环里（极少见）：另开线程跑
                thread = threading.Thread(target=lambda: asyncio.run(run()), daemon=True)
                thread.start()
                thread.join(30)
            if not os.path.exists(path) or os.path.getsize(path) < 512:
                raise TTSError("Edge 语音没有返回音频")
            return Path(path).read_bytes()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _sapi(self, text: str) -> bytes:
        if sys.platform != "win32":
            raise TTSError("SAPI 仅支持 Windows")
        powershell = shutil.which("powershell") or shutil.which("pwsh")
        if not powershell:
            raise TTSError("找不到 PowerShell，无法调用系统语音")
        workdir = tempfile.mkdtemp(prefix="dxa-tts-")
        script_path = os.path.join(workdir, "speak.ps1")
        text_path = os.path.join(workdir, "text.txt")
        out_path = os.path.join(workdir, "out.wav")
        Path(text_path).write_text(text, encoding="utf-8")
        Path(script_path).write_text(
            "$ErrorActionPreference='Stop'\n"
            "Add-Type -AssemblyName System.Speech\n"
            "$t = Get-Content -Raw -Encoding UTF8 $args[0]\n"
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
            "$s.Rate = 1\n"
            f"$s.SetOutputToWaveFile($args[1])\n"
            "$s.Speak($t)\n"
            "$s.Dispose()\n",
            encoding="utf-8-sig")
        try:
            result = subprocess.run(
                [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", script_path, text_path, out_path],
                capture_output=True, timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode != 0 or not os.path.exists(out_path):
                detail = (result.stderr or b"").decode("utf-8", "replace")[:160]
                raise TTSError(f"SAPI 合成失败：{detail or '没有输出文件'}")
            return Path(out_path).read_bytes()
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
