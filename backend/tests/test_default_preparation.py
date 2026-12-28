"""The default preparation workflow after the Phase 5 evaluation: writer → deterministic checks → measured PDF → at most
one combined correction, triggered only by the backend's own measurements (overflow, a missed required change, a
concrete factual/attribution finding) → selection → stop. No independent review request. Scripted models and a
fictional profile only."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.services import resume_documents, resume_preparation
from tests.test_ai_usage import factory  # noqa: F401 (fixture)
from tests.test_applicant_info import ok
from tests.test_conversations import url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_hiring_review import (BETTER, WRITTEN, Crash, all_drafts, crash_at, current, fake_layout, overflow,
                                      prep, restart, start)
from tests.test_resume_assistant import work
from tests.test_resume_v8 import b


def test_the_review_is_off_by_default() -> None:
    assert resume_preparation.AUTOMATIC_REVIEW is False


# One request: a valid one-page résumé with nothing actionable.
def test_a_valid_one_page_resume_takes_one_request(client: TestClient, factory: Callable[[], Session],
                                                   model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN))
    assert work(factory, provider) and not work(factory, provider)
    assert len(provider.calls) == 1 and provider.review_calls == []
    row, draft = prep(factory, app_id), current(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 1 and "review" in row.operation
    summary = draft.verification["review"]
    assert summary["status"] == "not_requested" and summary["correction"] == "not_needed" and not summary["unresolved"]
    assert draft.verification["writer_calls"] == 1 and draft.verification["provider_calls"] == 1
    note = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert "review" not in note.lower() and "optimization" not in note.lower()


# Two requests: an overflow is corrected once, without a review.
def test_an_overflow_gets_one_correction_without_a_review(client: TestClient, factory: Callable[[], Session],
                                                          model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2, 3), overflow(1))
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER))
    assert work(factory, provider) and not work(factory, provider)
    assert len(provider.calls) == 2 and provider.review_calls == [] and prep(factory, app_id).provider_calls == 2
    final = current(factory, app_id)
    summary = final.verification["review"]
    assert final.prompt_version == "resume-correct-v1" and summary["correction"] == "accepted"
    assert summary["correction_reasons"] == ["layout"] and final.verification["writer_calls"] == 2
    note = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert "One automatic optimization was applied (to fit one page)." in note and "review" not in note.lower()


# A concrete attribution finding (a line citing another record's fact) triggers the correction on a page that fits.
def test_a_concrete_attribution_finding_triggers_the_correction(client: TestClient, factory: Callable[[], Session],
                                                                model: Any) -> None:  # noqa: F811
    misattributed = {**WRITTEN, "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5"),
        b("Implemented parallel test execution with two threads", "P1.1")]}]}  # a project's fact under the job
    app_id, provider = start(client, factory, model, reply(misattributed), reply(BETTER))
    assert work(factory, provider)
    assert len(provider.calls) == 2 and provider.review_calls == []
    sent = json.loads(provider.calls[-1][1]["content"])
    assert any(f["code"] == "wrong_record" for f in sent["validation_findings"])
    summary = current(factory, app_id).verification["review"]
    assert summary["correction_reasons"] == ["facts"] and summary["correction"] == "accepted"


@pytest.mark.parametrize("codes, pages, reasons", [
    (["withdrawn_fact"], 1, ["facts"]), (["mixed_groups"], 1, ["facts"]), (["unknown_fact"], 1, ["facts"]),
    # Advisory findings, free space and gaps never pay for a correction on their own.
    (["technology_not_in_cited_facts", "unsupported_number", "unit_unverified", "first_person", "low_overlap",
      "education_omitted", "summary_repeats_bullet"], 1, []),
    ([], 1, []), ([], 2, ["layout"]),
])
def test_only_concrete_problems_trigger_a_correction(codes: list[str], pages: int, reasons: list[str]) -> None:
    first = {"pages": pages, "results": [], "issues": [{"code": c} for c in codes]}
    assert resume_preparation._correction_reasons(first, {"status": "not_requested"}) == reasons
    gaps_only = {"status": "completed", "material": False, "gaps": [{"kind": "genuine_gap", "requirement": "Go"}]}
    assert resume_preparation._correction_reasons(first, gaps_only) == reasons


def test_a_missed_required_change_triggers_the_correction() -> None:
    first = {"pages": 1, "results": [{"status": "not_applied"}, {"status": "not_applied", "optional": True}],
             "issues": []}
    assert resume_preparation._correction_reasons(first, {"status": "not_requested"}) == ["requests"]
    first["results"] = [{"status": "unverified"}, {"status": "not_applied", "optional": True}]
    assert resume_preparation._correction_reasons(first, {"status": "not_requested"}) == []


# A correction that writes in the first person is refused; the first résumé stays.
def test_a_first_person_correction_is_rejected(client: TestClient, factory: Callable[[], Session], model: Any,
                                               monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2, 3), overflow(1))
    personal = {**BETTER, "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests, for which I wrote the acceptance criteria", "X1.5"),
        b("Converted 50+ legacy process automations to flows", "X1.2")]}]}
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(personal))
    work(factory, provider)
    final = current(factory, app_id)
    assert final.prompt_version != "resume-correct-v1"
    assert final.verification["review"]["selection"] == "the corrected version used first-person wording"


# Invalid output: retried once (exceptional), never accepted as ready.
def test_an_invalid_answer_is_retried_once_and_never_accepted(client: TestClient, factory: Callable[[], Session],
                                                              model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply("not json"), reply("not json"))
    work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.provider_calls == 2 and provider.review_calls == []
    assert "ready" not in {d.status for d in all_drafts(factory, app_id)}
    # A manual Retry is a new operation: unreadable once, then valid = two requests, ready.
    provider._replies += [reply("not json"), reply(WRITTEN)]
    from tests.test_ai_usage import CHEAP
    from tests.test_resume_assistant import prep_url
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 2


# Recovery resumes after the saved candidate without a review request, and never repeats the write.
def test_recovery_after_the_candidate_is_saved_sends_nothing_more(client: TestClient, factory: Callable[[], Session],
                                                                  model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN))
    crash_at(monkeypatch, resume_preparation, "_assess")
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.undo()
    restart(factory, app_id)
    work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 1 and len(provider.calls) == 1
    assert provider.review_calls == []


# Recovery during the correction: a dispatched correction is never repeated and the candidate stays.
def test_recovery_during_the_correction_keeps_the_candidate(client: TestClient, factory: Callable[[], Session],
                                                            model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(resume_documents, "layout", lambda *_: overflow(2, 3))
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER))
    from app.services import document_drafts
    calls = {"n": 0}
    original = document_drafts.finish

    def dying(*a: Any, **kw: Any) -> Any:  # the correction's answer arrives but is never stored
        calls["n"] += 1
        if calls["n"] == 2:
            raise Crash()
        return original(*a, **kw)
    monkeypatch.setattr(document_drafts, "finish", dying)
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.setattr(document_drafts, "finish", original)
    restart(factory, app_id)
    work(factory, provider)
    row = prep(factory, app_id)
    assert len(provider.calls) == 2 and row.provider_calls == 2 and row.status == "ready"
    assert current(factory, app_id).verification["review"]["correction"] == "failed"
