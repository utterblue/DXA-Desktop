"""大模型客户端：只说 OpenAI 兼容协议。

这样 Ollama、LM Studio、vLLM、llama.cpp server、乃至任何云端兼容网关都能直接换地址使用，
不必为每家写适配。程序本身不含权重大小，也不做推理——那是用户自己装的运行时的事。
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Any, Iterable


class LLMError(RuntimeError):
    def __init__(self, message: str, status: int = 0, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.hint = hint


class LLMClient:
    def __init__(self, base: str, model: str, api_key: str = "", timeout: float = 90,
                 temperature: float = 0.6, max_tokens: int = 800):
        self.base = (base or "").rstrip("/")
        self.model = model or ""
        self.api_key = api_key or ""
        self.timeout = float(timeout)
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)

    # ------------------------------------------------------------------
    # 地址：允许用户填 http://127.0.0.1:11434 或 .../v1 两种写法
    # ------------------------------------------------------------------
    def _bases(self) -> list[str]:
        base = self.base or "http://127.0.0.1:11434"
        if base.endswith("/v1"):
            return [base, base[:-3]]
        return [base + "/v1", base]

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        return headers

    def _post(self, path: str, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_error: Exception | None = None
        for base in self._bases():
            request = urllib.request.Request(base + path, data=body, headers=self._headers(),
                                             method="POST")
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="replace")[:300]
                except Exception:  # noqa: BLE001
                    pass
                # 只有“路径不对”才换下一种地址写法，鉴权/模型错误直接抛出
                if exc.code == 404:
                    last_error = LLMError(f"模型接口返回 404：{detail or '路径不存在'}", 404,
                                          hint="检查服务地址，Ollama 默认 http://127.0.0.1:11434")
                    continue
                if exc.code in (401, 403):
                    raise LLMError("模型服务拒绝访问（401/403），请检查 API Key", exc.code,
                                   hint="本地 Ollama 一般不需要 Key，可留空") from exc
                if exc.code == 400:
                    raise LLMError(f"模型拒绝了请求：{detail or '参数不合法'}", 400,
                                   hint="多半是模型名写错，或该模型不支持对话接口") from exc
                raise LLMError(f"模型服务返回 {exc.code}：{detail}", exc.code) from exc
            except urllib.error.URLError as exc:
                last_error = LLMError(
                    f"无法连接模型服务：{exc.reason}", 0,
                    hint="确认 Ollama 等运行时已在运行，且地址端口可访问")
                continue
            except (socket.timeout, TimeoutError):
                raise LLMError("模型响应超时", 0,
                               hint="本地小模型首轮加载较慢，可在设置里调大超时") from None
            except json.JSONDecodeError:
                raise LLMError("模型服务返回的不是 JSON，可能填的是网页地址而不是接口地址") from None
        raise last_error or LLMError("无法连接模型服务")

    def _get(self, path: str) -> dict:
        last_error: Exception | None = None
        for base in self._bases():
            request = urllib.request.Request(base + path, headers=self._headers(), method="GET")
            try:
                with urllib.request.urlopen(request, timeout=min(self.timeout, 10)) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue
        raise LLMError(f"无法读取模型列表：{last_error}") from last_error

    # ------------------------------------------------------------------
    # 能力
    # ------------------------------------------------------------------
    def models(self) -> list[str]:
        data = self._get("/models")
        items = data.get("data") or data.get("models") or []
        names: list[str] = []
        for item in items:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                name = item.get("id") or item.get("name") or item.get("model") or ""
                if name:
                    names.append(name)
        return names

    def ping(self) -> bool:
        try:
            self.models()
            return True
        except LLMError:
            return False

    def chat(self, messages: Iterable[dict], temperature: float | None = None,
             max_tokens: int | None = None) -> str:
        if not self.model:
            raise LLMError("还没有选择模型", 0,
                           hint="在「设置 → 模型」里填服务地址与模型名，例如 deepseek-chat")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "temperature": self.temperature if temperature is None else float(temperature),
            "max_tokens": self.max_tokens if max_tokens is None else int(max_tokens),
            "stream": False,
        }
        data = self._post("/chat/completions", payload)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("模型返回结构异常：" + json.dumps(data, ensure_ascii=False)[:200]) from exc
        text = (content or "").strip()
        if not text:
            raise LLMError("模型返回了空内容", hint="换一个小一点的模型，或降低上下文长度")
        return text

    def describe(self) -> dict:
        """设置页展示用：能否连上、有哪些模型。"""
        info: dict[str, Any] = {"base": self.base, "model": self.model, "online": False,
                                "models": [], "error": ""}
        try:
            models = self.models()
            info.update(online=True, models=models)
        except LLMError as exc:
            info["error"] = exc.message
        return info
