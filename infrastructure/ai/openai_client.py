"""Thin OpenAI wrapper. The only module in the project that imports `openai`.

It knows how to run one tool-calling turn and how to report usage; it knows
nothing about CAD.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from domain.exceptions import AIUnavailableError, AIPlanningError
from infrastructure.logging.setup import get_logger

log = get_logger("ai.openai_client")


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    calls: int = 0

    def add(self, usage: Any) -> None:
        """Accumulate one response's usage, including the cached prefix.

        OpenAI caches a stable prompt prefix automatically once it exceeds
        ~1024 tokens. Our prefix -- system prompt plus tool definitions -- is
        byte-identical on every turn of a job, so most of it should be served
        from cache after the first call. Measuring it is the only way to know,
        and it changes the real cost materially.
        """
        self.calls += 1
        if usage is None:
            return
        self.prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
        self.completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
        details = getattr(usage, "prompt_tokens_details", None)
        if details is not None:
            self.cached_tokens += int(getattr(details, "cached_tokens", 0) or 0)

    @property
    def uncached_prompt_tokens(self) -> int:
        return max(0, self.prompt_tokens - self.cached_tokens)


@dataclass
class Turn:
    """One assistant response: text, tool calls, and the raw message."""

    content: str | None
    tool_calls: list[Any] = field(default_factory=list)
    message: dict[str, Any] = field(default_factory=dict)
    finish_reason: str | None = None


class OpenAIClient:
    def __init__(
        self,
        api_key: str | None,
        model: str,
        timeout: float = 120.0,
        base_url: str | None = None,
    ) -> None:
        if not api_key:
            raise AIUnavailableError(
                "No OpenAI API key is configured. Set OPENAI_API_KEY in .env. "
                "Planning a drawing from a prompt requires the AI; only replaying "
                "an existing approved plan works without it."
            )
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover
            raise AIUnavailableError("The openai package is not installed.") from exc

        self._client = OpenAI(api_key=api_key, timeout=timeout, base_url=base_url)
        self.model = model
        self.base_url = base_url
        self.usage = Usage()
        self.before_request: Callable[[dict], None] | None = None
        self.request_attempts = 0

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        temperature: float = 0.0,
    ) -> Turn:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
            if any(tool.get("function", {}).get("strict") for tool in tools):
                kwargs["parallel_tool_calls"] = False

        client = self._client
        if self.before_request is not None:
            kwargs["max_completion_tokens"] = 4096
            self.before_request(kwargs)
            client = client.with_options(max_retries=0)
        self.request_attempts += 1
        try:
            response = client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise AIPlanningError(f"OpenAI request failed: {exc}") from exc

        self.usage.add(getattr(response, "usage", None))
        choice = response.choices[0]
        message = choice.message

        raw: dict[str, Any] = {"role": "assistant", "content": message.content}
        calls = list(message.tool_calls or [])
        if calls:
            raw["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.function.name, "arguments": c.function.arguments},
                }
                for c in calls
            ]

        log.info(
            "openai turn: %d tool call(s), finish=%s, tokens in=%d (cached %d) out=%d",
            len(calls),
            choice.finish_reason,
            self.usage.prompt_tokens,
            self.usage.cached_tokens,
            self.usage.completion_tokens,
            extra={
                "data": {
                    "model": self.model,
                    "api_calls": self.usage.calls,
                    "prompt_tokens": self.usage.prompt_tokens,
                    "cached_tokens": self.usage.cached_tokens,
                    "completion_tokens": self.usage.completion_tokens,
                }
            },
        )
        return Turn(
            content=message.content,
            tool_calls=calls,
            message=raw,
            finish_reason=choice.finish_reason,
        )

    @staticmethod
    def parse_arguments(raw: str | None) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AIPlanningError(
                f"Tool arguments were not valid JSON: {exc}", details={"arguments": raw[:500]}
            ) from exc
        return parsed if isinstance(parsed, dict) else {"value": parsed}

    def ping(self) -> dict[str, Any]:
        """Connectivity diagnostic. One tiny request."""
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": "reply with: ok"}],
                max_tokens=5,
                temperature=0,
            )
        except Exception as exc:
            return {"ok": False, "model": self.model, "error": str(exc)[:300]}
        return {
            "ok": True,
            "model": self.model,
            "reply": (response.choices[0].message.content or "").strip()[:40],
        }
