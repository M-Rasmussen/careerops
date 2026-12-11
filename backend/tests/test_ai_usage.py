"""Stage 2D.1: generation models (Ollama / OpenRouter), pricing, the usage ledger and the cloud budget. Mocked
providers and fictional prompts only: nothing here reaches a real model or spends money."""

import http.client
import io
import json
import logging
import threading
import urllib.error
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import (
    ModelReply, OpenAICompatibleProvider, ProviderError, ScriptedProvider, build_generation_provider, http_error,
    parse_chat_completion,
)
from app.config import GenerationModel, GenerationSettings, get_generation_settings, parse_generation_models
from app.main import app
from app.models import AgentRun
from app.services import ai_usage
from app.services.ai_usage import metered_completion
from tests.conftest import _session
from tests.test_matching import happy_script, job_id, post_match, use_ai  # noqa: F401 (fixtures)

KEY = "sk-or-test-secret-123"
LOCAL = GenerationModel("ollama", "qwen3:8b-q4_K_M")
CHEAP = GenerationModel("openrouter", "example/cheap-model")
DEAR = GenerationModel("openrouter", "example/dear-model")
SETTINGS = GenerationSettings(models=(LOCAL, CHEAP, DEAR), default_model=LOCAL.id, openrouter_api_key=KEY,
                              max_output_tokens=1000)
# USD per token: CHEAP's worst case for a small prompt is about $0.002; DEAR's about $0.30 (above the $0.25 cap).
PRICES = {CHEAP.model: pricing.ModelPrice(Decimal("0.000001"), Decimal("0.000002"), Decimal(0), True),
          DEAR.model: pricing.ModelPrice(Decimal("0.00001"), Decimal("0.0003"), Decimal(0), True)}
MESSAGES = [{"role": "user", "content": "Summarise this fictional profile: Jordan Sample, backend developer."}]
SCHEMA = {"type": "json_schema", "json_schema": {"name": "summary", "strict": True,
                                                 "schema": {"type": "object", "properties": {"text": {"type": "string"}}}}}
JAN = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)


class FakeCatalog:
    def __init__(self, prices: dict[str, pricing.ModelPrice] | None = None) -> None:
        self.prices, self.calls = PRICES if prices is None else prices, 0

    def price(self, model: str) -> pricing.ModelPrice:
        self.calls += 1
        if model not in self.prices:
            raise pricing.PricingUnavailableError("No current price is available for this model, so it can't be used.")
        return self.prices[model]


def ok(cost: str | None = "0.0012", content: str = '{"text": "A fictional summary."}', finish: str = "stop") -> ModelReply:
    return ModelReply(content=content, input_tokens=120, output_tokens=40,
                      cost_usd=None if cost is None else Decimal(cost), finish_reason=finish, response_id="gen-1")


@pytest.fixture
def factory(connection: Connection) -> Callable[[], Session]:
    return lambda: _session(connection)


def call(factory: Callable[[], Session], script: list, model: GenerationModel = CHEAP, settings: GenerationSettings = SETTINGS,
         **kw: Any) -> tuple[ScriptedProvider, Any]:
    provider = ScriptedProvider(script)
    kw.setdefault("catalog", FakeCatalog())
    kw.setdefault("now", JAN)
    return provider, metered_completion(factory, settings, model.id, MESSAGES, kind="test_generation",
                                        response_format=kw.pop("response_format", SCHEMA), provider=provider, **kw)


def runs(session: Session) -> list[AgentRun]:
    session.expire_all()
    return list(session.scalars(select(AgentRun).order_by(AgentRun.started_at, AgentRun.id)))


# --- Configuration ---


