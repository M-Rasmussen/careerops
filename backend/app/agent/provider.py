"""LLM providers. The agent only depends on `ModelProvider.complete`; providers never run tools."""

import http.client
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from app.config import OPENROUTER_BASE_URL, AISettings, GenerationModel, GenerationSettings


class ProviderError(Exception):
    """A provider call failed. `kind` is a stable category stored on the run. `status` is the HTTP status (or the
    error code of an error reported inside a 200 response); `reason` a finer category for callers that need one
    (auth, credits, spending_limit, rate_limited, no_provider, timeout, ...). `reply` carries what a response that
    reported an error still contained (e.g. usage and cost), so the caller can account for it. Messages never contain
    response bodies, prompts or credentials."""

    def __init__(self, kind: str, message: str, *, status: int | None = None, reason: str | None = None,
                 reply: "ModelReply | None" = None, diagnostics: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics or {}  # safe structure only (field paths, error types, limits): never content
        self.kind = kind
        self.status = status
        self.reason = reason or kind
        self.reply = reply


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text from the model; validated by the tool registry, never eval'd


@dataclass(frozen=True)
class ModelReply:
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None  # provider-reported cost (OpenRouter `usage.cost`); None = not reported
    finish_reason: str | None = None  # "stop", "length" (output truncated), "error", "content_filter", ...
    response_id: str | None = None  # provider's id for the request (for reconciliation; never shown to the model)
    served_by: str | None = None  # OpenRouter: the upstream provider that answered (e.g. "Anthropic"), if reported
    reasoning_tokens: int | None = None  # of output_tokens, spent reasoning (usage.completion_tokens_details), if reported
    native_finish_reason: str | None = None  # the upstream model's own reason (e.g. "end_turn", "max_tokens")


class ModelProvider(Protocol):
    name: str
    model: str

    def complete(self, messages: list[dict[str, Any]], tools: Sequence[dict[str, Any]] = (), *,
                 response_format: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> ModelReply: ...


Opener = Callable[..., Any]
MAX_RESPONSE_BYTES = 2_000_000
MAX_ERROR_BYTES = 65_536  # error bodies are read only to classify them (never logged or returned)
TIMEOUT_STATUSES = {408, 504, 524}


def _limit_source(body: bytes) -> str | None:
    """`error.metadata.limit_source` of an OpenRouter error body ("openrouter_key_limit", ...), or None."""
    try:
        meta = json.loads(body).get("error", {}).get("metadata") or {}
        value = meta.get("limit_source")
        return value if isinstance(value, str) and len(value) <= 64 else None
    except (ValueError, AttributeError):
        return None


# A 429 whose message names a daily allowance or quota is not a short-lived rate limit (e.g. OpenRouter's
# "free-models-per-day"): waiting a few seconds won't help.
_QUOTA = re.compile(r"per[- ]day|daily|quota", re.IGNORECASE)


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """An HTTP Retry-After value (delay-seconds or an HTTP-date) as seconds from now (never negative), else None."""
    value = (value or "").strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:  # RFC 9110 dates are GMT; parsedate gives a naive datetime for "-0000"
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


def _rate_limit(body: bytes, retry_after: str | None) -> dict[str, Any]:
    """Safe diagnostics of a 429: whether it reads as temporary, and the Retry-After delay if valid. No content."""
    try:
        message = json.loads(body).get("error", {}).get("message")
    except (ValueError, AttributeError):
        message = None
    out: dict[str, Any] = {"rate_limit": "quota" if isinstance(message, str) and _QUOTA.search(message) else "temporary"}
    delay = retry_after_seconds(retry_after)
    if delay is not None:
        out["retry_after_seconds"] = round(delay, 3)
    elif retry_after:
        out["retry_after_invalid"] = True
    return out


def http_error(status: int, body: bytes = b"", retry_after: str | None = None) -> ProviderError:
    """A non-2xx response as a safe ProviderError. kind stays "provider_http_error" (stored on matching runs);
    `reason` tells budget, credential and routing failures apart. A 429 also records `rate_limit` (temporary/quota)
    and the Retry-After delay in `diagnostics` (only résumé preparation acts on them)."""
    limit = _limit_source(body) if status in (402, 403) else None
    reason = {401: "auth", 402: "credits", 429: "rate_limited", 503: "no_provider"}.get(status, "http_error")
    if limit:
        reason = "spending_limit"  # a key / workspace / guardrail budget, not the account balance
    elif status == 403:
        reason = "forbidden"  # e.g. moderation
    elif status in TIMEOUT_STATUSES:
        reason = "timeout"
    return ProviderError("provider_http_error", f"Provider returned HTTP {status}", status=status, reason=reason,
                         diagnostics=_rate_limit(body, retry_after) if status == 429 else None)


class OpenAICompatibleProvider:
    """POST {base_url}/chat/completions with function tools (OpenAI, Ollama, OpenRouter, vLLM, ...)."""

    name = "openai"

    def __init__(self, settings: AISettings, opener: Opener = urllib.request.urlopen, name: str = "openai") -> None:
        self.name = name
        self.model = settings.model
        self._settings = settings
        self._open = opener

    def complete(self, messages: list[dict[str, Any]], tools: Sequence[dict[str, Any]] = (), *,
                 response_format: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> ModelReply:
        """`response_format`: e.g. {"type": "json_schema", "json_schema": {...}}. `extra`: further top-level request
        fields chosen by server code (e.g. OpenRouter's `provider` routing object); never from a client."""
        s = self._settings
        payload: dict[str, Any] = {**(extra or {}), "model": s.model, "messages": messages, s.token_param: s.max_output_tokens}
        if tools:
            payload |= {"tools": list(tools), "tool_choice": "auto"}
        if response_format is not None:
            payload["response_format"] = response_format
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if s.api_key:
            headers["Authorization"] = f"Bearer {s.api_key}"
        req = urllib.request.Request(f"{s.base_url}/chat/completions", data=body, headers=headers)
        timed_out = ProviderError("timeout", f"Provider timed out after {s.timeout_seconds}s")
        # timeout applies to connect and to each socket read (not total time); max_steps bounds the run.
        try:
            with self._open(req, timeout=s.timeout_seconds) as res:
                raw = res.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            # Status only in the message: response bodies can echo request details we don't want in logs. The body is
            # read (bounded) only to classify budget errors.
            try:
                body = exc.read(MAX_ERROR_BYTES) if exc.fp is not None else b""
            except (OSError, http.client.HTTPException):
                body = b""
            raise http_error(exc.code, body, exc.headers.get("Retry-After") if exc.headers else None) from None
        except TimeoutError:
            raise timed_out from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise timed_out from None
            raise ProviderError("provider_unreachable", "Could not reach the AI provider") from None
        except (OSError, http.client.HTTPException):
            # Connection reset, TLS failure, or a truncated body mid-read.
            raise ProviderError("provider_connection_error", "Connection to the AI provider failed") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError("invalid_response", "Provider response too large")
        return parse_chat_completion(raw)


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _arguments(value: object) -> str:
    # Spec says a JSON string; some compatible servers send an object. Either way the tool registry validates it.
    if value is None or isinstance(value, str):
        return value or "{}"
    if isinstance(value, dict):
        return json.dumps(value)
    raise TypeError("tool arguments must be a JSON string or object")


def _cost(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        cost = Decimal(str(value))
    except InvalidOperation:
        return None
    return cost if cost.is_finite() and cost >= 0 else None


def _error_code(error: object) -> int | None:
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def parse_chat_completion(raw: bytes) -> ModelReply:
    """A chat completion response as a ModelReply. An error reported inside a 200 response (top level, or on the
    choice with finish_reason "error") raises ProviderError carrying whatever usage/cost the response reported."""
    try:
        data = json.loads(raw)
        usage = data.get("usage") or {}
        rid, served = data.get("id"), data.get("provider")
        meta = dict(
            input_tokens=_count(usage.get("prompt_tokens")), output_tokens=_count(usage.get("completion_tokens")),
            cost_usd=_cost(usage.get("cost")), response_id=rid if isinstance(rid, str) and len(rid) <= 200 else None,
            served_by=served if isinstance(served, str) and len(served) <= 100 else None,
            reasoning_tokens=_count((usage.get("completion_tokens_details") or {}).get("reasoning_tokens"))
            if isinstance(usage.get("completion_tokens_details"), dict) else None,
        )
        choice = (data.get("choices") or [None])[0]
        if data.get("error") is not None or (isinstance(choice, dict) and (
                choice.get("error") is not None or choice.get("finish_reason") == "error")):
            code = _error_code(data.get("error")) or (_error_code(choice.get("error")) if isinstance(choice, dict) else None)
            raise ProviderError("provider_error", "Provider reported an error during generation", status=code,
                                reason="provider_error", reply=ModelReply(finish_reason="error", **meta))
        message = data["choices"][0]["message"]
        calls = [
            ToolCall(
                id=str(c.get("id") or f"call_{i}"),  # some servers omit ids
                name=str(c["function"]["name"]),
                arguments=_arguments(c["function"].get("arguments")),
            )
            for i, c in enumerate(message.get("tool_calls") or [])
        ]
        content = message.get("content")
        finish = data["choices"][0].get("finish_reason")
        native = data["choices"][0].get("native_finish_reason")
        return ModelReply(
            content=content if isinstance(content, str) else None,
            tool_calls=calls,
            finish_reason=finish if isinstance(finish, str) and len(finish) <= 40 else None,
            native_finish_reason=native if isinstance(native, str) and len(native) <= 40 else None,
            **meta,
        )
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("invalid_response", "Provider returned a malformed response") from None


class ScriptedProvider:
    """Deterministic fake for tests: returns (or raises) the scripted replies in order. Never networks."""

    name = "fake"
    model = "scripted"

    def __init__(self, replies: Sequence[ModelReply | Exception]) -> None:
        self._replies = list(replies)
        self.calls: list[list[dict[str, Any]]] = []
        self.requests: list[dict[str, Any]] = []

    def complete(self, messages: list[dict[str, Any]], tools: Sequence[dict[str, Any]] = (), *,
                 response_format: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> ModelReply:
        self.calls.append([dict(m) for m in messages])
        self.requests.append({"tools": list(tools), "response_format": response_format, "extra": extra})
        if not self._replies:
            raise ProviderError("invalid_response", "Scripted provider ran out of replies")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def build_provider(settings: AISettings) -> ModelProvider | None:
    """The configured provider, or None when AI is not configured."""
    return OpenAICompatibleProvider(settings) if settings.configured else None


def build_generation_provider(settings: GenerationSettings, model: GenerationModel,
                              opener: Opener = urllib.request.urlopen) -> OpenAICompatibleProvider:
    """An allowlisted generation model on its fixed endpoint: local Ollama (no key) or OpenRouter over HTTPS."""
    base_url, key = (settings.ollama_base_url, "") if model.local else (OPENROUTER_BASE_URL, settings.openrouter_api_key)
    endpoint = AISettings(provider="openai", model=model.model, base_url=base_url, api_key=key,
                          max_output_tokens=settings.max_output_tokens, timeout_seconds=settings.timeout_seconds)
    return OpenAICompatibleProvider(endpoint, opener, name=model.provider)
