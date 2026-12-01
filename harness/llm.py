"""LLM clients.

Two implementations:

* OpenAICompatClient -- talks to any OpenAI-compatible /chat/completions
  endpoint. Ships with a DeepSeek preset (default) and an OpenAI preset.
* ScriptedModel (see scripted.py) -- deterministic, offline, used by the demo
  and the test suite. No API key required.

DeepSeek specifics handled here:

* model names are deepseek-flash / deepseek-v4-pro;
* thinking mode is controlled by {"thinking": {"type": "enabled|disabled"}};
* in thinking mode with tools, reasoning_content from previous turns should be
  sent back, so it is stored on the assistant message and replayed;
* temperature has no effect in thinking mode, so it is omitted there.

The harness only depends on the small LLMClient protocol, so swapping providers
does not touch the loop.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Protocol

from .config import ModelConfig
from .types import LLMResponse, ToolCall, Usage


class LLMError(Exception):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class LLMClient(Protocol):
    name: str

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        ...


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text") or part.get("content") or ""))
            else:
                parts.append(str(part))
        return "".join(parts)
    return str(content)


class OpenAICompatClient:
    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.0,
        timeout_s: float = 120.0,
        max_tokens: int = 2048,
        retries: int = 2,
        retry_backoff: float = 1.5,
        provider: str = "openai",
        thinking: str = "auto",
        send_reasoning: bool | None = None,
    ) -> None:
        self.model = model or os.environ.get("HARNESS_MODEL", "gpt-4o-mini")
        self.base_url = (base_url or os.environ.get("HARNESS_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = api_key or os.environ.get("HARNESS_API_KEY", "")
        self.temperature = temperature
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        self.retries = retries
        self.retry_backoff = retry_backoff
        self.provider = provider
        self.thinking = thinking
        self.send_reasoning = (
            send_reasoning if send_reasoning is not None else provider == "deepseek"
        )
        self.name = f"{provider}:{self.model}"

    @classmethod
    def from_config(cls, config: ModelConfig) -> "OpenAICompatClient":
        return cls(
            model=config.model,
            base_url=config.base_url,
            api_key=config.api_key,
            timeout_s=config.timeout_s,
            max_tokens=config.max_tokens,
            provider=config.provider,
            thinking=config.thinking,
        )

    # -- request ---------------------------------------------------------- #
    def _messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for message in messages:
            role = message.get("role")
            if role == "assistant":
                item: dict[str, Any] = {
                    "role": "assistant",
                    "content": message.get("content") or "",
                }
                calls = message.get("tool_calls") or []
                if calls:
                    item["tool_calls"] = [
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {
                                "name": call["name"],
                                "arguments": json.dumps(call.get("arguments", {}), ensure_ascii=False),
                            },
                        }
                        for call in calls
                    ]
                reasoning = message.get("reasoning_content")
                if self.send_reasoning and reasoning:
                    item["reasoning_content"] = reasoning
                converted.append(item)
            elif role == "tool":
                converted.append(
                    {
                        "role": "tool",
                        "tool_call_id": message.get("tool_call_id", ""),
                        "content": str(message.get("content", "")),
                    }
                )
            else:
                converted.append({"role": role, "content": _content_to_text(message.get("content", ""))})
        return converted

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        if not self.api_key:
            raise LLMError(
                "API key is not set. Run 'python -m harness doctor', put the key in .env, "
                "or use the offline demo: python -m harness demo --yes"
            )
        body: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(messages),
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        if self.thinking != "enabled":
            body["temperature"] = self.temperature
        if self.provider == "deepseek" and self.thinking in ("enabled", "disabled"):
            body["thinking"] = {"type": self.thinking}
        if tools:
            body["tools"] = [{"type": "function", "function": spec} for spec in tools]
            body["tool_choice"] = "auto"

        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        started = time.time()
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(
                self.base_url + "/chat/completions",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                    data = json.loads(response.read().decode("utf-8"))
                return self._parse(data, int((time.time() - started) * 1000))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:800]
                last_error = LLMError(f"HTTP {exc.code} from {self.base_url}: {detail}", status=exc.code)
                if exc.code not in (429, 500, 502, 503, 504):
                    break
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    delay = float(retry_after) if retry_after else self.retry_backoff * (attempt + 1)
                except ValueError:
                    delay = self.retry_backoff * (attempt + 1)
                if attempt < self.retries:
                    time.sleep(max(0.0, delay))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = LLMError(f"LLM request failed: {exc}")
                if attempt < self.retries:
                    time.sleep(self.retry_backoff * (attempt + 1))
        raise last_error or LLMError("LLM request failed")

    # -- response --------------------------------------------------------- #
    @staticmethod
    def _parse(data: dict[str, Any], latency_ms: int) -> LLMResponse:
        try:
            choice = data["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected response shape: {json.dumps(data)[:500]}") from exc

        calls: list[ToolCall] = []
        for i, raw in enumerate(message.get("tool_calls") or []):
            function = raw.get("function") or {}
            raw_args = function.get("arguments")
            if raw_args is None or str(raw_args).strip() == "":
                raw_args = "{}"
            raw_args = str(raw_args)
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {"__parse_error__": raw_args}
            calls.append(
                ToolCall(
                    id=raw.get("id") or f"call_{i}",
                    name=function.get("name", ""),
                    arguments=args if isinstance(args, dict) else {"value": args},
                    raw_arguments=raw_args,
                )
            )
        content = _content_to_text(message.get("content")).strip()
        final = content if content and not calls else None
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
        details = usage.get("prompt_tokens_details") or {}
        cache_hit = int(
            usage.get("prompt_cache_hit_tokens", details.get("cached_tokens", 0)) or 0
        )
        cache_miss = int(usage.get("prompt_cache_miss_tokens", 0) or 0)
        if cache_hit and not cache_miss:
            cache_miss = max(0, prompt_tokens - cache_hit)
        return LLMResponse(
            final=final,
            tool_calls=calls,
            usage=Usage(
                tokens_in=prompt_tokens,
                tokens_out=int(usage.get("completion_tokens", 0) or 0),
                cache_hit_tokens=cache_hit,
                cache_miss_tokens=cache_miss,
            ),
            latency_ms=latency_ms,
            reasoning=str(message.get("reasoning_content") or ""),
            finish_reason=str(choice.get("finish_reason") or ""),
            raw=data,
        )


def build_client(model: str = "openai") -> LLMClient:
    if model == "scripted":
        raise ValueError("scripted model is task-specific; use ScriptedModel directly")
    return OpenAICompatClient()
