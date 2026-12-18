"""ChatGPTSubscriptionProvider: the `ModelProvider` interface over OpenAI's Responses API with the connected ChatGPT plan
(Sign in with ChatGPT, `chatgpt.tokens.use.direct`). POST https://api.openai.com/v1/responses with `stream: true` and
`store: false` (both required). Note: `store: false` is not documented as zero retention.

The route accepts none of max_output_tokens, temperature, metadata, truncation, user or previous_response_id, and no
system-role items, so system messages become `instructions` and the answer is bounded here instead: a total wall-clock
deadline (checked after every read; a silent connection is also cut by the per-read socket timeout) and a cap on the
streamed answer. Only `response.completed` is success; incomplete, failed, refused, interrupted or oversized streams
raise ProviderError, and partial text is never returned. No retries (urllib, no SDK)."""
import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from app.agent.provider import ModelReply, ProviderError, retry_after_seconds

RESPONSES_URL = "https://api.openai.com/v1/responses"
ALLOWED_EXTRA = frozenset({"reasoning"})  # the only server-chosen field this route takes
MAX_STREAM_BYTES = 8_000_000  # all events together (reasoning and metadata events included)
MAX_ERROR_BYTES = 65_536
READ_CHUNK = 65_536
MAX_READ_TIMEOUT = 30  # seconds one socket read may block

Opener = Callable[..., Any]


def _fail(reason: str, message: str, *, status: int | None = None, reply: ModelReply | None = None,
          diagnostics: dict[str, Any] | None = None) -> ProviderError:
    return ProviderError(reason, message, status=status, reason=reason, reply=reply, diagnostics=diagnostics)


def _error_code(body: dict[str, Any]) -> tuple[str | None, str | None]:
    err = body.get("error") if isinstance(body.get("error"), dict) else body
    code = err.get("code") if isinstance(err, dict) else None
    param = err.get("param") if isinstance(err, dict) else None
    return (code[:80] if isinstance(code, str) else None), (param[:80] if isinstance(param, str) else None)


def http_error(status: int, body: bytes, retry_after: str | None = None) -> ProviderError:
    """Documented plan-usage errors (errors and recovery). Only codes, statuses and the parameter name are kept."""
    try:
        parsed = json.loads(body) if body.strip() else {}
    except ValueError:
        parsed = {}
    code, param = _error_code(parsed if isinstance(parsed, dict) else {})
    diag: dict[str, Any] = {"error_code": code} if code else {}
    if code == "subscription_sharing_usage_limit_exceeded":
        return _fail("usage_limit", "The ChatGPT plan's usage limit was reached", status=status, diagnostics=diag)
    if status == 401:
        return _fail("chatgpt_auth", "ChatGPT rejected the session", status=status, diagnostics=diag)
    if code == "user_not_eligible" or status == 403:
        return _fail("not_eligible", "This ChatGPT account can't use its plan in this app", status=status, diagnostics=diag)
    if code == "unsupported_capability":
        return _fail("unsupported_capability", "The request used something plan usage doesn't support", status=status,
                     diagnostics=diag | ({"param": param} if param else {}))
    if code == "usage_unavailable":
        return _fail("usage_unavailable", "ChatGPT plan usage is temporarily unavailable", status=status, diagnostics=diag)
    if status == 429:
        delay = retry_after_seconds(retry_after)
        return _fail("chatgpt_rate_limited", "ChatGPT is limiting requests", status=status,
                     diagnostics=diag | ({"retry_after_seconds": round(delay, 3)} if delay is not None else {}))
    return _fail("chatgpt_error", f"ChatGPT returned HTTP {status}", status=status, diagnostics=diag)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # [{"type": "text", "text": ...}]
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    raise _fail("unsupported_capability", "A message has content this provider can't send")