def test_model_allowlist_and_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert parse_generation_models(" ollama:qwen3:8b-q4_K_M, openrouter:vendor/model-1 ,,ollama:qwen3:8b-q4_K_M") == (
        LOCAL, GenerationModel("openrouter", "vendor/model-1"))
    for bad in ("openai:gpt", "openrouter:", "openrouter:https://evil.example/x", "openrouter:a b", "qwen3"):
        with pytest.raises(RuntimeError):
            parse_generation_models(bad)
    for name in ("GENERATION_MODELS", "GENERATION_DEFAULT_MODEL", "GENERATION_WRITER_MODEL", "GENERATION_ASSISTANT_MODEL",
                 "GENERATION_MONTHLY_BUDGET_USD", "GENERATION_MAX_COST_USD", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    empty = get_generation_settings()
    assert (empty.models, empty.default_model, empty.cloud_configured) == ((), None, False)
    assert (empty.monthly_budget_usd, empty.max_cost_per_generation_usd) == (Decimal("5.00"), Decimal("0.25"))
    monkeypatch.setenv("GENERATION_MODELS", "openrouter:vendor/paid,ollama:qwen3:8b-q4_K_M")
    assert get_generation_settings().default_model == LOCAL.id  # never a paid model implicitly
    monkeypatch.setenv("GENERATION_MODELS", "openrouter:vendor/paid")
    assert get_generation_settings().default_model is None
    monkeypatch.setenv("GENERATION_DEFAULT_MODEL", "openrouter:vendor/other")
    with pytest.raises(RuntimeError):
        get_generation_settings()
    monkeypatch.setenv("GENERATION_DEFAULT_MODEL", "openrouter:vendor/paid")
    assert get_generation_settings().default_model == "openrouter:vendor/paid"  # only when explicitly chosen
    monkeypatch.setenv("GENERATION_MONTHLY_BUDGET_USD", "-1")
    with pytest.raises(RuntimeError):
        get_generation_settings()
    monkeypatch.setenv("GENERATION_MONTHLY_BUDGET_USD", "NaN")
    with pytest.raises(RuntimeError):
        get_generation_settings()


def test_the_api_key_is_never_in_reprs_or_errors() -> None:
    assert KEY not in repr(SETTINGS) and KEY not in repr(build_generation_provider(SETTINGS, CHEAP).__dict__["_settings"])
    body = json.dumps({"error": {"code": 401, "message": f"bad key {KEY}", "metadata": {"raw": KEY}}}).encode()
    assert KEY not in str(http_error(401, body)) and "bad key" not in str(http_error(401, body))


# --- Provider ---


class FakeOpener:
    def __init__(self, outcome: bytes | Exception) -> None:
        self.outcome, self.requests = outcome, []

    def __call__(self, req: Any, timeout: float) -> Any:
        self.requests.append((req, timeout))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return io.BytesIO(self.outcome)


COMPLETION = {"id": "gen-abc", "choices": [{"finish_reason": "stop", "message": {"content": '{"text": "hi"}'}}],
              "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.000123,
                        "completion_tokens_details": {"reasoning_tokens": 0}}}


def test_openrouter_requests_use_the_fixed_endpoint_and_routing_policy() -> None:
    opener = FakeOpener(json.dumps(COMPLETION).encode())
    extra = {"provider": {"data_collection": "deny", "require_parameters": True, "max_price": {"prompt": "1", "completion": "2"}}}
    reply = build_generation_provider(SETTINGS, CHEAP, opener).complete(MESSAGES, response_format=SCHEMA, extra=extra)
    req, timeout = opener.requests[0]
    assert req.full_url == "https://openrouter.ai/api/v1/chat/completions" and timeout == 300
    assert req.get_header("Authorization") == f"Bearer {KEY}"
    sent = json.loads(req.data)
    assert sent == {"provider": extra["provider"], "model": "example/cheap-model", "messages": MESSAGES, "max_tokens": 1000,
                    "response_format": SCHEMA}  # no tools, no `models` fallback list
    assert reply == ModelReply('{"text": "hi"}', [], 10, 5, Decimal("0.000123"), "stop", "gen-abc", reasoning_tokens=0)


def test_ollama_requests_stay_local_without_a_key() -> None:
    opener = FakeOpener(json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode())
    build_generation_provider(SETTINGS, LOCAL, opener).complete(MESSAGES, response_format=SCHEMA)
    req, _ = opener.requests[0]
    assert req.full_url == "http://ollama:11434/v1/chat/completions" and req.get_header("Authorization") is None
    assert "provider" not in json.loads(req.data)


