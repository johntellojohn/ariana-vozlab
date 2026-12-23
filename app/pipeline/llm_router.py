"""Streaming text LLM router supporting OpenAI and DeepSeek with tool calling."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlparse

import httpx
from openai import AsyncOpenAI

logger = logging.getLogger("uvicorn.error")

_OPENAI_CLIENT_POOL: dict[str, AsyncOpenAI] = {}
_OPENAI_POOL_LOCK = threading.Lock()


def _get_pooled_openai_client(api_key: str, base_url: str | None) -> AsyncOpenAI:
    key_digest = hashlib.sha256(f"{base_url or ''}|{api_key}".encode("utf-8")).hexdigest()
    with _OPENAI_POOL_LOCK:
        client = _OPENAI_CLIENT_POOL.get(key_digest)
        if client is not None:
            return client
        http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=10.0),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=24, keepalive_expiry=120.0),
        )
        client = AsyncOpenAI(api_key=api_key, base_url=base_url, http_client=http_client)
        if len(_OPENAI_CLIENT_POOL) >= 64:
            _OPENAI_CLIENT_POOL.clear()
        _OPENAI_CLIENT_POOL[key_digest] = client
        return client


@dataclass
class LlmToolCall:
    call_id: str
    name: str
    arguments: str


@dataclass
class LlmStreamResult:
    text: str = ""
    tool_calls: list[LlmToolCall] = field(default_factory=list)
    ttft_ms: int = 0
    total_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


def normalize_chat_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Convert Realtime-format or ChatCompletions-format tool definitions consistently."""
    normalized: list[dict[str, Any]] = []
    for raw in tools or []:
        if not isinstance(raw, dict):
            continue
        if isinstance(raw.get("function"), dict):
            normalized.append({"type": "function", "function": raw["function"]})
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        normalized.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": str(raw.get("description") or ""),
                    "parameters": raw.get("parameters") or {"type": "object", "properties": {}},
                },
            }
        )
    return normalized


class StreamingLlmRouter:
    """Streams Chat Completions tokens from OpenAI or DeepSeek."""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        api_key: str,
        base_url: str | None = None,
    ) -> None:
        self.provider = (provider or "openai").strip().lower()
        self.model = (model or "gpt-4o-mini").strip()
        resolved_base = self._normalize_base_url(base_url, self.provider)
        resolved_key = (api_key or "").strip() or ("ollama" if self.provider == "ollama" else "")
        self.client = _get_pooled_openai_client(resolved_key, resolved_base)

    @staticmethod
    def _normalize_base_url(base_url: str | None, provider: str) -> str | None:
        clean = (base_url or "").strip().rstrip("/")
        if clean:
            for suffix in ("/chat/completions", "/responses", "/embeddings"):
                if clean.endswith(suffix):
                    clean = clean[: -len(suffix)]
                    break
            clean = clean.rstrip("/")
            if not clean:
                return None

            parsed = urlparse(clean)
            host = (parsed.hostname or "").lower()
            path = parsed.path.rstrip("/")
            if provider == "openai" and host == "api.openai.com":
                return "https://api.openai.com/v1"
            if provider == "deepseek" and host == "api.deepseek.com" and not path.endswith("/v1"):
                return "https://api.deepseek.com/v1"
            if path == "" and provider in ("openai", "deepseek", "ollama"):
                return f"{clean}/v1"
            return clean
        if provider == "deepseek":
            return "https://api.deepseek.com/v1"
        if provider == "ollama":
            return "http://127.0.0.1:11434/v1"
        return None

    async def stream_turn(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.4,
        max_tokens: int | None = 320,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> LlmStreamResult:
        started = time.monotonic()
        first_token_at: float | None = None
        chat_tools = normalize_chat_tools(tools)

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if max_tokens is not None and max_tokens > 0:
            kwargs["max_tokens"] = int(max_tokens)
        if chat_tools:
            kwargs["tools"] = chat_tools
            kwargs["tool_choice"] = "auto"

        logger.info(
            "[vozlab:llm] streaming turn provider=%s model=%s base_url=%s tools=%d",
            self.provider,
            self.model,
            str(self.client.base_url).rstrip("/"),
            len(chat_tools),
        )
        stream = await self.client.chat.completions.create(**kwargs)
        text_parts: list[str] = []
        tool_buffers: dict[int, dict[str, str]] = {}
        prompt_tokens = 0
        completion_tokens = 0

        async for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
                completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)

            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = choices[0].delta

            content_delta = getattr(delta, "content", None)
            if content_delta:
                if first_token_at is None:
                    first_token_at = time.monotonic()
                text_parts.append(content_delta)
                if on_text_delta:
                    await on_text_delta(content_delta)

            for tc in getattr(delta, "tool_calls", None) or []:
                idx = int(getattr(tc, "index", 0) or 0)
                buf = tool_buffers.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                if getattr(tc, "id", None):
                    buf["id"] = str(tc.id)
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        buf["name"] += str(fn.name)
                    if getattr(fn, "arguments", None):
                        buf["arguments"] += str(fn.arguments)

        ended = time.monotonic()
        tool_calls = [
            LlmToolCall(
                call_id=entry["id"] or f"call_{idx}",
                name=entry["name"],
                arguments=entry["arguments"] or "{}",
            )
            for idx, entry in sorted(tool_buffers.items())
            if entry["name"]
        ]

        return LlmStreamResult(
            text="".join(text_parts).strip(),
            tool_calls=tool_calls,
            ttft_ms=max(1, int((first_token_at - started) * 1000)) if first_token_at else 0,
            total_ms=max(1, int((ended - started) * 1000)),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