def request_body(model: str, messages: list[dict[str, Any]], response_format: dict[str, Any] | None,
                 extra: dict[str, Any] | None) -> dict[str, Any]:
    """Chat-style messages and response_format as a Responses request. Raises before any call for anything the route
    doesn't take (tools, tool messages, unknown fields)."""
    if extra and set(extra) - ALLOWED_EXTRA:
        raise _fail("unsupported_capability", "The request has fields plan usage doesn't support")
    instructions, items = [], []
    for m in messages:
        role = m.get("role")
        if role in ("system", "developer"):
            instructions.append(_text(m.get("content")))
        elif role == "user":
            items.append({"role": "user", "content": [{"type": "input_text", "text": _text(m.get("content"))}]})
        elif role == "assistant" and not m.get("tool_calls"):
            items.append({"role": "assistant", "content": [{"type": "output_text", "text": _text(m.get("content"))}]})
        else:
            raise _fail("unsupported_capability", "Tool calls aren't supported with ChatGPT plan usage")
    body: dict[str, Any] = {"model": model, "input": items, "stream": True, "store": False}
    if instructions:
        body["instructions"] = "\n\n".join(instructions)
    if response_format is not None:
        if response_format.get("type") != "json_schema" or not isinstance(response_format.get("json_schema"), dict):
            raise _fail("unsupported_capability", "Only JSON-schema structured output is supported")
        schema = response_format["json_schema"]
        body["text"] = {"format": {"type": "json_schema", "name": schema["name"], "schema": schema["schema"],
                                   "strict": schema.get("strict", True)}}
    if extra and "reasoning" in extra:
        body["reasoning"] = extra["reasoning"]
    return body


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _meta(response: dict[str, Any]) -> dict[str, Any]:
    usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
    details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
    rid = response.get("id")
    return {"input_tokens": _count(usage.get("input_tokens")), "output_tokens": _count(usage.get("output_tokens")),
            "reasoning_tokens": _count(details.get("reasoning_tokens")),
            "response_id": rid if isinstance(rid, str) and len(rid) <= 200 else None, "served_by": "ChatGPT plan"}


