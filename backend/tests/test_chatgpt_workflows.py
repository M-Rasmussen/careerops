"""Résumé generation, revision, correction and the Career assistant through the ChatGPT plan: the real account and
ChatGPTSubscriptionProvider against a mocked OpenAI (no network). Configured task models and reasoning per task, the
persistent request ceiling, accounting separate from metered spending, a usage limit or deadline that stops the
operation without a retry or a paid fallback, and the previous résumé kept. OpenRouter stays configured (as in the
live setup) and must never be called. Fictional profile only."""
import dataclasses
import json
import uuid
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import resume_versions
from app.agent.bounded_http import DeadlineExceeded
from app.api.document_drafts import get_generation_provider, get_price_catalog
from app.config import ChatGPTSettings, GenerationModel, GenerationSettings, get_generation_settings
from app.main import app
from app.models import AgentRun, DocumentDraft
from app.services import ai_usage, resume_preparation
from tests.test_ai_usage import CHEAP, SETTINGS, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import new_draft, ok
from tests.test_chatgpt_subscription import (RESPONSES_URL, FakeOpenAI, account, clock, completed, connected,  # noqa: F401
                                             deltas, fake, http_error, sse)
from tests.test_conversations import url as chat_url
from tests.test_hiring_review import BETTER, WRITTEN, current, fake_layout, overflow, prep
from tests.test_resume_assistant import prep_url
from tests.test_resume_evidence_review import profile
from tests.test_resume_v8 import change

WRITER = GenerationModel("chatgpt", "gpt-6.2-sol")
ASSISTANT = GenerationModel("chatgpt", "gpt-6-luna")
USAGE_LIMIT = {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}


class NoPaidCalls:
    """The price list of a paid provider: any lookup means CareerOps was about to call OpenRouter."""

    def price(self, model: str) -> Any:
        raise AssertionError(f"OpenRouter price requested for {model}: a paid fallback")


@pytest.fixture
def chatgpt_settings(tmp_path: Any) -> ChatGPTSettings:  # the account and the generation settings share these
    return ChatGPTSettings(state_dir=str(tmp_path / "chatgpt"), applicant_data_enabled=True, deadline_seconds=240,
                           max_output_chars=60_000, max_requests_per_day=20,
                           writer_reasoning_effort="medium", assistant_reasoning_effort="low")


@pytest.fixture
def plan(client: TestClient, fake: FakeOpenAI, connected: Any, chatgpt_settings: ChatGPTSettings,  # noqa: F811
         monkeypatch: pytest.MonkeyPatch) -> Iterator[GenerationSettings]:
    """The live configuration's shape: ChatGPT writer and assistant, OpenRouter still allowlisted (and configured)."""
    fake.models[1]["supported_reasoning_levels"] = [{"effort": "low"}, {"effort": "medium"}]
    settings = dataclasses.replace(SETTINGS, models=SETTINGS.models + (WRITER, ASSISTANT), default_model=CHEAP.id,
                                   writer_model=WRITER.id, assistant_model=ASSISTANT.id, reasoning_effort="low",
                                   chatgpt=chatgpt_settings)

    def paid(*_: Any, **__: Any) -> Any:
        raise AssertionError("an OpenRouter/Ollama provider was built: a fallback")
    monkeypatch.setattr(ai_usage, "build_generation_provider", paid)
    app.dependency_overrides[get_generation_settings] = lambda: settings
    app.dependency_overrides[get_generation_provider] = lambda: None  # the real provider for the configured model
    app.dependency_overrides[get_price_catalog] = lambda: NoPaidCalls()
    yield settings


def said(output: dict) -> list[bytes]:
    text = json.dumps(output)
    return sse(*deltas(text), completed(text))


def chat(text: str, resume_change: dict | None = None) -> list[bytes]:
    return said({"reply": text, "remember": [], "withdraw": [], "projects": [], "resume_change": resume_change,
                 "cover_letter_change": None, "write_resume_now": False})


def work(factory: Callable[[], Session], settings: GenerationSettings) -> bool:  # noqa: F811
    return resume_preparation.run_next(factory, settings, catalog=NoPaidCalls())  # type: ignore[arg-type]


def start(client: TestClient) -> str:
    profile(client)
    app_id = new_draft(client, "Example Health")
    ok(client.post(prep_url(app_id), json={}), 202)  # no model chosen: the configured writer is used
    return app_id