@pytest.mark.parametrize("status, body, reason", [
    (401, {"error": {"code": 401, "message": "No auth"}}, "auth"),
    (402, {"error": {"code": 402, "message": "Insufficient credits"}}, "credits"),
    (402, {"error": {"code": 402, "message": "x", "metadata": {"limit_source": "openrouter_key_limit"}}}, "spending_limit"),
    (403, {"error": {"code": 403, "message": "x", "metadata": {"limit_source": "openrouter_key_limit", "scope": "key_limit"}}}, "spending_limit"),
    (403, {"error": {"code": 403, "message": "flagged", "metadata": {"reasons": ["x"]}}}, "forbidden"),
    (429, {"error": {"code": 429, "message": "slow down"}}, "rate_limited"),
    (503, {"error": {"code": 503, "message": "There is no available model provider that meets your routing requirements"}}, "no_provider"),
    (524, b"<html>timeout</html>", "timeout"),
    (500, b"not json", "http_error"),
])
def test_provider_http_errors_are_classified_without_their_bodies(status: int, body: Any, reason: str) -> None:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    opener = FakeOpener(urllib.error.HTTPError("https://openrouter.ai", status, "x", {}, io.BytesIO(raw)))
    with pytest.raises(ProviderError) as exc:
        build_generation_provider(SETTINGS, CHEAP, opener).complete(MESSAGES)
    assert (exc.value.kind, exc.value.status, exc.value.reason) == ("provider_http_error", status, reason)
    assert str(exc.value) == f"Provider returned HTTP {status}"


@pytest.mark.parametrize("raw", [
    {"id": "gen-x", "error": {"code": 502, "message": "upstream failed"}, "usage": {"cost": 0.0004}},
    {"choices": [{"finish_reason": "error", "error": {"code": 500, "message": "x"}, "message": {"content": "partial"}}],
     "usage": {"cost": "0.0004"}},
])
def test_errors_inside_a_200_response_keep_their_reported_cost(raw: dict) -> None:
    with pytest.raises(ProviderError) as exc:
        parse_chat_completion(json.dumps(raw).encode())
    assert exc.value.kind == "provider_error" and exc.value.reply.cost_usd == Decimal("0.0004")
    assert "upstream" not in str(exc.value) and "partial" not in str(exc.value)


@pytest.mark.parametrize("cost", [-1, "abc", True, None, "NaN", "Infinity", {"usd": 1}])
def test_invalid_or_missing_costs_are_not_reported(cost: object) -> None:
    raw = {"choices": [{"message": {"content": "x"}}], "usage": {"cost": cost}}
    assert parse_chat_completion(json.dumps(raw).encode()).cost_usd is None


# --- Pricing ---


def test_model_prices_are_parsed_conservatively() -> None:
    raw = {"data": [
        {"id": "a/ok", "pricing": {"prompt": "0.000001", "completion": "0.000002", "request": "0", "internal_reasoning": "0.000005"},
         "supported_parameters": ["tools", "structured_outputs", "reasoning"]},
        {"id": "a/free", "pricing": {"prompt": "0", "completion": "0"}, "supported_parameters": ["response_format"]},
        {"id": "a/router", "pricing": {"prompt": "-1", "completion": "-1"}},
        {"id": "a/missing", "pricing": {"prompt": "0.000001"}},
        {"id": "a/number", "pricing": {"prompt": 0.000001, "completion": "0.000001"}},
        {"id": "a/plain", "pricing": {"prompt": "0.000001", "completion": "0.000001"}},
    ]}
    prices = pricing.parse_models(json.dumps(raw).encode())
    assert set(prices) == {"a/ok", "a/free", "a/plain"}
    assert prices["a/ok"].completion == Decimal("0.000005") and prices["a/ok"].structured_outputs  # reasoning price counts
    assert prices["a/free"].structured_outputs and not prices["a/plain"].structured_outputs
    assert prices["a/ok"].reasoning and not prices["a/free"].reasoning
    assert pricing.max_price(prices["a/ok"]) == {"prompt": "1", "completion": "5"}  # USD per million tokens
    with pytest.raises(pricing.PricingUnavailableError):
        pricing.parse_models(b"<html>")


