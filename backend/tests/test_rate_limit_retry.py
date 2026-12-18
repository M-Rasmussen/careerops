"""Phase 6: bounded recovery from a temporary provider rate limit (HTTP 429) during résumé preparation. At most one
automatic retry per operation, of the limited stage only, after the provider's Retry-After (5 s without one, never
when it asks for more than 60 s), within the persistent four-request allowance. Scripted models, fictional data."""

import io
import json
import urllib.error
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.agent.provider import ProviderError, http_error, retry_after_seconds
from app.models import AgentRun, ResumePreparation
from app.services import ai_usage, resume_preparation
from tests.test_ai_usage import CHEAP, MESSAGES, SETTINGS, FakeCatalog, FakeOpener, factory  # noqa: F401 (fixture)
from tests.test_ai_usage import build_generation_provider
from tests.test_applicant_info import ok
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_hiring_review import BETTER, WRITTEN, all_drafts, current, fake_layout, overflow, prep, restart, start
from tests.test_resume_assistant import prep_url, work


def limited(after: str | None = None, message: str = "Rate limit exceeded") -> ProviderError:
    """The ProviderError the real provider raises for a 429 (see test_the_provider_keeps_retry_after)."""
    return http_error(429, json.dumps({"error": {"code": 429, "message": message}}).encode(), after)


def later(factory: Callable[[], Session], provider: Any, seconds: float) -> bool:  # noqa: F811
    """Run the worker as if `seconds` had passed."""
    return resume_preparation.run_next(factory, SETTINGS, provider=provider, catalog=FakeCatalog(),
                                       now=datetime.now(UTC) + timedelta(seconds=seconds))


def waiting_for(factory: Callable[[], Session], app_id: str) -> float:  # noqa: F811
    """Seconds from now until the row's retry is due."""
    return (datetime.fromisoformat(prep(factory, app_id).operation["retry_at"]) - datetime.now(UTC)).total_seconds()


def run_rows(factory: Callable[[], Session]) -> list[AgentRun]:  # noqa: F811
    with factory() as session:
        rows = list(session.scalars(select(AgentRun).where(AgentRun.kind == "resume_generation")
                                    .order_by(AgentRun.started_at)))
        for r in rows:
            session.expunge(r)
        return rows


# --- The provider keeps what the 429 said --------------------------------------------------------------------------

def test_retry_after_values() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    assert retry_after_seconds("7", now) == 7.0 and retry_after_seconds(" 0 ", now) == 0.0
    assert retry_after_seconds(format_datetime(now + timedelta(seconds=30), usegmt=True), now) == 30.0
    assert retry_after_seconds(format_datetime(now - timedelta(seconds=30), usegmt=True), now) == 0.0  # already past
    for bad in (None, "", "soon", "-5", "1.5", "Thu, 99 Foo 2026"):
        assert retry_after_seconds(bad, now) is None


@pytest.mark.parametrize("headers, message, expected", [
    ({"Retry-After": "12"}, "Rate limit exceeded", {"rate_limit": "temporary", "retry_after_seconds": 12.0}),
    ({}, "Rate limit exceeded", {"rate_limit": "temporary"}),
    ({"Retry-After": "later"}, "Rate limit exceeded", {"rate_limit": "temporary", "retry_after_invalid": True}),
    ({}, "Rate limit exceeded: free-models-per-day", {"rate_limit": "quota"}),
])
def test_the_provider_keeps_retry_after(headers: dict, message: str, expected: dict) -> None:
    body = json.dumps({"error": {"code": 429, "message": message}}).encode()
    opener = FakeOpener(urllib.error.HTTPError("https://openrouter.ai", 429, "x", headers, io.BytesIO(body)))
    with pytest.raises(ProviderError) as exc:
        build_generation_provider(SETTINGS, CHEAP, opener).complete(MESSAGES)
    assert (exc.value.reason, exc.value.diagnostics) == ("rate_limited", expected)
    assert str(exc.value) == "Provider returned HTTP 429" and ai_usage.describe(exc.value).startswith("OpenRouter")


def test_other_statuses_carry_no_rate_limit_diagnostics() -> None:
    assert http_error(503).diagnostics == {} and http_error(401).diagnostics == {}


# --- One retry, of the limited stage ---------------------------------------------------------------------------------

def test_a_first_request_that_succeeds_never_waits(client: TestClient, factory: Callable[[], Session],  # noqa: F811
                                                   model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN))
    assert work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 1 and "rate_limit" not in row.operation


