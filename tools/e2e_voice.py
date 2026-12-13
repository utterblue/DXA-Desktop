"""语音全链路实测：一句话进 → 识别 → 大模型 → 合成语音出。

不需要 Ollama。脚本在本地起一个**假的 OpenAI 兼容服务**（只回固定一句话），
这样验证的是我们自己的链路（录音/识别/编排/播报/落库），而不是模型质量。
真机换真模型时，只要设置里的地址能返回 /v1/chat/completions，这条链路就是同一段代码。

用法：
    python tools/e2e_voice.py                 # 默认问一句需要模型回答的话
    python tools/e2e_voice.py --text "介绍下杭州"
    python tools/e2e_voice.py --keep          # 保留临时配置与音频，便于排查
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
for _path in (BASE_DIR, BASE_DIR / "client"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

MOCK_ANSWER = "天空是蓝的，因为空气把阳光里的蓝光散射得比红光多，你抬头看到的就是这些散射光。"


class _MockHandler(BaseHTTPRequestHandler):
    """只实现三个接口，够 LLMClient 与 OnlineRecognizer 用。"""

    def _send(self, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的约定
        if self.path.rstrip("/").endswith("/models"):
            self._send({"object": "list", "data": [{"id": "mock-echo", "object": "model"}]})
            return
        self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        path = self.path.rstrip("/")

        # 在线语音识别：校验 multipart 里确实带了 WAV 与 model 字段
        if path.endswith("/audio/transcriptions"):
            if self.headers.get("Content-Type", "").split(";")[0] != "multipart/form-data":
                self.send_error(400, "not multipart")
                return
            self.server.seen_asr.append(raw)  # type: ignore[attr-defined]
            self._send({"text": self.server.transcript})  # type: ignore[attr-defined]
            return

        if not path.endswith("/chat/completions"):
            self.send_error(404)
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self.send_error(400)
            return
        # 把请求原样记下来，便于断言"我们确实把问题发过去了"
        self.server.seen.append(payload)  # type: ignore[attr-defined]
        self._send({
            "id": "mock-1",
            "object": "chat.completion",
            "model": payload.get("model", "mock-echo"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": MOCK_ANSWER}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
        })

    def log_message(self, *args, **kwargs) -> None:  # 别把访问日志打到终端
        pass


def start_mock(transcript: str = "") -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    server.seen = []  # type: ignore[attr-defined]
    server.seen_asr = []  # type: ignore[attr-defined]
    server.transcript = transcript  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    return server, f"http://127.0.0.1:{port}/v1"


def _probe_port(host: str, port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(1.0)
        return sock.connect_ex((host, port)) == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="DXA 语音全链路实测")
    parser.add_argument("--text", default="为什么天空是蓝色的", help="要念给麦克风的那句话")
    parser.add_argument("--asr", choices=["local", "online"], default="local",
                        help="local=本地 faster-whisper（需已安装）；online=假在线识别接口")
    parser.add_argument("--keep", action="store_true", help="保留临时目录")
    args = parser.parse_args()

    from core.db import Store
    from core.settings import Settings
    from core.tts import Speaker

    import local_api

    server, base = start_mock(transcript=args.text)
    assert _probe_port("127.0.0.1", server.server_address[1]), "假模型服务没起来"
    print(f"假模型服务：{base}（只回固定内容，用于验证链路）")
    print(f"待测语句：{args.text}｜识别方式：{args.asr}\n")

    workdir = Path(tempfile.mkdtemp(prefix="dxa-e2e-"))
    settings = Settings(workdir / "settings.json")
    settings.update(llm_base=base, llm_model="mock-echo", llm_timeout=20,
                    asr_language="zh", tts_engine="sapi",
                    asr_engine=args.asr, asr_base=base, asr_model="whisper-1")
    store = Store(workdir / "dxa.db")
    api = local_api.LocalApi(settings, store)

    results: list[tuple[str, bool, str]] = []

    def step(name: str, func):
        started = time.perf_counter()
        try:
            detail = func()
        except Exception as exc:  # noqa: BLE001 - 实测脚本要一次跑完所有项
            cost = time.perf_counter() - started
            results.append((name, False, f"{type(exc).__name__}: {exc}"))
            print(f"[失败] {name}：{type(exc).__name__}: {exc}（{cost:.1f}s）")
            return None
        cost = time.perf_counter() - started
        results.append((name, True, str(detail)))
        print(f"[通过] {name}：{detail}（{cost:.1f}s）")
        return detail

    # 1) 合成一句人声，充当“用户说话”的音频源
    speaker = Speaker(engine="sapi")
    spoken = step("合成测试人声（SAPI）",
                  lambda: (workdir / "input.wav").write_bytes(speaker.synthesize(args.text)[0]))
    if spoken is None:
        return _finish(results, workdir, args.keep)
    wav = (workdir / "input.wav").read_bytes()

    state: dict[str, str] = {}

    # 2) 语音识别（本地 whisper 或假在线接口，取决于 --asr）
    def do_recognize() -> str:
        data = api.recognize(wav)
        if not data.get("text"):
            raise RuntimeError("识别结果为空")
        if args.asr == "online":
            if not server.seen_asr:  # type: ignore[attr-defined]
                raise RuntimeError("在线识别接口没有收到 multipart 请求")
            body = server.seen_asr[-1]  # type: ignore[attr-defined]
            if b"RIFF" not in body or b'name="model"' not in body:
                raise RuntimeError("multipart 里缺少 WAV 或 model 字段")
            if not str(data["engine"]).startswith("在线识别"):
                raise RuntimeError(f"没有走在线识别：{data['engine']}")
        state["heard"] = data["text"]
        return f"{data['engine']} → {data['text']!r}（{data['duration']}s）"

    step(f"语音识别（{args.asr}）", do_recognize)

    # 3) 编排 + 大模型（考一句内置技能答不了的话，必须走模型）
    def do_ask() -> str:
        heard = state.get("heard") or ""
        if not heard:
            raise RuntimeError("上一步没有识别结果")
        payload = api.ask(heard)
        if payload.get("intent") != "qa":
            raise RuntimeError(f"没有走大模型，intent={payload.get('intent')}")
        if MOCK_ANSWER not in payload.get("text", ""):
            raise RuntimeError(f"回答不是模型返回的内容：{payload.get('text')!r}")
        if not server.seen:  # type: ignore[attr-defined]
            raise RuntimeError("模型服务没有收到请求")
        sent = server.seen[-1]  # type: ignore[attr-defined]
        roles = [m.get("role") for m in sent.get("messages", [])]
        if roles[:1] != ["system"] or roles[-1:] != ["user"]:
            raise RuntimeError(f"请求消息结构不对：{roles}")
        if not any(m.get("content") == heard for m in sent.get("messages", [])):
            raise RuntimeError("发过去的 user 内容和识别结果不一致")
        state["answer"] = payload["text"]
        return f"intent=qa，请求 {len(roles)} 条消息，回答 {len(payload['text'])} 字"

    step("编排 + 大模型（假服务）", do_ask)

    # 4) 把回答合成语音，确认“能出声”
    def do_speak() -> str:
        answer = state.get("answer") or ""
        if not answer:
            raise RuntimeError("上一步没有回答")
        data, mime = speaker.synthesize(answer)
        if len(data) < 1024:
            raise RuntimeError(f"音频太小：{len(data)} 字节")
        path = workdir / ("answer." + ("mp3" if mime == "audio/mpeg" else "wav"))
        path.write_bytes(data)
        return f"{mime} {len(data) // 1024} KB → {path.name}"

    step("回答合成语音", do_speak)

    # 5) 落库：这一段对话应该进历史
    def do_store() -> str:
        stats = store.stats()
        if stats.get("total", 0) < 1:
            raise RuntimeError(f"对话没有落库：{stats}")
        return f"total={stats['total']}、today={stats['today']}"

    step("对话落库", do_store)

    store.close()
    server.shutdown()
    return _finish(results, workdir, args.keep)


def _finish(results: list[tuple[str, bool, str]], workdir: Path, keep: bool) -> int:
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n合计 {passed}/{len(results)} 项通过")
    if passed != len(results):
        print("结论：链路有断点，先修上面失败的项。")
        print(f"现场保留在：{workdir}")
        return 1
    print("结论：语音 → 识别 → 大模型 → 语音，整条链路通。")
    if keep:
        print(f"临时文件：{workdir}")
    else:
        import shutil
        shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