def test_price_catalog_fetches_without_credentials_caches_and_refuses_unknown_models() -> None:
    raw = json.dumps({"data": [{"id": "a/ok", "pricing": {"prompt": "0.000001", "completion": "0.000002"}}]}).encode()
    clock = [0.0]
    opener = FakeOpener(raw)
    catalog = pricing.PriceCatalog(opener, ttl_seconds=60, clock=lambda: clock[0])
    assert catalog.price("a/ok").prompt == Decimal("0.000001")
    catalog.price("a/ok")
    assert len(opener.requests) == 1  # cached
    req, _ = opener.requests[0]
    assert req.full_url == "https://openrouter.ai/api/v1/models" and req.get_header("Authorization") is None
    with pytest.raises(pricing.PricingUnavailableError):
        catalog.price("a/unknown")
    clock[0] = 61
    catalog.price("a/ok")
    assert len(opener.requests) == 2  # refreshed: prices change
    for failure in (urllib.error.URLError("down"), http.client.IncompleteRead(b"{\"data\": ["), TimeoutError(),
                    urllib.error.HTTPError("https://openrouter.ai", 500, "x", {}, io.BytesIO(b""))):
        with pytest.raises(pricing.PricingUnavailableError):
            pricing.PriceCatalog(FakeOpener(failure)).price("a/ok")


def test_worst_case_estimate_covers_every_output_token() -> None:
    price = PRICES[CHEAP.model]
    tokens = pricing.estimate_prompt_tokens({"messages": MESSAGES})
    assert tokens > len(json.dumps(MESSAGES)) / 4  # well above a typical tokenizer's count
    assert pricing.worst_case_cost(price, tokens, 1000) == price.prompt * tokens + Decimal("0.002")


# --- Metered calls and the ledger ---


def test_reported_cost_replaces_the_reservation(factory: Callable[[], Session], db_session: Session) -> None:
    provider, result = call(factory, [ok("0.0012")])
    assert result.data == {"text": "A fictional summary."}
    [run] = runs(db_session)
    assert (run.status, run.cost_status, run.reported_cost_usd, run.provider, run.kind) == (
        "succeeded", "reported", Decimal("0.0012"), "openrouter", "test_generation")
    assert run.estimated_cost_usd > Decimal("0.0012") and run.provider_request_id == "gen-1"
    assert (run.input_tokens, run.output_tokens) == (120, 40)
    routing = provider.requests[0]["extra"]["provider"]
    assert routing == {"data_collection": "deny", "require_parameters": True, "max_price": {"prompt": "1", "completion": "2"}}
    assert provider.requests[0]["response_format"] == SCHEMA and provider.requests[0]["tools"] == []
    assert ai_usage.totals(db_session).reported == Decimal("0.0012")


def test_reasoning_is_capped_at_half_the_output_limit_for_reasoning_models(factory: Callable[[], Session]) -> None:
    # Unbounded thinking once used all 12,000 output tokens and left nothing for the answer (truncated).
    plain, _ = call(factory, [ok()])
    assert "reasoning" not in plain.requests[0]["extra"]  # a model without the parameter: never sent (require_parameters)
    thinking = FakeCatalog({CHEAP.model: replace(PRICES[CHEAP.model], reasoning=True)})
    provider, _ = call(factory, [ok()], catalog=thinking)
    assert provider.requests[0]["extra"]["reasoning"] == {"max_tokens": 500}  # max_output_tokens 1000


def test_zdr_is_requested_when_required(factory: Callable[[], Session]) -> None:
    provider, _ = call(factory, [ok()], settings=replace(SETTINGS, require_zdr=True))
    assert provider.requests[0]["extra"]["provider"]["zdr"] is True