def test_a_temporary_rate_limit_is_retried_once_after_retry_after(client: TestClient, factory: Callable[[], Session],  # noqa: F811
                                                                  model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, limited("20"), reply(WRITTEN))
    assert work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "queued" and row.provider_calls == 1 and row.runner is None and "claim" not in row.operation
    assert row.operation["rate_limit"]["stage"] == "writing" and 18 < waiting_for(factory, app_id) <= 20
    shown = ok(client.get(prep_url(app_id)))
    assert (shown["status"], shown["stage"]) == ("queued", "rate_limited")
    assert ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)["status"] == "queued"  # no duplicate, no reset
    assert not work(factory, provider) and not later(factory, provider, 15)  # never earlier than the provider asked
    assert len(provider.calls) == 1
    assert later(factory, provider, 21)
    row = prep(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 2 and len(provider.calls) == 2 and row.attempts == 1
    first, second = run_rows(factory)
    assert (first.status, first.error_type, first.cost_status) == ("failed", "rate_limited", "none")  # released
    assert second.status == "succeeded"
    assert [d.status for d in all_drafts(factory, app_id)] == ["failed", "ready"]


def test_a_second_rate_limit_fails_without_a_third_request(client: TestClient, factory: Callable[[], Session],  # noqa: F811
                                                           model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, limited("0"), limited("0"), reply(WRITTEN))
    assert work(factory, provider) and work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.provider_calls == 2 and len(provider.calls) == 2
    assert "retried once automatically and was rate-limited again" in row.error
    assert "try again in a few minutes" in row.error and not work(factory, provider)


@pytest.mark.parametrize("after, low, high", [
    (None, 4, 5),  # no Retry-After: the default
    ("soon", 4, 5),  # malformed: the default
    ("date+40", 35, 40),  # an HTTP date 40 s ahead (made when the test runs)
])
def test_the_wait_follows_retry_after(client: TestClient, factory: Callable[[], Session], model: Any,  # noqa: F811
                                      after: str | None, low: float, high: float) -> None:
    if after == "date+40":
        after = format_datetime(datetime.now(UTC) + timedelta(seconds=40), usegmt=True)
    app_id, provider = start(client, factory, model, limited(after), reply(WRITTEN))
    assert work(factory, provider)
    assert low < waiting_for(factory, app_id) <= high


@pytest.mark.parametrize("error, why", [
    (limited("120"), "asked to wait more than a minute"),
    (limited(None, "Rate limit exceeded: free-models-per-day"), "usage quota"),
])
def test_rate_limits_that_arent_short_are_reported_not_retried(
        client: TestClient, factory: Callable[[], Session], model: Any, error: ProviderError, why: str) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, error, reply(WRITTEN))
    assert work(factory, provider) and not later(factory, provider, 3600)
    row = prep(factory, app_id)
    assert row.status == "failed" and why in row.error and len(provider.calls) == 1


@pytest.mark.parametrize("error", [
    http_error(401), http_error(400), http_error(402), http_error(404), http_error(503), http_error(500),
    ProviderError("timeout", "Provider timed out after 60s"),
    ProviderError("provider_connection_error", "Connection to the AI provider failed"),
    ProviderError("provider_error", "Provider reported an error", status=429),  # inside a 200: may have been billed
])
def test_other_errors_are_never_retried(client: TestClient, factory: Callable[[], Session], model: Any,  # noqa: F811
                                        error: ProviderError) -> None:
    app_id, provider = start(client, factory, model, error, reply(WRITTEN))
    assert work(factory, provider) and not later(factory, provider, 3600)
    row = prep(factory, app_id)
    assert row.status == "failed" and len(provider.calls) == 1 and "rate_limit" not in row.operation


def test_no_retry_when_the_operation_has_no_request_left(client: TestClient, factory: Callable[[], Session],  # noqa: F811
                                                         model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, limited("0"), reply(WRITTEN))
    with factory() as session, session.begin():  # three requests already used by this operation
        session.execute(update(ResumePreparation).where(ResumePreparation.application_id == uuid.UUID(app_id))
                        .values(provider_calls=3))
    assert work(factory, provider) and not work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.provider_calls == 4 and "no requests were left" in row.error
    assert len(provider.calls) == 1