class ChatGPTSubscriptionProvider:
    """One model of the connected account. `token()` returns a valid access token (refreshing it, serialized) or raises;
    `reasoning_levels` are the model's advertised levels: a reasoning effort outside them is never sent."""

    name = "chatgpt"

    def __init__(self, model: str, token: Callable[[], str], *, deadline_seconds: int, max_output_chars: int,
                 reasoning_levels: Sequence[str] = (), opener: Opener = urllib.request.urlopen,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.model = model
        self._token, self._open, self._clock = token, opener, clock
        self._deadline, self._cap = deadline_seconds, max_output_chars
        self._levels = tuple(reasoning_levels)

    def complete(self, messages: list[dict[str, Any]], tools: Sequence[dict[str, Any]] = (), *,
                 response_format: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> ModelReply:
        if tools:
            raise _fail("unsupported_capability", "Tool calls aren't supported with ChatGPT plan usage")
        extra = dict(extra or {})
        effort = (extra.get("reasoning") or {}).get("effort") if isinstance(extra.get("reasoning"), dict) else None
        if "reasoning" in extra and (effort not in self._levels or set(extra["reasoning"]) != {"effort"}):
            extra.pop("reasoning")  # not advertised for this model: the model's default reasoning
        body = request_body(self.model, messages, response_format, extra)
        start = self._clock()
        req = urllib.request.Request(RESPONSES_URL, data=json.dumps(body).encode(), method="POST", headers={
            "Authorization": f"Bearer {self._token()}", "Content-Type": "application/json",
            "Accept": "text/event-stream"})
        try:
            res = self._open(req, timeout=min(MAX_READ_TIMEOUT, self._deadline))
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read(MAX_ERROR_BYTES) if exc.fp is not None else b""
            except (OSError, http.client.HTTPException):
                raw = b""
            raise http_error(exc.code, raw, exc.headers.get("Retry-After") if exc.headers else None) from None
        except (TimeoutError, urllib.error.URLError, OSError, http.client.HTTPException):
            raise _fail("interrupted", "Couldn't reach ChatGPT") from None
        with res:
            return self._read(res, start)

    def _read(self, res: Any, start: float) -> ModelReply:
        buf, data_lines, deltas = b"", [], []
        size = chars = 0
        refused = False
        terminal: tuple[str, dict[str, Any]] | None = None
        while terminal is None:
            if self._clock() - start > self._deadline:
                raise _fail("deadline", f"ChatGPT didn't finish within {self._deadline}s",
                            diagnostics={"answer_chars": chars})
            try:
                chunk = res.read1(READ_CHUNK) if hasattr(res, "read1") else res.read(READ_CHUNK)
            except TimeoutError:
                raise _fail("interrupted", "The ChatGPT stream stalled", diagnostics={"answer_chars": chars}) from None
            except (OSError, http.client.HTTPException, ValueError):
                raise _fail("interrupted", "The ChatGPT stream was interrupted", diagnostics={"answer_chars": chars}) from None
            if not chunk:
                raise _fail("interrupted", "The ChatGPT stream ended before the response completed",
                            diagnostics={"answer_chars": chars})
            size += len(chunk)
            if size > MAX_STREAM_BYTES:
                raise _fail("output_limit", "The ChatGPT stream exceeded the size limit", diagnostics={"answer_chars": chars})
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for line in lines:
                line = line.rstrip(b"\r")
                if line.startswith(b"data:"):
                    data_lines.append(line[5:].strip())
                    continue
                if line or not data_lines:
                    continue  # comments, event: names, ids; or a blank line with no data
                payload, data_lines = b"\n".join(data_lines), []
                if payload == b"[DONE]":
                    continue
                try:
                    event = json.loads(payload)
                except ValueError:
                    raise _fail("invalid_response", "ChatGPT sent an unreadable event") from None
                kind = event.get("type") if isinstance(event, dict) else None
                if kind == "response.output_text.delta" and isinstance(event.get("delta"), str):
                    deltas.append(event["delta"])
                    chars += len(event["delta"])
                    if chars > self._cap:
                        raise _fail("output_limit", f"ChatGPT's answer passed the {self._cap}-character limit",
                                    diagnostics={"answer_chars": chars})
                elif kind == "response.refusal.delta":
                    refused = True
                elif kind in ("response.completed", "response.incomplete", "response.failed", "error"):
                    terminal = (kind, event)
                    break
        return self._finish(*terminal, deltas, refused)

    def _finish(self, kind: str, event: dict[str, Any], deltas: list[str], refused: bool) -> ModelReply:
        response = event.get("response") if isinstance(event.get("response"), dict) else {}
        meta = _meta(response)
        usage_only = ModelReply(finish_reason=kind.removeprefix("response."), **meta)  # accounting, never content
        if kind == "error":
            code, _ = _error_code(event)
            if code == "subscription_sharing_usage_limit_exceeded":
                raise _fail("usage_limit", "The ChatGPT plan's usage limit was reached", diagnostics={"error_code": code})
            raise _fail("chatgpt_error", "ChatGPT reported an error during the response",
                        diagnostics={"error_code": code} if code else None)
        if kind == "response.failed":
            code, _ = _error_code(response.get("error") if isinstance(response.get("error"), dict) else {})
            reason = "usage_limit" if code == "subscription_sharing_usage_limit_exceeded" else "chatgpt_error"
            raise _fail(reason, "The ChatGPT response failed", reply=usage_only,
                        diagnostics={"error_code": code} if code else None)
        if kind == "response.incomplete":
            details = response.get("incomplete_details") if isinstance(response.get("incomplete_details"), dict) else {}
            why = details.get("reason") if isinstance(details.get("reason"), str) else None
            if why == "content_filter":
                raise _fail("refused", "ChatGPT declined to complete the response", reply=usage_only,
                            diagnostics={"incomplete_reason": why})
            raise _fail("truncated" if why == "max_output_tokens" else "incomplete",
                        "ChatGPT's response was incomplete", reply=usage_only,
                        diagnostics={"incomplete_reason": why[:40]} if why else None)
        parts, final_refusal = [], False
        for item in response.get("output") or []:
            if isinstance(item, dict) and item.get("type") == "message":
                for c in item.get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "output_text" and isinstance(c.get("text"), str):
                        parts.append(c["text"])
                    elif isinstance(c, dict) and c.get("type") == "refusal":
                        final_refusal = True
        if refused or final_refusal:
            raise _fail("refused", "ChatGPT declined to answer", reply=usage_only)
        if response.get("status") not in (None, "completed"):
            raise _fail("incomplete", "ChatGPT's response didn't complete", reply=usage_only)
        content = "".join(parts) if parts else "".join(deltas)
        if len(content) > self._cap:
            raise _fail("output_limit", f"ChatGPT's answer passed the {self._cap}-character limit",
                        diagnostics={"answer_chars": len(content)})
        return ModelReply(content=content, finish_reason="stop", **meta)