def runs(factory: Callable[[], Session]) -> list[AgentRun]:  # noqa: F811
    with factory() as session:
        return list(session.scalars(select(AgentRun).order_by(AgentRun.started_at)))


def revise(factory: Callable[[], Session], settings: GenerationSettings, app_id: str, *requests: dict) -> None:  # noqa: F811
    with factory() as session:
        for r in requests:
            resume_preparation.request(session, settings, uuid.UUID(app_id), task="revise", change=r, start=False)
        resume_preparation.request(session, settings, uuid.UUID(app_id), task="generate")


def test_a_fresh_resume_is_written_by_the_configured_plan_model_with_its_reasoning(
        client: TestClient, factory: Callable[[], Session], fake: FakeOpenAI, plan: GenerationSettings) -> None:  # noqa: F811
    app_id = start(client)
    fake.script = [said(WRITTEN)]
    assert work(factory, plan) and not work(factory, plan)

    row, draft = prep(factory, app_id), current(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 1 and draft.model_id == WRITER.id
    assert draft.prompt_version == resume_versions.PROMPT_VERSION
    [sent] = fake.requests
    body = sent["body"]
    assert body["model"] == "gpt-6.2-sol" and body["reasoning"] == {"effort": "medium"}
    assert body["stream"] is True and body["store"] is False
    assert body["text"]["format"]["type"] == "json_schema" and body["text"]["format"]["strict"] is True
    assert "Sam" not in json.dumps(body)  # no contact details (the header is added at rendering)

    # Accounting: one plan request, no metered cost; the OpenRouter budget is untouched.
    [run] = runs(factory)
    assert (run.provider, run.model, run.kind, run.cost_status) == ("chatgpt", "gpt-6.2-sol", "resume_generation", "none")
    assert run.estimated_cost_usd is None and run.reported_cost_usd is None
    assert ok(client.get("/api/ai/chatgpt"))["requests_today"] == 1
    budget = ok(client.get("/api/ai/generation"))["budget"]
    assert Decimal(budget["reported_spent_usd"]) == Decimal(budget["estimated_spent_usd"]) == Decimal(budget["reserved_usd"]) == 0


def test_the_status_reports_each_tasks_model_provider_and_reasoning(client: TestClient, plan: GenerationSettings) -> None:
    status = ok(client.get("/api/ai/generation"))
    assert status["tasks"] == {
        "writer": {"model": WRITER.id, "provider": "chatgpt", "reasoning_effort": "medium", "fixed": True},
        "assistant": {"model": ASSISTANT.id, "provider": "chatgpt", "reasoning_effort": "low", "fixed": True}}
    assert {m["id"]: m["available"] for m in status["models"]}[WRITER.id] is True


def test_a_revision_and_its_one_correction_use_the_plan_writer_within_the_ceiling(
        client: TestClient, factory: Callable[[], Session], fake: FakeOpenAI, plan: GenerationSettings,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch) -> None:
    app_id = start(client)
    fake.script = [said(WRITTEN)]
    work(factory, plan)
    first = prep(factory, app_id).draft_id

    revise(factory, plan, app_id, change("Lead with the Bank work."))
    fake_layout(monkeypatch, overflow(2, 3), overflow(1))  # the revision overflows: one correction
    fake.script = [said(WRITTEN), said(BETTER)]
    assert work(factory, plan) and not work(factory, plan)

    row, final = prep(factory, app_id), current(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 2 and row.requests == []
    assert final.prompt_version == "resume-correct-v1" and final.model_id == WRITER.id
    with factory() as session:
        candidate = session.scalars(select(DocumentDraft).where(DocumentDraft.prompt_version == "resume-revise-v6")).one()
    assert candidate.revision_of == first and candidate.model_id == WRITER.id
    assert [r["body"]["model"] for r in fake.requests] == ["gpt-6.2-sol"] * 3
    assert all(r["body"]["reasoning"] == {"effort": "medium"} for r in fake.requests)
    assert [r.provider for r in runs(factory)] == ["chatgpt"] * 3


def test_the_assistant_replies_with_its_model_and_records_pending_changes_without_writing(
        client: TestClient, factory: Callable[[], Session], fake: FakeOpenAI, plan: GenerationSettings) -> None:  # noqa: F811
    app_id = start(client)
    fake.script = [said(WRITTEN)]
    work(factory, plan)
    calls = len(fake.requests)

    fake.script = [chat("I'll record that.", {"instruction": "Lead with the Bank work.", "checklist": [
        {"action": "edit", "where": "experience", "old": "", "new": "Lead with the Bank work", "optional": False}]})]
    conversation = ok(client.post(chat_url(app_id, "/messages"), json={"model": CHEAP.id,  # the configured model wins
                                                                       "content": "Please lead with the Bank work."}))
    reply = conversation["messages"][-1]
    assert reply["role"] == "assistant" and reply["model_id"] == ASSISTANT.id and "I'll record that." in reply["content"]
    sent = fake.requests[-1]["body"]
    assert len(fake.requests) == calls + 1 and sent["model"] == "gpt-6-luna" and sent["reasoning"] == {"effort": "low"}
    row = prep(factory, app_id)
    assert row.status == "ready" and len(row.requests) == 1  # pending: nothing was written
    assert not work(factory, plan) and len(fake.requests) == calls + 1
    assert runs(factory)[-1].kind == "assistant_chat" and runs(factory)[-1].cost_status == "none"


def test_an_exhausted_plan_stops_the_operation_without_retry_or_paid_fallback(
        client: TestClient, factory: Callable[[], Session], fake: FakeOpenAI, plan: GenerationSettings) -> None:  # noqa: F811
    app_id = start(client)
    fake.script = [said(WRITTEN)]
    work(factory, plan)
    before = prep(factory, app_id).draft_id

    revise(factory, plan, app_id, change("Lead with the Bank work."))
    fake.script = [http_error(RESPONSES_URL, 429, USAGE_LIMIT)]
    assert work(factory, plan) and not work(factory, plan)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.draft_id == before and len(row.requests) == 1  # résumé and request kept
    assert "usage limit" in row.error and row.provider_calls == 1  # no retry
    assert len(fake.requests) == 2  # the first résumé + the one refused request
    status = ok(client.get("/api/ai/chatgpt"))
    assert status["paused"] is True
    assert ok(client.get(prep_url(app_id)))["draft_id"] == str(before)

    # Paused: the next attempt is refused before any request (never OpenRouter, never another plan request).
    ok(client.post(prep_url(app_id), json={"task": "generate"}), 202)
    work(factory, plan)
    row = prep(factory, app_id)
    assert row.status == "failed" and "paused" in row.error and row.draft_id == before
    assert len(fake.requests) == 2 and [r.provider for r in runs(factory)] == ["chatgpt", "chatgpt"]

    # The assistant is refused the same way, and the applicant's message is kept.
    refused = client.post(chat_url(app_id, "/messages"), json={"model": ASSISTANT.id, "content": "Shorter summary?"})
    assert refused.status_code == 422 and "paused" in refused.json()["detail"]
    assert len(fake.requests) == 2


def test_a_deadline_fails_the_step_once_and_keeps_the_previous_resume(
        client: TestClient, factory: Callable[[], Session], fake: FakeOpenAI, plan: GenerationSettings) -> None:  # noqa: F811
    app_id = start(client)
    fake.script = [said(WRITTEN)]
    work(factory, plan)
    before = prep(factory, app_id).draft_id

    revise(factory, plan, app_id, change("Lead with the Bank work."))
    fake.script = [(sse(*deltas('{"summary": [')), DeadlineExceeded("deadline"))]
    work(factory, plan)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.draft_id == before and len(row.requests) == 1 and row.provider_calls == 1
    assert "closed the connection" in row.error and "may still have finished" in row.error
    assert len(fake.requests) == 2  # never retried
    run = runs(factory)[-1]
    assert run.error_type == "deadline" and run.diagnostics["cancelled"] == "local"
    assert run.diagnostics["provider_cancellation"] == "unconfirmed" and run.cost_status == "none"


def test_the_daily_ceiling_ends_an_operation_before_any_request(
        client: TestClient, factory: Callable[[], Session], fake: FakeOpenAI, plan: GenerationSettings,  # noqa: F811
        connected: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    settings = dataclasses.replace(plan, chatgpt=dataclasses.replace(plan.chatgpt, max_requests_per_day=1))
    connected.settings = settings.chatgpt  # the same account object (get_account would otherwise build a new one)
    app_id = start(client)
    fake.script = [said(WRITTEN), said(BETTER)]
    fake_layout(monkeypatch, overflow(2, 3))  # a correction would be due, but the ceiling is reached
    work(factory, settings)
    row = prep(factory, app_id)
    assert row.status == "ready" and len(fake.requests) == 1  # the first résumé is kept; no second request
    assert current(factory, app_id).verification["review"]["correction"] == "failed"
    with factory() as session:
        refused = session.scalars(select(DocumentDraft).where(DocumentDraft.status == "failed")).one()
    assert refused.error_type == "chatgpt_daily_limit" and "daily" in refused.error.lower()


def test_openrouter_keeps_its_own_reasoning_setting(factory: Callable[[], Session], plan: GenerationSettings) -> None:  # noqa: F811
    """The ChatGPT task efforts never reach another provider: OpenRouter still gets GENERATION_REASONING_EFFORT."""
    from app.agent import pricing
    from app.agent.provider import ModelReply

    class Recorder:
        extra: dict | None = None

        def complete(self, messages: Any, tools: Any = (), *, response_format: Any = None, extra: Any = None) -> ModelReply:
            Recorder.extra = extra
            return ModelReply(content="{}", input_tokens=1, output_tokens=1, cost_usd=Decimal("0.0001"), finish_reason="stop")

    class Catalog:
        def price(self, model: str) -> pricing.ModelPrice:
            return pricing.ModelPrice(Decimal("0.000001"), Decimal("0.000002"), Decimal(0), True, reasoning=True)

    ai_usage.metered_completion(factory, plan, CHEAP.id, [{"role": "user", "content": "x"}], kind="resume_generation",
                                provider=Recorder(), catalog=Catalog())  # type: ignore[arg-type]
    assert Recorder.extra["reasoning"] == {"effort": "low"}


# --- Cover letters through the plan (the résumé writer's model and reasoning) ---

LETTER = {"paragraphs": [{"text": "The analyst role at Example Health matches my automation work at Example Consulting.",
                          "facts": []},
                         {"text": "I would welcome a conversation about the role.", "facts": []}]}


def write_letter(client: TestClient, app_id: str) -> Any:
    return client.post(f"/api/applications/{app_id}/cover-letter", json={"task": "generate",
                                                                         "idempotency_key": str(uuid.uuid4())})


def test_a_cover_letter_is_written_by_the_plan_writer_with_its_reasoning(
        client: TestClient, factory: Callable[[], Session], fake: FakeOpenAI, plan: GenerationSettings) -> None:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Health")
    fake.script = [said(LETTER)]
    ok(write_letter(client, app_id), 202)  # the background step runs the real plan provider against the mock

    state = ok(client.get(f"/api/applications/{app_id}/cover-letter"))
    assert state["current"]["model_id"] == WRITER.id and len(state["current"]["paragraphs"]) == 2
    [sent] = fake.requests
    body = sent["body"]
    assert body["model"] == "gpt-6.2-sol" and body["reasoning"] == {"effort": "medium"} and body["store"] is False
    assert body["text"]["format"]["name"] == "cover_letter" and body["text"]["format"]["strict"] is True
    assert "Sam" not in json.dumps(body)  # the header is added when rendering
    [run] = runs(factory)
    assert (run.provider, run.kind, run.cost_status) == ("chatgpt", "cover_letter", "none")
    assert ok(client.get("/api/ai/chatgpt"))["requests_today"] == 1
    assert ok(client.get(prep_url(app_id)))["status"] == "not_started"  # no résumé work came with it


def test_an_exhausted_plan_keeps_the_previous_cover_letter_without_retry_or_paid_fallback(
        client: TestClient, factory: Callable[[], Session], fake: FakeOpenAI, plan: GenerationSettings) -> None:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Health")
    fake.script = [said(LETTER), http_error(RESPONSES_URL, 429, USAGE_LIMIT)]
    ok(write_letter(client, app_id), 202)
    before = ok(client.get(f"/api/applications/{app_id}/cover-letter"))["current"]["id"]

    ok(write_letter(client, app_id), 202)  # Generate new cover letter: the plan's usage limit is reached
    state = ok(client.get(f"/api/applications/{app_id}/cover-letter"))
    assert state["current"]["id"] == before and state["failed"]["error_type"] == "usage_limit"
    assert len(fake.requests) == 2 and ok(client.get("/api/ai/chatgpt"))["paused"] is True

    ok(write_letter(client, app_id), 202)  # paused: refused before any request
    state = ok(client.get(f"/api/applications/{app_id}/cover-letter"))
    assert state["current"]["id"] == before and state["failed"]["error_type"] == "chatgpt_unavailable"
    assert len(fake.requests) == 2 and [r.provider for r in runs(factory)] == ["chatgpt", "chatgpt"]