@pytest.mark.parametrize("outcome, cost_status, error_reason", [
    (ok(cost=None), "assumed", None),  # success without a reported cost: the estimate stays charged
    (ok(cost="0.0007", finish="length"), "reported", "truncated"),
    (ok(cost=None, finish="length"), "assumed", "truncated"),
    (ok(cost=None, content="not json"), "assumed", "invalid_response"),
    (ProviderError("timeout", "Provider timed out after 300s"), "assumed", "timeout"),
    (ProviderError("provider_connection_error", "Connection to the AI provider failed"), "assumed", "provider_connection_error"),
    (http_error(500), "assumed", "http_error"),
    (http_error(524), "assumed", "timeout"),
    (http_error(401), "none", "auth"),
    (http_error(402), "none", "credits"),
    (http_error(403, b'{"error": {"metadata": {"limit_source": "openrouter_key_limit"}}}'), "none", "spending_limit"),
    (http_error(429), "none", "rate_limited"),
    (http_error(503), "none", "no_provider"),
    (ProviderError("provider_error", "x", reason="provider_error", reply=ok(cost="0.0003", finish="error")), "reported", "provider_error"),
    (RuntimeError("boom with fictional prompt text"), "assumed", "internal_error"),
])
def test_failures_are_accounted_conservatively(factory: Callable[[], Session], db_session: Session, outcome: Any,
                                               cost_status: str, error_reason: str | None,
                                               caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    if error_reason is None:
        call(factory, [outcome])
    else:
        with pytest.raises(ProviderError) as exc:
            call(factory, [outcome])
        assert exc.value.reason == error_reason
    [run] = runs(db_session)
    assert run.cost_status == cost_status and run.status == ("succeeded" if error_reason is None else "failed")
    assert (run.error_type or None) == error_reason
    assert "fictional" not in caplog.text and "Jordan" not in caplog.text and KEY not in caplog.text
    if error_reason:
        assert "Jordan" not in (run.error or "") and "fictional" not in (run.error or "")
        assert ai_usage.describe(exc.value)


@pytest.mark.parametrize("model, settings, catalog, error", [
    (GenerationModel("openrouter", "not/allowlisted"), SETTINGS, FakeCatalog(), ai_usage.ModelNotAllowedError),
    (CHEAP, replace(SETTINGS, openrouter_api_key=""), FakeCatalog(), ai_usage.CloudNotConfiguredError),
    (CHEAP, SETTINGS, FakeCatalog({}), pricing.PricingUnavailableError),
    (CHEAP, SETTINGS, FakeCatalog({CHEAP.model: replace(PRICES[CHEAP.model], structured_outputs=False)}),
     ai_usage.StructuredOutputUnsupportedError),
    (DEAR, SETTINGS, FakeCatalog(), ai_usage.CostCapExceededError),
])
def test_refusals_happen_before_any_request_or_reservation(factory: Callable[[], Session], db_session: Session,
                                                           model: GenerationModel, settings: GenerationSettings,
                                                           catalog: FakeCatalog, error: type) -> None:
    with pytest.raises(error) as exc:
        call(factory, [ok()], model=model, settings=settings, catalog=catalog)
    assert KEY not in str(exc.value)
    assert runs(db_session) == []


def test_local_models_cost_nothing_and_need_no_key_or_price(factory: Callable[[], Session], db_session: Session) -> None:
    catalog = FakeCatalog({})
    provider, result = call(factory, [ok(cost=None)], model=LOCAL, settings=replace(SETTINGS, openrouter_api_key=""),
                            catalog=catalog)
    assert result.data and catalog.calls == 0 and provider.requests[0]["extra"] is None
    [run] = runs(db_session)
    assert (run.provider, run.cost_status, run.estimated_cost_usd) == ("ollama", "none", None)
    assert ai_usage.totals(db_session).committed == 0


def test_monthly_budget_counts_reported_assumed_and_reserved_amounts(factory: Callable[[], Session], db_session: Session) -> None:
    tight = replace(SETTINGS, monthly_budget_usd=Decimal("0.005"))
    call(factory, [ok("0.002")], settings=tight)  # reported: 0.002
    with pytest.raises(ProviderError):
        call(factory, [ProviderError("timeout", "Provider timed out")], settings=tight)  # assumed: ~0.0021 estimate
    with pytest.raises(ai_usage.MonthlyBudgetExceededError) as exc:
        call(factory, [ok()], settings=tight)  # a third worst case (~0.0021) no longer fits
    assert "$0.005" in str(exc.value)
    assert len(runs(db_session)) == 2
    summary = ai_usage.usage_summary(db_session, tight, JAN)
    assert summary["reported_spent_usd"] == Decimal("0.002") and summary["estimated_spent_usd"] > 0
    assert summary["remaining_usd"] == tight.monthly_budget_usd - summary["reported_spent_usd"] - summary["estimated_spent_usd"]


def test_months_are_utc_calendar_months(factory: Callable[[], Session], db_session: Session) -> None:
    tight = replace(SETTINGS, monthly_budget_usd=Decimal("0.003"))
    late_january = datetime(2027, 1, 31, 23, 59, tzinfo=timezone.utc)
    call(factory, [ok("0.002")], settings=tight, now=late_january)
    with pytest.raises(ai_usage.MonthlyBudgetExceededError):
        call(factory, [ok()], settings=tight, now=datetime(2027, 1, 31, 23, 59, 59, tzinfo=timezone.utc))
    # 00:30 on 1 February in UTC is still 31 January in New York: UTC decides.
    feb = datetime(2027, 2, 1, 0, 30, tzinfo=timezone.utc)
    call(factory, [ok("0.002")], settings=tight, now=feb)
    assert ai_usage.usage_summary(db_session, tight, feb)["month"] == "2027-02"
    assert ai_usage.usage_summary(db_session, tight, feb)["reported_spent_usd"] == Decimal("0.002")
    assert ai_usage.month_window(datetime(2027, 12, 31, 23, tzinfo=timezone.utc))[1] == datetime(2028, 1, 1, tzinfo=timezone.utc)


def test_follow_up_calls_share_the_per_generation_cap(factory: Callable[[], Session], db_session: Session) -> None:
    capped = replace(SETTINGS, max_cost_per_generation_usd=Decimal("0.004"))
    operation = uuid.uuid4()
    call(factory, [ok("0.0019")], settings=capped, operation_id=operation)  # first call fits (~0.0021 worst case)
    with pytest.raises(ai_usage.CostCapExceededError):
        call(factory, [ok()], settings=capped, operation_id=operation)  # 0.0019 + ~0.0021 > 0.004
    call(factory, [ok()], settings=capped, operation_id=uuid.uuid4())  # another generation has its own cap
    assert len(runs(db_session)) == 2


def test_stale_reservations_stay_charged(factory: Callable[[], Session], db_session: Session) -> None:
    run_id = ai_usage.reserve(factory, SETTINGS, CHEAP, kind="test_generation", estimate=Decimal("0.01"),
                              now=datetime(2027, 1, 10, tzinfo=timezone.utc))
    call(factory, [ok()])  # a later reservation sweeps it
    stale = db_session.get(AgentRun, run_id)
    db_session.refresh(stale)
    assert (stale.status, stale.cost_status, stale.error_type) == ("failed", "assumed", "abandoned")
    assert ai_usage.totals(db_session).estimated == Decimal("0.01")


def test_ledger_constraints(db_session: Session) -> None:
    base = dict(kind="x", status="running", provider="openrouter", model="m", steps=0, tool_calls=[])
    for values in ({"cost_status": "reserved"}, {"cost_status": "reported"}, {"cost_status": "assumed"},
                   {"cost_status": "free"}, {"cost_status": "reported", "reported_cost_usd": Decimal("-0.01")},
                   {"cost_status": "reserved", "estimated_cost_usd": Decimal(1), "status": "succeeded"}):
        with pytest.raises(IntegrityError):
            db_session.add(AgentRun(id=uuid.uuid4(), **{**base, **values}))
            db_session.flush()
        db_session.rollback()


def test_concurrent_reservations_cannot_overspend(engine: Engine) -> None:
    """Five simultaneous reservations of $0.02 against a $0.05 budget: exactly two fit."""
    settings = replace(SETTINGS, monthly_budget_usd=Decimal("0.05"))
    when = datetime(2031, 6, 15, tzinfo=timezone.utc)  # a month no other test uses
    barrier, results = threading.Barrier(5), []

    def attempt() -> None:
        barrier.wait()
        try:
            results.append(ai_usage.reserve(lambda: Session(engine), settings, CHEAP, kind="race_test",
                                            estimate=Decimal("0.02"), now=when))
        except ai_usage.MonthlyBudgetExceededError as exc:
            results.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(5)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        assert sum(isinstance(r, uuid.UUID) for r in results) == 2, results
        with Session(engine) as s:
            assert ai_usage.totals(s, since=when.replace(day=1)).reserved == Decimal("0.04")
    finally:
        with Session(engine) as s:
            s.execute(delete(AgentRun).where(AgentRun.kind == "race_test"))
            s.commit()


# --- Job matching is unaffected ---


def test_generation_usage_never_consumes_the_matching_quota(client: TestClient, db_session: Session, use_ai: Any,
                                                             job_id: str, factory: Callable[[], Session]) -> None:
    for _ in range(3):
        call(factory, [ok()], now=datetime.now(timezone.utc))
    use_ai(happy_script(job_id), max_runs_per_day=1)
    assert post_match(client, job_id).status_code == 201  # three generation runs today, still one matching run allowed
    assert post_match(client, job_id, force=True).status_code == 429  # and matching's own limit still applies


# --- Status API ---


@pytest.fixture
def status(client: TestClient) -> Iterator[Callable[[GenerationSettings], dict]]:
    def get(settings: GenerationSettings) -> dict:
        app.dependency_overrides[get_generation_settings] = lambda: settings
        r = client.get("/api/ai/generation")
        assert r.status_code == 200, r.text
        assert KEY not in r.text
        return r.json()
    yield get
    app.dependency_overrides.pop(get_generation_settings, None)


def test_status_without_any_configuration(status: Callable[[GenerationSettings], dict]) -> None:
    s = status(GenerationSettings())
    assert (s["cloud_configured"], s["default_model"], s["models"]) == (False, None, [])
    assert s["budget"]["monthly_budget_usd"] == "5.00" and s["budget"]["remaining_usd"] == "5.00"
    assert s["privacy"]["data_collection"] == "deny" and "never logs" in s["privacy"]["disclosure"]


def test_status_lists_models_availability_and_spending(status: Callable[[GenerationSettings], dict],
                                                        factory: Callable[[], Session]) -> None:
    local_only = status(replace(SETTINGS, openrouter_api_key=""))
    assert [(m["id"], m["local"], m["available"]) for m in local_only["models"]] == [
        (LOCAL.id, True, True), (CHEAP.id, False, False), (DEAR.id, False, False)]
    call(factory, [ok("0.0012")], now=datetime.now(timezone.utc))
    s = status(SETTINGS)
    assert s["cloud_configured"] is True and all(m["available"] for m in s["models"])
    assert Decimal(s["budget"]["reported_spent_usd"]) == Decimal("0.0012")
    assert Decimal(s["budget"]["remaining_usd"]) == Decimal("5.00") - Decimal("0.0012")


# --- Pricing units at every boundary (catalog USD/token, routing USD/million tokens, ledger USD) ---

TENTH = pricing.ModelPrice(Decimal("0.00000010"), Decimal("0.00000040"), Decimal(0), True)  # $0.10 / $0.40 per M tokens


def test_catalog_prices_are_usd_per_token_and_parsed_exactly() -> None:
    raw = {"data": [{"id": "a/tenth", "pricing": {"prompt": "0.00000010", "completion": "0.00000040"},
                     "supported_parameters": ["structured_outputs"]}]}
    assert pricing.parse_models(json.dumps(raw).encode())["a/tenth"] == TENTH


@pytest.mark.parametrize("per_token, per_million", [
    ("0.00000010", "0.1"), ("0.00000040", "0.4"), ("0.000000015", "0.015"), ("0.00006", "60"), ("0", "0"),
    ("0.000001", "1"), ("0.0000025", "2.5"),
])
def test_routing_ceilings_are_usd_per_million_tokens(per_token: str, per_million: str) -> None:
    price = pricing.ModelPrice(Decimal(per_token), Decimal(per_token), Decimal(0), True)
    assert pricing.max_price(price) == {"prompt": per_million, "completion": per_million}  # plain decimals, no exponent


def test_the_request_carries_per_million_ceilings_and_the_ledger_per_token_usd(factory: Callable[[], Session],
                                                                               db_session: Session) -> None:
    provider, _ = call(factory, [ok("0.000123")], catalog=FakeCatalog({CHEAP.model: TENTH}),
                       settings=replace(SETTINGS, max_output_tokens=4000))
    assert provider.requests[0]["extra"]["provider"]["max_price"] == {"prompt": "0.1", "completion": "0.4"}
    [run] = runs(db_session)
    prompt_tokens = pricing.estimate_prompt_tokens({"messages": MESSAGES, "response_format": SCHEMA})
    # USD: tokens x USD/token, never scaled by a million (4000 output tokens at $0.40/M = $0.0016).
    expected = ai_usage.ceil_usd(Decimal("0.00000010") * prompt_tokens + Decimal("0.0016"))
    assert run.estimated_cost_usd == expected and expected < Decimal("0.002")
    assert run.reported_cost_usd == Decimal("0.000123")  # usage.cost recorded as USD, unscaled


def test_worst_case_estimate_in_usd() -> None:
    assert pricing.worst_case_cost(TENTH, 1000, 4000) == Decimal("0.0017")  # 1000 x $0.10/M + 4000 x $0.40/M
    with_request = replace(TENTH, request=Decimal("0.0005"))
    assert pricing.worst_case_cost(with_request, 1000, 4000) == Decimal("0.0022")


@pytest.mark.parametrize("cost, usd", [(0.000123, "0.000123"), (1.5e-05, "0.000015"), ("0.0012", "0.0012"), (0, "0")])
def test_usage_cost_is_usd_credits(cost: object, usd: str) -> None:
    raw = {"choices": [{"message": {"content": "{}"}}], "usage": {"cost": cost}}
    assert parse_chat_completion(json.dumps(raw).encode()).cost_usd == Decimal(usd)


def test_sub_micro_amounts_round_up_never_down(factory: Callable[[], Session], db_session: Session) -> None:
    """The ledger stores 6 decimal places; PostgreSQL alone would round $0.0000004 to $0 and under-count."""
    assert ai_usage.ceil_usd(Decimal("0.0000004")) == Decimal("0.000001")
    assert ai_usage.ceil_usd(Decimal("0.0000012345")) == Decimal("0.000002")
    assert ai_usage.ceil_usd(Decimal("0.0017")) == Decimal("0.0017")
    call(factory, [ok("0.0000004")])
    run_id = ai_usage.reserve(factory, SETTINGS, CHEAP, kind="test_generation", estimate=Decimal("0.0000012345"), now=JAN)
    by_status = {r.cost_status: r for r in runs(db_session)}
    assert by_status["reported"].reported_cost_usd == Decimal("0.000001")
    assert by_status["reserved"].id == run_id and by_status["reserved"].estimated_cost_usd == Decimal("0.000002")


# --- Diagnostics of structured calls (no content stored) ---


def test_reasoning_effort_replaces_the_token_budget_when_configured(factory: Callable[[], Session]) -> None:
    thinking = FakeCatalog({CHEAP.model: replace(PRICES[CHEAP.model], reasoning=True)})
    provider, _ = call(factory, [ok()], catalog=thinking, settings=replace(SETTINGS, reasoning_effort="low"))
    assert provider.requests[0]["extra"]["reasoning"] == {"effort": "low"}


def test_reasoning_tokens_and_native_finish_reason_are_parsed() -> None:
    raw = {"choices": [{"finish_reason": "stop", "native_finish_reason": "end_turn", "message": {"content": "{}"}}],
           "usage": {"prompt_tokens": 10, "completion_tokens": 900, "completion_tokens_details": {"reasoning_tokens": 700}}}
    reply = parse_chat_completion(json.dumps(raw).encode())
    assert (reply.output_tokens, reply.reasoning_tokens, reply.native_finish_reason) == (900, 700, "end_turn")


def test_a_schema_failure_records_which_fields_failed_never_the_content(factory: Callable[[], Session],
                                                                       db_session: Session) -> None:
    from pydantic import BaseModel, Field

    class Out(BaseModel):
        text: str = Field(max_length=5)

    secret = "Jordan Sample's fictional accomplishment that is far too long"
    reply = replace(ok(content=json.dumps({"text": secret})), reasoning_tokens=30)
    with pytest.raises(ProviderError) as exc:
        call(factory, [reply], validate=Out.model_validate)
    assert exc.value.kind == "invalid_response"
    run = runs(db_session)[-1]
    assert run.diagnostics["validation_errors"] == [{"loc": "text", "type": "string_too_long", "limit": {"max_length": 5}}]
    assert run.diagnostics["reasoning_tokens"] == 30 and run.diagnostics["completion_tokens"] == 40
    assert "Jordan" not in json.dumps(run.diagnostics) and "Jordan" not in (run.error or "")


def test_invalid_json_records_the_position_and_a_success_records_token_use(factory: Callable[[], Session],
                                                                          db_session: Session) -> None:
    with pytest.raises(ProviderError):
        call(factory, [ok(content='{"text": "Jordan Sample')])
    failed = runs(db_session)[-1]
    assert failed.diagnostics["json"] == "invalid" and "Jordan" not in json.dumps(failed.diagnostics)
    call(factory, [ok()])
    done = next(r for r in runs(db_session) if r.status == "succeeded")  # same transaction: started_at ties
    assert done.diagnostics == {"finish_reason": "stop", "completion_tokens": 40, "answer_chars": 32}