def test_the_retry_reserves_its_own_spending(client: TestClient, factory: Callable[[], Session], model: Any,  # noqa: F811
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    app_id, provider = start(client, factory, model, limited("0"), reply(WRITTEN))
    assert work(factory, provider)

    def broke(*_: Any, **__: Any) -> Any:
        raise ai_usage.MonthlyBudgetExceededError("This month's generation budget is used up.")
    monkeypatch.setattr(ai_usage, "reserve", broke)
    assert work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "failed" and "budget" in row.error and len(provider.calls) == 1  # refused before dispatch


def test_the_writers_extra_write_isnt_reset_by_the_retry(client: TestClient, factory: Callable[[], Session],  # noqa: F811
                                                         model: Any) -> None:  # noqa: F811
    # An unreadable answer used the writer's one extra write; after the rate-limit retry, one write remains, not two.
    app_id, provider = start(client, factory, model, reply("not json"), limited("0"), reply("not json"),
                             reply(WRITTEN))
    assert work(factory, provider) and work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.provider_calls == 3 and len(provider.calls) == 3


# --- Claims, stale workers and restarts ------------------------------------------------------------------------------

def test_one_claim_when_the_retry_is_due(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, limited("0"), reply(WRITTEN))
    assert work(factory, provider)
    first = resume_preparation.claim(factory)
    assert first is not None and resume_preparation.claim(factory) is None  # the second worker finds nothing
    assert "retry_at" not in prep(factory, app_id).operation and prep(factory, app_id).provider_calls == 1


def test_a_stale_worker_cant_schedule_a_retry(client: TestClient, factory: Callable[[], Session], model: Any,  # noqa: F811
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    app_id, provider = start(client, factory, model, limited("0"), reply(WRITTEN))
    original = resume_preparation._retry_later

    def reclaimed(factory_: Any, item: Any, stage: str) -> Any:
        with factory_() as session, session.begin():  # another worker took the row over meanwhile
            row = session.get(ResumePreparation, item.application_id, with_for_update=True)
            row.operation = {**row.operation, "claim": "someone-else"}
        return original(factory_, item, stage)
    monkeypatch.setattr(resume_preparation, "_retry_later", reclaimed)
    assert work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "preparing" and row.operation["claim"] == "someone-else"  # untouched by the stale worker
    assert "retry_at" not in row.operation and "rate_limit" not in row.operation and row.error is None


def test_a_restart_while_waiting_keeps_the_wait_and_the_budget(client: TestClient, factory: Callable[[], Session],  # noqa: F811
                                                                model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, limited("30"), reply(WRITTEN))
    assert work(factory, provider)
    restart(factory, app_id)  # a new process: the waiting row is queued, not claimed, so nothing to recover
    assert not later(factory, provider, 10)
    row = prep(factory, app_id)
    assert row.status == "queued" and row.provider_calls == 1 and row.operation["rate_limit"]
    assert later(factory, provider, 31)
    row = prep(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 2


def test_a_crash_during_the_retry_isnt_retried_again(client: TestClient, factory: Callable[[], Session],  # noqa: F811
                                                     model: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_hiring_review import Crash, crash_at
    from app.services import document_drafts
    app_id, provider = start(client, factory, model, limited("0"), reply(WRITTEN), reply(WRITTEN))
    assert work(factory, provider)
    crash_at(monkeypatch, document_drafts, "run")  # the retried request is dispatched, then the process dies
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.undo()
    restart(factory, app_id)
    with factory() as session, session.begin():  # the lease expired
        session.execute(update(ResumePreparation).where(ResumePreparation.application_id == uuid.UUID(app_id))
                        .values(claimed_at=datetime.now(UTC) - timedelta(hours=1)))
    assert work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.error == resume_preparation.INTERRUPTED and row.provider_calls == 2


# --- The correction ---------------------------------------------------------------------------------------------------

def test_a_rate_limited_correction_keeps_the_resume_and_retries_only_the_correction(
        client: TestClient, factory: Callable[[], Session], model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2, 3), overflow(2, 3), overflow(1))
    app_id, provider = start(client, factory, model, reply(WRITTEN), limited("0"), reply(BETTER))
    assert work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "queued" and row.operation["correction"]["status"] == "rate_limited" and row.provider_calls == 2
    assert row.operation["candidate"] and row.operation["rate_limit"]["stage"] == "optimizing"
    assert ok(client.get(prep_url(app_id)))["stage"] == "rate_limited"
    assert work(factory, provider) and not work(factory, provider)
    row, final = prep(factory, app_id), current(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 3 and len(provider.calls) == 3
    assert final.prompt_version == "resume-correct-v1" and final.verification["review"]["correction"] == "accepted"
    writers = [d for d in all_drafts(factory, app_id) if d.prompt_version != "resume-correct-v1"]
    assert len(writers) == 1  # the résumé wasn't written again


def test_a_correction_rate_limited_twice_keeps_the_first_version(
        client: TestClient, factory: Callable[[], Session], model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2, 3), overflow(2, 3))
    app_id, provider = start(client, factory, model, reply(WRITTEN), limited("0"), limited("0"), reply(BETTER))
    assert work(factory, provider) and work(factory, provider) and not work(factory, provider)
    row, final = prep(factory, app_id), current(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 3 and len(provider.calls) == 3  # no further correction
    assert final.prompt_version == "resume-draft-v12"
    summary = final.verification["review"]
    assert summary["correction"] == "failed" and summary["status"] == "not_requested"
    assert "rate-limited by the AI provider" in summary["unresolved"][0] and "first version is kept" in summary["unresolved"][0]
    note = ok(client.get(f"/api/applications/{app_id}/conversation"))["messages"][-1]["content"]
    assert "rate-limited" in note and "review" not in note.lower()


def test_a_failed_revision_keeps_the_previous_resume(client: TestClient, factory: Callable[[], Session],  # noqa: F811
                                                     model: Any) -> None:  # noqa: F811
    from tests.test_hiring_review import revise
    from tests.test_resume_v8 import change
    app_id, provider = start(client, factory, model, reply(WRITTEN), limited("0"), limited("0"))
    assert work(factory, provider)
    before = current(factory, app_id).id
    revise(factory, app_id, change("Lead with the testing work."))
    assert work(factory, provider) and work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.draft_id == before and "earlier résumé is unchanged" in row.error
    assert row.requests  # the requested change is kept for a manual retry
    assert len(provider.calls) == 3
