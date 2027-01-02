"""Phase 5: the (optional, internal) independent hiring review and the render-aware, bounded optimization of a résumé. One operation =
writer, deterministic checks + PDF measurements, one review, at most one combined correction, a deterministic choice.
At most four provider requests, counted durably (worker retries, lease expiry and restarts never reset them). Scripted
models and a fictional profile only: nothing reaches a real model."""

import json
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent import resume_draft_v5 as v5, resume_review
from app.agent.provider import ProviderError, http_error
from app.agent.resume_facts import evidence_from_json
from app.models import AgentRun, DocumentDraft, ResumePreparation
from app.services import document_drafts, resume_documents, resume_preparation
from tests.test_ai_usage import CHEAP, SETTINGS, FakeCatalog, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, ok
from tests.test_conversations import url
from tests.test_document_drafts import NO_CHANGES, model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import prep_url, work
from tests.test_resume_v8 import FIRST, b, change, ready

# Fact ids of the fictional profile: X1.2 converted 50+, X1.3 Jira/Docker, X1.5 resolved 152 tests; P1.1, P1.2.
ANALYSIS = {"priorities": [{"need": "Test automation", "kind": "required", "match": "direct", "facts": ["X1.5"]}],
            "positioning": "WRITER-ONLY-POSITIONING", "decisions": [], "risks": []}
WRITTEN = {**FIRST, "hiring_analysis": ANALYSIS,
           "gaps": [{"requirement": "WRITER-ONLY-GAP", "note": "Not shown."}]}
BETTER = {**FIRST, "experience": [{"ref": "X1", "bullets": [
    b("Resolved failures across 152 daily automated tests", "X1.5"),
    b("Converted 50+ legacy process automations to flows", "X1.2"),
    b("Tracked delivery in Jira and packaged services with Docker", "X1.3")]}]}


@pytest.fixture(autouse=True)
def automatic_review() -> Any:
    """These tests exercise the optional independent review (off by default since the Phase 5 evaluation: see
    tests/test_default_preparation.py for the default workflow). Its own patch context: tests undo theirs."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(resume_preparation, "AUTOMATIC_REVIEW", True)
        yield


class Crash(BaseException):
    """A process dying mid-step: nothing in the worker catches it, the database keeps what was committed."""


def review(material: bool = True, recs: list[dict] | None = None, preserve: tuple[str, ...] = ("X1.5",),
           concerns: list[dict] | None = None, gaps: list[dict] | None = None) -> Any:
    return reply({**NO_CHANGES, "correction_recommended": material, "preserve": list(preserve),
                  "recommendations": recs if recs is not None else ([{
                      "priority": "material", "kind": "missing_evidence", "where": "Example Consulting",
                      "change": "Lead with the 152 daily automated tests result.", "facts": ["X1.5"]}] if material else []),
                  "factual_concerns": concerns or [], "gaps": gaps or [],
                  "weaknesses": ["The strongest result is buried."] if material else []})


def overflow(pages: int, lines: int = 3) -> dict:
    return {"pages": pages, "renderer": "resume-render-v4", "overflow_lines": lines if pages > 1 else 0,
            "overflow_pt": lines * 12.5 if pages > 1 else 0.0, "free_lines": 0 if pages > 1 else 4,
            "content_height_pt": 708.0, "remaining_pt": 0.0,
            "overflow": "none" if pages == 1 else "minor" if lines <= 8 else "substantial",
            "spill_text": "Education" if pages > 1 else ""}


def fake_layout(monkeypatch: pytest.MonkeyPatch, *layouts: dict) -> None:
    measured = iter(layouts)
    monkeypatch.setattr(resume_documents, "layout", lambda *_: next(measured))


def prep(factory: Callable[[], Session], app_id: str) -> ResumePreparation:
    with factory() as session:
        row = session.get(ResumePreparation, uuid.UUID(app_id))
        session.expunge(row)
        return row


def current(factory: Callable[[], Session], app_id: str) -> DocumentDraft:
    with factory() as session:
        draft = session.get(DocumentDraft, prep(factory, app_id).draft_id)
        session.expunge(draft)
        return draft


def all_drafts(factory: Callable[[], Session], app_id: str) -> list[DocumentDraft]:
    with factory() as session:
        rows = list(session.scalars(select(DocumentDraft).where(DocumentDraft.application_id == uuid.UUID(app_id))
                                    .order_by(DocumentDraft.created_at)))
        for r in rows:
            session.expunge(r)
        return rows


def runs(factory: Callable[[], Session], kind: str | None = None) -> int:
    with factory() as session:
        q = select(AgentRun)
        return len(list(session.scalars(q.where(AgentRun.kind == kind) if kind else q)))


def start(client: TestClient, factory: Callable[[], Session], model: Any, *script: Any,
          reviews: list[Any] | None = None) -> tuple[str, Any]:
    """A fictional application queued for its first résumé (not processed yet)."""
    from tests.test_applicant_info import new_draft
    from tests.test_resume_evidence_review import profile
    profile(client)
    app_id = new_draft(client, "Example Health")
    provider = model(*script, reviews=reviews)
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    return app_id, provider


def revise(factory: Callable[[], Session], app_id: str, *requests: dict) -> None:
    with factory() as session:
        for r in requests:
            resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                       change=r, start=False)
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="generate", model_id=CHEAP.id)


def restart(factory: Callable[[], Session], app_id: str) -> None:
    """The claiming process is gone: the next run recovers the row (lease/runner), as after a restart."""
    with factory() as session, session.begin():
        session.execute(update(ResumePreparation).where(ResumePreparation.application_id == uuid.UUID(app_id))
                        .values(runner="gone-process"))


# --- Execution ---------------------------------------------------------------------------------------------------

# 1. The normal path when nothing material is found: writer + review, no correction.
def test_a_strong_resume_is_reviewed_once_and_not_corrected(client: TestClient, factory: Callable[[], Session],
                                                            model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reviews=[review(material=False)])
    assert work(factory, provider) and not work(factory, provider)
    assert len(provider.calls) == 1 and len(provider.review_calls) == 1
    row, draft = prep(factory, app_id), current(factory, app_id)
    assert row.status == "ready" and row.provider_calls == 2 and runs(factory, "resume_review") == 1
    summary = draft.verification["review"]
    assert summary["status"] == "completed" and summary["correction"] == "not_needed" and not summary["unresolved"]
    assert draft.verification["provider_calls"] == 2 and draft.verification["writer_calls"] == 1
    note = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert "Independent review: done, and no changes were needed." in note


# 2. Material, supported findings: exactly one combined correction, kept when it passes every check.
def test_material_findings_get_one_combined_correction(client: TestClient, factory: Callable[[], Session],
                                                       model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER), reviews=[review()])
    assert work(factory, provider) and not work(factory, provider)
    assert len(provider.calls) == 2 and len(provider.review_calls) == 1 and prep(factory, app_id).provider_calls == 3
    sent = json.loads(provider.calls[-1][1]["content"])
    assert provider.calls[-1][0]["content"] == v5.SYSTEM_PROMPT_CORRECT_V2
    assert sent["review"]["recommendations"][0]["facts"] == ["X1.5"] and sent["preserve"]
    final = current(factory, app_id)
    assert final.prompt_version == "resume-correct-v2" and final.verification["review"]["correction"] == "accepted"
    assert final.content["experience"][0]["bullets"][0]["text"].startswith("Resolved failures")
    statuses = sorted(d.status for d in all_drafts(factory, app_id))
    assert statuses == ["discarded", "ready"] and final.revision_of is None  # still the initial résumé
    assert "one optimization was applied" in ok(client.get(url(app_id)))["messages"][-1]["content"]


# 3. Absolute maximum: four requests (writer retried, review, correction), and the database refuses a fifth.
def test_four_requests_at_most_and_the_database_refuses_a_fifth(
        client: TestClient, factory: Callable[[], Session], model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2), overflow(1))
    app_id, provider = start(client, factory, model, reply("not json"), reply(WRITTEN), reply(BETTER), reply(BETTER),
                             reviews=[review(), review()])
    work(factory, provider)
    assert prep(factory, app_id).provider_calls == resume_preparation.MAX_OPERATION_CALLS == 4
    assert len(provider.calls) == 3 and len(provider.review_calls) == 1  # one review, one correction: never a second
    assert runs(factory) == 4
    with factory() as session, pytest.raises(IntegrityError, match="ck_resume_preparations_provider_calls"):
        session.execute(update(ResumePreparation).values(provider_calls=5))
        session.commit()


# 4. The budget is durable: a reclaimed or restarted operation never gets a fresh allowance.
def test_the_budget_survives_reclaims_and_restarts(client: TestClient, factory: Callable[[], Session],
                                                   model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN))
    resume_preparation.claim(factory)
    with factory() as session, session.begin():  # an earlier claim of this operation used the whole allowance
        session.execute(update(ResumePreparation).values(provider_calls=4, runner="gone-process"))
    work(factory, provider)
    assert provider.calls == [] and provider.review_calls == []  # nothing dispatched
    row = prep(factory, app_id)
    assert row.status == "failed" and row.provider_calls == 4 and "limit" in row.error


# 5. A new explicit request (Retry, Generate, a new revision) starts a new bounded operation.
def test_a_new_request_starts_a_new_bounded_operation(client: TestClient, factory: Callable[[], Session],
                                                      model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    assert prep(factory, app_id).provider_calls == 2
    revise(factory, app_id, change("Polish the wording."))
    row = prep(factory, app_id)
    assert row.status == "queued" and row.provider_calls == 0 and row.operation == {}


# 6-8. Review failures (provider error, rate limit, malformed output): the valid candidate stays, never "passed".
@pytest.mark.parametrize("failure", [
    ProviderError("timeout", "slow", reason="timeout"),
    http_error(429, b'{"error": {"message": "rate limited"}}'),
    reply({"not": "a review"}),
])
def test_a_failed_review_keeps_the_candidate_and_says_so(client: TestClient, factory: Callable[[], Session],
                                                         model: Any, failure: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reviews=[failure])
    assert work(factory, provider) and not work(factory, provider)
    assert len(provider.review_calls) == 1 and len(provider.calls) == 1  # no retry, no correction from a failed review
    row, draft = prep(factory, app_id), current(factory, app_id)
    assert row.status == "ready" and draft.prompt_version == "resume-draft-v13"
    summary = draft.verification["review"]
    assert summary["status"] == "failed" and summary["reason"] and summary["correction"] == "not_needed"
    note = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert "hasn't been independently reviewed" in note and "no changes were needed" not in note


# 9. A failed correction keeps the reviewed candidate.
def test_a_failed_correction_keeps_the_candidate(client: TestClient, factory: Callable[[], Session],
                                                 model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), ProviderError("timeout", "slow", reason="timeout"),
                             reviews=[review()])
    work(factory, provider)
    draft = current(factory, app_id)
    assert draft.prompt_version == "resume-draft-v13" and prep(factory, app_id).provider_calls == 3
    assert draft.verification["review"]["correction"] == "failed" and draft.verification["retried"] is True
    assert "optimization couldn't be completed" in ok(client.get(url(app_id)))["messages"][-1]["content"]


# 10. A revision's failure never replaces the previous authoritative résumé.
def test_a_failed_revision_keeps_the_previous_resume(client: TestClient, factory: Callable[[], Session],
                                                     model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    before = prep(factory, app_id).draft_id
    revise(factory, app_id, change("Polish the wording."))
    provider._replies += [ProviderError("timeout", "slow", reason="timeout")]
    work(factory, provider)
    row = prep(factory, app_id)
    assert row.status == "failed" and row.draft_id == before and len(row.requests) == 1


# 11. A revision is reviewed for scope against the previous résumé, and its requests reach the reviewer.
def test_a_revision_review_sees_the_previous_resume_and_the_requests(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    revise(factory, app_id, change("Lead with the Bank work."))
    provider._replies.append(reply(BETTER))
    work(factory, provider)
    sent = json.loads(provider.review_calls[-1][1]["content"])
    assert sent["previous_resume"]["experience"] and [r["verbatim"] for r in sent["requests"]] == ["Lead with the Bank work."]
    assert current(factory, app_id).revision_of is not None


# 12. The model never controls the stages: "no correction" from the reviewer with a real overflow still corrects
# (the backend decides); a reviewer asking for a correction without material findings doesn't get one.
def test_the_backend_decides_whether_to_correct(client: TestClient, factory: Callable[[], Session], model: Any,
                                                monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    optional = [{"priority": "optional", "kind": "wording", "where": "summary", "change": "Tighten.", "facts": []}]
    app_id, provider = start(client, factory, model, reply(WRITTEN), reviews=[review(material=True, recs=optional)])
    work(factory, provider)
    assert len(provider.calls) == 1 and current(factory, app_id).verification["review"]["correction"] == "not_needed"


# 13. The progress stage is visible while each request runs, and nothing new is asked of the applicant.
def test_the_stage_is_reported_while_working(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    seen: list[str | None] = []
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER), reviews=[review()])
    complete = provider.complete

    def watching(messages: Any, tools: Any = (), **kw: Any) -> Any:
        seen.append(ok(client.get(prep_url(app_id)))["stage"])
        return complete(messages, tools, **kw)
    provider.complete = watching  # type: ignore[method-assign]
    work(factory, provider)
    assert seen == ["writing", "reviewing", "optimizing"]
    done = ok(client.get(prep_url(app_id)))
    assert done["status"] == "ready" and done["stage"] is None


# 14. Every request is metered as before (allowlisted model, ledger), the review with the writer model.
def test_every_request_is_metered_with_the_writer_model(client: TestClient, factory: Callable[[], Session],
                                                         model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER), reviews=[review()])
    work(factory, provider)
    with factory() as session:
        kinds = [(r.kind, r.model) for r in session.scalars(select(AgentRun).order_by(AgentRun.started_at))]
    assert kinds == [("resume_generation", CHEAP.model), ("resume_review", CHEAP.model),
                     ("resume_generation", CHEAP.model)]


# 15. Nothing re-queues itself after an operation, whatever it found.
def test_nothing_requeues_itself(client: TestClient, factory: Callable[[], Session], model: Any,
                                 monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2, 20), overflow(2, 20))
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(WRITTEN), reviews=[review()])
    work(factory, provider)
    assert prep(factory, app_id).status == "ready" and not work(factory, provider)
    assert current(factory, app_id).verification["review"]["unresolved"][0].startswith("Still 2 pages")


# --- Content -----------------------------------------------------------------------------------------------------

def evidence_of(factory: Callable[[], Session], app_id: str) -> Any:
    return evidence_from_json(current(factory, app_id).evidence)


# 1-2. The reviewer's advice is vetted: unknown (invented or withdrawn) fact ids are dropped, and a recommendation
# to add evidence that cites nothing real is rejected as unsupported.
def test_vet_keeps_only_supported_recommendations(client: TestClient, factory: Callable[[], Session],
                                                  model: Any) -> None:  # noqa: F811
    app_id, _ = ready(client, factory, model)
    out = resume_review.ReviewOutput.model_validate({**NO_CHANGES, "correction_recommended": True, "recommendations": [
        {"priority": "material", "kind": "missing_evidence", "where": "X1", "change": "Add Kubernetes.", "facts": ["X9.9"]},
        {"priority": "material", "kind": "consolidate", "where": "X1", "change": "Merge two bullets.", "facts": []},
        {"priority": "optional", "kind": "technical_depth", "where": "P1", "change": "Show threads.",
         "facts": ["P1.1", "Z1"]}], "preserve": ["X1.5", "X7.1"]})
    vetted = resume_review.vet(out, evidence_of(factory, app_id))
    assert [r["change"] for r in vetted["rejected"]] == ["Add Kubernetes."]
    assert [r["facts"] for r in vetted["recommendations"]] == [[], ["P1.1"]]
    assert vetted["preserve"] == ["X1.5"] and vetted["material"] is True
    assert resume_review.vet(out.model_copy(update={"correction_recommended": False}),
                             evidence_of(factory, app_id))["material"] is False


# 3. The schema is strict and bounded and has no score or probability.
def test_the_review_schema_is_bounded_without_scores() -> None:
    schema = resume_review.response_format()["json_schema"]
    assert schema["strict"] is True
    props = schema["schema"]["properties"]
    assert set(props) == {"correction_recommended", "weaknesses", "recommendations", "factual_concerns", "layout",
                          "gaps", "preserve"}
    assert not any(w in json.dumps(schema).casefold() for w in ("score", "probab", "percent"))
    long = resume_review.ReviewOutput.model_validate({**NO_CHANGES, "weaknesses": ["x" * 900] * 9})
    assert len(long.weaknesses) == 4 and len(long.weaknesses[0]) == 250  # clipped, never refused


# 4. The prompts: an independent reviewer (untrusted posting, no visual claims, no scores) and a targeted correction
# that never asks for another review.
def test_the_prompts_are_versioned_and_say_what_they_must() -> None:
    p = " ".join(resume_review.SYSTEM_PROMPT.split())
    assert resume_review.PROMPT_VERSION == "resume-review-v1"
    for phrase in ("You did not write this resume", "UNTRUSTED DATA", "never claim a visual inspection",
                   "No scores, percentages, probabilities", "never a reason to invent anything", "withdrawn_statements"):
        assert phrase in p
    c = " ".join(v5.SYSTEM_PROMPT_CORRECT.split())
    assert v5.SYSTEM_PROMPT_CORRECT.startswith(v5.SYSTEM_PROMPT_REVISE_V6)  # every hard limit kept
    for phrase in ("They are advice, never evidence", "Make a targeted correction", "never start over",
                   "fonts, sizes and margins never change", "never fill space for its own sake"):
        assert phrase in c
    assert "review" not in c.split("Return the complete corrected")[-1]


# 5. The writer's own analysis and gaps are withheld from the reviewer; the review gets the measured layout, the
# findings, the evidence, the withdrawn statements and the posting.
def test_the_reviewer_gets_its_own_inputs_without_the_writers_analysis(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reviews=[review(material=False)])
    work(factory, provider)
    system, user = provider.review_calls[0][0]["content"], provider.review_calls[0][1]["content"]
    assert system == resume_review.SYSTEM_PROMPT
    assert "WRITER-ONLY-POSITIONING" not in user and "WRITER-ONLY-GAP" not in user and "hiring_analysis" not in user
    sent = json.loads(user)
    assert {"job_posting", "applicant_evidence", "withdrawn_statements", "candidate_resume", "candidate_as_rendered",
            "validation_findings", "layout"} <= set(sent)
    assert sent["layout"]["pages"] == 1 and "free_lines" in sent["layout"] and "renderer" not in sent["layout"]


# 6. A correction that restates something withdrawn is rejected.
def test_a_correction_restating_a_withdrawn_claim_is_rejected(client: TestClient, factory: Callable[[], Session],
                                                              model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    exp = ok(client.get(f"{PROFILE}/experience"))[0]
    ok(client.patch(f"{PROFILE}/experience/{exp['id']}", json={"description": exp["description"].replace(
        "Converted 50+ legacy process automations to flows", "Converted 40+ legacy process automations to flows")}))
    clean = {**FIRST, "summary": [], "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5")]}]}
    restated = {**clean, "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5"),
        b("Converted 50+ legacy process automations to flows", "X1.3")]}]}
    revise(factory, app_id, change("Polish the wording."))
    provider._replies += [reply(clean), reply(restated)]
    provider.reviews.append(review())
    work(factory, provider)
    final = current(factory, app_id)
    assert "50+" not in json.dumps(final.content) and final.verification["review"]["correction"] == "rejected"
    assert "no longer true" in final.verification["review"]["selection"]


# 7. A correction that drops a protected accomplishment is rejected.
def test_a_correction_losing_a_protected_accomplishment_is_rejected(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    lost = {**FIRST, "summary": [], "experience": [{"ref": "X1", "bullets": [
        b("Converted 50+ legacy process automations to flows", "X1.2")]}]}
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(lost), reviews=[review(preserve=("X1.5",))])
    work(factory, provider)
    final = current(factory, app_id)
    assert final.prompt_version == "resume-draft-v13" and "protected accomplishment" in final.verification["review"]["selection"]


# 8. A correction that undoes a requested change is rejected; the request is never lost.
def test_a_correction_undoing_a_requested_change_is_rejected(client: TestClient, factory: Callable[[], Session],
                                                             model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    no_jira = {**FIRST, "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5"),
        b("Converted 50+ legacy process automations to flows", "X1.2")]}]}
    revise(factory, app_id, change("Take Jira out.", {"action": "remove", "where": "", "old": "Jira", "new": ""}))
    provider._replies += [reply(no_jira), reply(FIRST)]
    provider.reviews.append(review())
    work(factory, provider)
    final = current(factory, app_id)
    assert "Jira" not in json.dumps(final.content["experience"])
    assert "undid a requested change" in final.verification["review"]["selection"]
    assert [r["status"] for r in final.verification["requests"]] == ["applied"]


# 9. A required change the writer missed reaches the one correction (no separate correction call any more).
def test_a_missed_change_is_part_of_the_one_correction(client: TestClient, factory: Callable[[], Session],
                                                       model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    revise(factory, app_id, change("Take Jira out.", {"action": "remove", "where": "", "old": "Jira", "new": ""}))
    no_jira = {**FIRST, "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5"),
        b("Converted 50+ legacy process automations to flows", "X1.2")]}]}
    provider._replies += [reply(FIRST), reply(no_jira)]
    provider.reviews.append(review(material=False))
    calls = len(provider.calls)
    work(factory, provider)
    assert len(provider.calls) - calls == 2  # the revision and the one correction
    sent = json.loads(provider.calls[-1][1]["content"])
    assert sent["not_yet_applied"] == [{"action": "remove", "where": "", "old": "Jira", "new": ""}]
    final = current(factory, app_id)
    assert final.verification["review"]["correction_reasons"] == ["requests"]
    assert [r["status"] for r in final.verification["requests"]] == ["applied"]


# 10. Genuine gaps are reported for information, never block, and never become claims.
def test_gaps_are_reported_without_blocking(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    gaps = [{"requirement": "Kubernetes in production", "kind": "genuine_gap"},
            {"requirement": "Exposure to regulated domains", "kind": "uncertain_requirement"}]
    app_id, provider = start(client, factory, model, reply(WRITTEN), reviews=[review(material=False, gaps=gaps)])
    work(factory, provider)
    final = current(factory, app_id)
    assert prep(factory, app_id).status == "ready" and final.verification["review"]["gaps"] == ["Kubernetes in production"]
    assert "Kubernetes" not in json.dumps(final.content)


# --- Layout ------------------------------------------------------------------------------------------------------

LONG = "Resolved failures across 152 daily automated tests by tracing flaky waits, isolating shared fixtures and " \
       "rebuilding the reporting pipeline so every failure pointed at its cause within one run"


def long_resume(bullets: int, projects: int = 0) -> dict:
    return {**FIRST, "experience": [{"ref": "X1", "bullets": [b(f"{LONG} ({i})", "X1.5") for i in range(bullets)]}],
            "projects": [{"ref": "P1", "bullets": [b(f"{LONG} [{i}]", "P1.1") for i in range(max(1, projects))]}]}


@pytest.mark.parametrize("bullets, projects, kind", [(2, 1, "none"), (12, 8, "minor"), (12, 8, "substantial")])
def test_layout_measures_the_pdf_the_download_produces(client: TestClient, factory: Callable[[], Session],
                                                       model: Any, bullets: int, projects: int, kind: str) -> None:  # noqa: F811
    app_id, _ = ready(client, factory, model)
    with factory() as session:
        draft = session.get(DocumentDraft, prep(factory, app_id).draft_id)
        content = long_resume(bullets, projects)
        if kind == "substantial":
            content["summary"] = [b(LONG[:290], "X1.5")] * 3
            content["skill_groups"] = [{"category": c, "skills": ["Selenium", "TestNG", "Cucumber", "REST Assured"]}
                                       for c in ("Testing", "Languages", "Backend", "Frontend", "Databases")]
        session.execute(update(DocumentDraft).where(DocumentDraft.id == draft.id).values(content=content))
        session.commit()
        layout = resume_documents.layout(session, uuid.UUID(app_id), draft.id)
        pdf = resume_documents.preview(session, uuid.UUID(app_id), draft.id)
    assert layout["pages"] == pdf.pages and layout["renderer"] == "resume-render-v4"
    if kind == "none":
        assert layout["overflow"] == "none" and layout["free_lines"] > 0 and layout["overflow_lines"] == 0
        assert layout["spill_text"] == ""
    else:
        assert layout["pages"] >= 2 and layout["overflow_lines"] > 0 and layout["free_lines"] == 0
        assert "(11)" in layout["spill_text"] or "[7]" in layout["spill_text"]  # what fell onto page two
        assert layout["overflow"] in ("minor", "substantial")
        assert (layout["overflow"] == "minor") == (layout["overflow_lines"] <= resume_documents.MINOR_OVERFLOW_LINES)
    # The correction is asked to free a margin beyond the overflow, and told how the text wraps.
    assert layout["lines_to_free"] == (layout["overflow_lines"] + resume_documents.SAFETY_LINES if kind != "none" else 0)
    assert layout["wrap"]["summary_lines"] >= 1 and isinstance(layout["wrap"]["short_last_lines"], list)


def test_earlier_templates_report_pages_only(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, _ = ready(client, factory, model)
    with factory() as session:
        draft_id = prep(factory, app_id).draft_id
        session.execute(update(DocumentDraft).where(DocumentDraft.id == draft_id).values(prompt_version="resume-draft-v9"))
        session.commit()
        layout = resume_documents.layout(session, uuid.UUID(app_id), draft_id)
    assert set(layout) == {"pages", "renderer"} and layout["renderer"] == "resume-render-v3"


@pytest.mark.parametrize("first, second, kept, why", [
    (overflow(2, 3), overflow(1), True, "fits on one page"),                       # minor overflow fixed
    (overflow(2, 20), overflow(2, 6), True, "passed every check"),                 # still two pages, overflow reduced
    (overflow(2, 6), overflow(2, 6), False, "didn't reduce the overflow"),         # no progress
    (overflow(2, 6), overflow(2, 12), False, "didn't reduce the overflow"),        # worse
    (overflow(1), overflow(2, 2), False, "was longer"),                            # a correction that overflows
])
def test_layout_selection(client: TestClient, factory: Callable[[], Session], model: Any,
                          monkeypatch: pytest.MonkeyPatch, first: dict, second: dict, kept: bool, why: str) -> None:  # noqa: F811
    fake_layout(monkeypatch, first, second)
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER), reviews=[review()])
    work(factory, provider)
    final = current(factory, app_id)
    summary = final.verification["review"]
    assert summary["correction"] == ("accepted" if kept else "rejected") and why in summary["selection"]
    assert final.prompt_version == ("resume-correct-v2" if kept else "resume-draft-v13")
    if kept and second["pages"] > 1:  # kept with a warning: still over one page
        assert summary["unresolved"][0].startswith("Still 2 pages")
    if first["pages"] > 1:
        assert json.loads(provider.calls[-1][1]["content"])["layout"]["overflow_lines"] == first["overflow_lines"]


def test_free_space_alone_never_pays_for_a_correction(client: TestClient, factory: Callable[[], Session], model: Any,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, {**overflow(1), "free_lines": 30})
    app_id, provider = start(client, factory, model, reply(WRITTEN), reviews=[review(material=False)])
    work(factory, provider)
    assert len(provider.calls) == 1 and current(factory, app_id).verification["review"]["correction"] == "not_needed"


# --- Interruptions: every stage resumes after the last step and never repeats a dispatched request -----------------

def crash_at(monkeypatch: pytest.MonkeyPatch, target: Any, name: str, after: int = 0) -> None:
    """The process dies at the (after+1)-th call of target.name."""
    original, count = getattr(target, name), {"n": 0}

    def dying(*args: Any, **kw: Any) -> Any:
        count["n"] += 1
        if count["n"] > after:
            raise Crash()
        return original(*args, **kw)
    monkeypatch.setattr(target, name, dying)


def test_interrupted_before_dispatch(client: TestClient, factory: Callable[[], Session], model: Any,
                                     monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN))
    crash_at(monkeypatch, document_drafts, "run")  # reserved and recorded, never sent
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.undo()
    restart(factory, app_id)
    work(factory, provider)
    row = prep(factory, app_id)
    assert provider.calls == [] and row.status == "failed" and row.error == resume_preparation.INTERRUPTED
    assert row.provider_calls == 1  # the reservation stays counted
    assert {d.status for d in all_drafts(factory, app_id)} == {"failed"}  # never left generating


def test_interrupted_after_dispatch_before_persistence(client: TestClient, factory: Callable[[], Session], model: Any,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(WRITTEN))
    crash_at(monkeypatch, document_drafts, "finish")  # the model answered; the answer was never stored
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.undo()
    restart(factory, app_id)
    work(factory, provider)
    assert len(provider.calls) == 1  # the dispatched request is never repeated
    row = prep(factory, app_id)
    assert row.status == "failed" and row.provider_calls == 1
    # A manual Retry is a new bounded operation.
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    assert prep(factory, app_id).status == "ready" and prep(factory, app_id).provider_calls == 2


def test_interrupted_after_the_candidate_is_saved(client: TestClient, factory: Callable[[], Session], model: Any,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reviews=[review(material=False)])
    crash_at(monkeypatch, resume_preparation, "_assess")
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.undo()
    restart(factory, app_id)
    work(factory, provider)
    assert len(provider.calls) == 1 and len(provider.review_calls) == 1  # not written again; reviewed once
    assert prep(factory, app_id).status == "ready" and prep(factory, app_id).provider_calls == 2


def test_interrupted_during_the_review(client: TestClient, factory: Callable[[], Session], model: Any,
                                       monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reviews=[review(), review()])
    crash_at(monkeypatch, resume_preparation, "_review")
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.undo()
    restart(factory, app_id)
    work(factory, provider)
    assert provider.review_calls == []  # an interrupted review is never repeated
    draft = current(factory, app_id)
    assert draft.verification["review"]["status"] == "failed" and "interrupted" in draft.verification["review"]["reason"]
    assert prep(factory, app_id).provider_calls == 2 and prep(factory, app_id).status == "ready"


def test_interrupted_during_the_correction(client: TestClient, factory: Callable[[], Session], model: Any,
                                           monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER), reply(BETTER), reviews=[review()])
    crash_at(monkeypatch, document_drafts, "finish", after=1)  # the candidate is stored; the correction's answer isn't
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.undo()
    restart(factory, app_id)
    work(factory, provider)
    assert len(provider.calls) == 2 and len(provider.review_calls) == 1  # no second correction, no second review
    draft = current(factory, app_id)
    assert draft.prompt_version == "resume-draft-v13" and draft.verification["review"]["correction"] == "failed"
    assert "generating" not in {d.status for d in all_drafts(factory, app_id)}


def test_interrupted_before_the_final_choice(client: TestClient, factory: Callable[[], Session], model: Any,
                                             monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER), reviews=[review()])
    crash_at(monkeypatch, resume_preparation, "_select")
    with pytest.raises(Crash):
        work(factory, provider)
    monkeypatch.undo()
    restart(factory, app_id)
    work(factory, provider)
    assert len(provider.calls) == 2 and len(provider.review_calls) == 1  # nothing dispatched again
    final = current(factory, app_id)
    assert final.prompt_version == "resume-correct-v2" and prep(factory, app_id).provider_calls == 3
    assert sorted(d.status for d in all_drafts(factory, app_id)) == ["discarded", "ready"]


# --- Safety: ownership, concurrency, spending (final verification) -----------------------------------------------

def _committed_preparation(engine: Any) -> tuple[uuid.UUID, uuid.UUID]:
    from sqlalchemy import text
    job, app_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO jobs (id, company, title, created_at, updated_at) VALUES (:id, 'Fictional Co', 'Engineer', now(), now())"), {"id": job})
        conn.execute(text("INSERT INTO applications (id, job_id, status, preparation_started_at, created_at, updated_at) VALUES (:id, :job, 'preparing', now(), now(), now())"),
                     {"id": app_id, "job": job})
        conn.execute(text("INSERT INTO resume_preparations (application_id, status, task, model_id) VALUES (:id, 'queued', 'generate', 'm')"),
                     {"id": app_id})
    return job, app_id


def test_competing_workers_never_reserve_more_than_four_requests(engine: Any) -> None:
    import threading

    from sqlalchemy import text
    job, app_id = _committed_preparation(engine)
    factory_ = lambda: Session(engine, expire_on_commit=False)  # noqa: E731  # real, separate connections
    try:
        item = resume_preparation.claim(factory_)
        assert item is not None and item.application_id == app_id and item.claim
        barrier, results = threading.Barrier(8), []

        def reserve() -> None:
            barrier.wait()
            results.append(resume_preparation._reserve(factory_, item, "writing"))
        threads = [threading.Thread(target=reserve) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == [False] * 4 + [True] * 4  # row lock: each reservation is counted exactly once
        with factory_() as s:
            row = s.get(ResumePreparation, app_id)
            assert row.provider_calls == 4 and row.claimed_at is not None
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM applications WHERE id = :id"), {"id": app_id})
            conn.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": job})


def test_a_superseded_worker_can_reserve_record_or_store_nothing(client: TestClient, factory: Callable[[], Session],
                                                                 model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN))
    stale = resume_preparation.claim(factory)
    restart(factory, app_id)  # its lease is gone: recovery hands the row to a new claim (even in the same process)
    with factory() as session, session.begin():
        session.execute(update(ResumePreparation).values(status="queued", runner=None))
    current_ = resume_preparation.claim(factory)
    assert current_.claim != stale.claim
    assert not resume_preparation._reserve(factory, stale, "writing")
    resume_preparation._update(factory, stale, candidate="x")
    resume_preparation._record_write(factory, stale, uuid.uuid4())
    assert not resume_preparation._finish(factory, stale, status="failed", error="stale")
    row = prep(factory, app_id)
    assert row.provider_calls == 0 and row.status == "preparing" and set(row.operation) == {"claim"}
    assert resume_preparation._reserve(factory, current_, "writing")  # the current claim still works
    assert provider.calls == []


def test_a_worker_superseded_mid_operation_dispatches_nothing_more_and_overwrites_nothing(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER), reviews=[review()])
    complete = provider.complete

    def reclaimed_during_review(messages: Any, tools: Any = (), **kw: Any) -> Any:
        answer = complete(messages, tools, **kw)
        if (kw.get("response_format") or {}).get("json_schema", {}).get("name") == "resume_review":
            with factory() as session, session.begin():  # another worker now owns the operation
                row = session.get(ResumePreparation, uuid.UUID(app_id), with_for_update=True)
                row.operation = {**row.operation, "claim": "someone-else"}
        return answer
    provider.complete = reclaimed_during_review  # type: ignore[method-assign]
    work(factory, provider)
    assert len(provider.calls) == 1 and len(provider.review_calls) == 1  # the material review got no correction
    row = prep(factory, app_id)
    assert row.status == "preparing" and row.provider_calls == 2 and row.draft_id is None  # nothing stored over it
    assert row.operation["review"] == {"status": "started"}  # the stale result wasn't recorded either
    drafts_ = all_drafts(factory, app_id)
    assert [d.status for d in drafts_] == ["ready"] and drafts_[0].verification is None  # candidate untouched


def test_spending_controls_apply_independently_of_the_request_allowance(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    from dataclasses import replace
    from decimal import Decimal
    app_id, provider = start(client, factory, model, reply(WRITTEN))
    broke = replace(SETTINGS, monthly_budget_usd=Decimal("0"))
    resume_preparation.run_next(factory, broke, provider=provider, catalog=FakeCatalog())
    row = prep(factory, app_id)
    assert provider.calls == [] and row.status == "failed"  # refused by the budget before any request
    assert row.provider_calls == 1  # the allowance was reserved first and stays used: never refunded into a retry


# --- Selection and factual integrity (final verification) ---------------------------------------------------------

def test_protection_is_the_fact_itself_not_a_number_seen_elsewhere(client: TestClient, factory: Callable[[], Session],
                                                                   model: Any) -> None:  # noqa: F811
    app_id, _ = ready(client, factory, model)
    ev = evidence_of(factory, app_id)
    base = {"blocking": 0, "withdrawn": 0, "first_person": 0, "results": [], "pages": 1, "layout": overflow(1)}
    first = {**base, "evidence": ev}
    # The correction mentions "152" again, but under another fact: the protected accomplishment itself is gone.
    second = {**base, "cited": {resume_preparation._key(ev, "X1.2")}}
    kept, why = resume_preparation._select(first, second, {"X1.5"})
    assert not kept and "protected accomplishment" in why
    assert resume_preparation._select(first, {**second, "cited": {resume_preparation._key(ev, "X1.5")}}, {"X1.5"})[0]


def test_substantial_overflow_allows_legitimate_prioritization(client: TestClient, factory: Callable[[], Session],
                                                              model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2, 20), overflow(1))
    focused = {**FIRST, "summary": [], "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5")]}]}  # the 50+ migration dropped
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(focused), reviews=[review(preserve=("X1.5",))])
    work(factory, provider)
    final = current(factory, app_id)
    assert final.prompt_version == "resume-correct-v2" and final.verification["review"]["correction"] == "accepted"


def test_quantified_results_stay_protected_on_a_minor_overflow(client: TestClient, factory: Callable[[], Session],
                                                               model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2, 3), overflow(1))
    focused = {**FIRST, "summary": [], "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5")]}]}
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(focused), reviews=[review(preserve=("X1.5",))])
    work(factory, provider)
    summary = current(factory, app_id).verification["review"]
    assert summary["correction"] == "rejected" and "protected accomplishment" in summary["selection"]


def test_the_applicants_request_outranks_protection(client: TestClient, factory: Callable[[], Session],
                                                    model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    revise(factory, app_id, change("Drop the 50+ migration.", {"action": "remove", "where": "",
                                                               "old": "50+ legacy process automations", "new": ""}))
    without = {**FIRST, "summary": [b("Engineer who keeps test suites green.", "X1.5")], "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5"),
        b("Tracked the work in Jira and packaged services with Docker", "X1.3")]}]}
    provider._replies += [reply(FIRST), reply(without)]  # the writer missed the request; the correction makes it
    provider.reviews.append(review(material=False))
    work(factory, provider)
    final = current(factory, app_id)
    assert final.prompt_version == "resume-correct-v2" and final.verification["review"]["correction"] == "accepted"
    assert [r["status"] for r in final.verification["requests"]] == ["applied"]


def test_a_cited_fact_id_does_not_make_a_reviewer_suggestion_supported(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    from sqlalchemy import func

    from app.models import ProfileStatement
    invented = [{"priority": "material", "kind": "missing_evidence", "where": "Example Consulting",
                 "change": "Mention running Kubernetes clusters.", "facts": ["X1.5"]}]
    stretched = {**FIRST, "experience": [{"ref": "X1", "bullets": [
        b("Operated Kubernetes clusters running 152 daily automated tests", "X1.5"),
        b("Converted 50+ legacy process automations to flows", "X1.2")]}]}
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(stretched), reviews=[review(recs=invented)])
    with factory() as session:
        statements = session.scalar(select(func.count()).select_from(ProfileStatement))
    work(factory, provider)
    final = current(factory, app_id)
    assert final.prompt_version == "resume-draft-v13" and "Kubernetes" not in json.dumps(final.content)
    assert "more check findings" in final.verification["review"]["selection"]
    assert "Kubernetes" not in json.dumps(final.evidence)  # advice never becomes evidence
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(ProfileStatement)) == statements


def test_a_factual_concern_is_acted_on_even_when_the_page_fits(client: TestClient, factory: Callable[[], Session],
                                                               model: Any) -> None:  # noqa: F811
    concern = [{"where": "summary", "concern": "The summary attributes the 50+ migration to test work.",
                "facts": ["X1.2"]}]
    app_id, provider = start(client, factory, model, reply(WRITTEN), ProviderError("timeout", "slow", reason="timeout"),
                             reviews=[review(material=False, concerns=concern)])
    work(factory, provider)
    assert len(provider.calls) == 2  # the concern got its one correction attempt although the résumé fits
    summary = current(factory, app_id).verification["review"]
    assert summary["correction_reasons"] == ["review"] and summary["correction"] == "failed"
    assert any("accuracy concern" in u for u in summary["unresolved"])  # reported, not silently dropped


def test_advisory_findings_alone_never_trigger_a_correction(client: TestClient, factory: Callable[[], Session],
                                                            model: Any) -> None:  # noqa: F811
    flagged = {**FIRST, "experience": [{"ref": "X1", "bullets": [
        b("Operated Kubernetes clusters running 152 daily automated tests", "X1.5")]}]}
    app_id, provider = start(client, factory, model, reply(flagged), reviews=[review(material=False)])
    work(factory, provider)
    summary = current(factory, app_id).verification["review"]
    assert len(provider.calls) == 1 and summary["correction"] == "not_needed"
    assert any("check finding" in u for u in summary["unresolved"])  # disclosed for the applicant to judge


# --- Found in the real-model evaluation (fixed) ---------------------------------------------------------------------

def test_version_numbers_and_bare_fragments_are_not_protected_results() -> None:
    q = resume_preparation.quantified
    assert not q("Framework uses Java 17, headless browser execution and GitHub Actions")
    assert not q("Built on Node.js 20 and React 18") and not q("30%.")
    assert q("Reduced release preparation time by 30%.") and q("Upgraded to Python 3.12 across 40 services")
    assert q("Resolved failures across 152 daily automated tests") and q("Cut inventory risk by $100K")


def test_folding_a_project_whose_only_number_is_a_version_is_allowed(
        client: TestClient, factory: Callable[[], Session], model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    fake_layout(monkeypatch, overflow(2, 7), overflow(2, 3))
    with_version = {**FIRST, "projects": [{"ref": "P1", "bullets": [
        b("Framework uses Java 17 and headless browser execution", "P1.2")]}]}
    folded = {**with_version, "projects": [], "omitted": ["P1"]}
    app_id, provider = start(client, factory, model, reply(with_version), reply(folded),
                             reviews=[review(preserve=("X1.5",))])
    work(factory, provider)
    summary = current(factory, app_id).verification["review"]
    assert summary["correction"] == "accepted"  # overflow reduced; "Java 17" is a version, not a result
    assert summary["unresolved"][0].startswith("Still 2 pages: about 3 lines")


def test_the_correction_prompt_states_the_length_limit_and_paid_additions() -> None:
    c = " ".join(v5.SYSTEM_PROMPT_CORRECT.split())
    assert "within 300 characters and 6 fact ids" in c and "add nothing unless a larger cut elsewhere pays for it" in c


def test_a_failed_correction_keeps_its_draft_id_for_diagnosis(client: TestClient, factory: Callable[[], Session],
                                                              model: Any) -> None:  # noqa: F811
    long = {**FIRST, "experience": [{"ref": "X1", "bullets": [b("x" * 301, "X1.5")]}]}
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(long), reviews=[review()])
    work(factory, provider)
    correction = prep(factory, app_id).operation["correction"]
    assert correction["status"] == "failed" and correction["draft"]
    failed = [d for d in all_drafts(factory, app_id) if str(d.id) == correction["draft"]][0]
    assert failed.status == "failed" and failed.error_type == "invalid_response"
    assert current(factory, app_id).prompt_version == "resume-draft-v13"  # the reviewed candidate stays


# --- Migration 0037 -----------------------------------------------------------------------------------------------

def test_migration_0037_adds_the_durable_budget_and_round_trips() -> None:
    import os

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import DBAPIError

    from app.config import get_settings
    db = f"careerops_bench_pytest_mig37_{os.getpid()}"
    admin = create_engine(get_settings().database_url("postgres"), isolation_level="AUTOCOMMIT")
    cfg = Config("alembic.ini")
    cfg.attributes["database_name"] = db
    scratch = None
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{db}"'))
        command.upgrade(cfg, "0036")
        scratch = create_engine(get_settings().database_url(db))
        job, app_id = uuid.uuid4(), uuid.uuid4()
        with scratch.begin() as conn:
            conn.execute(text("INSERT INTO jobs (id, company, title, created_at, updated_at) VALUES (:id, 'Fictional Co', 'Engineer', now(), now())"), {"id": job})
            conn.execute(text("INSERT INTO applications (id, job_id, status, preparation_started_at, created_at, updated_at) VALUES (:id, :job, 'preparing', now(), now(), now())"),
                         {"id": app_id, "job": job})
            conn.execute(text("INSERT INTO resume_preparations (application_id, status, task, model_id, attempts) VALUES (:id, 'ready', 'generate', 'm', 1)"),
                         {"id": app_id})
        command.upgrade(cfg, "0037")
        with scratch.begin() as conn:  # existing rows: no calls used, no operation in progress
            assert conn.execute(text("SELECT provider_calls, operation FROM resume_preparations")).one() == (0, {})
        for bad in (-1, 5):
            with pytest.raises(DBAPIError, match="ck_resume_preparations_provider_calls"), scratch.begin() as conn:
                conn.execute(text("UPDATE resume_preparations SET provider_calls = :n"), {"n": bad})
        command.downgrade(cfg, "0036")
        with scratch.begin() as conn:
            cols = set(conn.execute(text("SELECT column_name FROM information_schema.columns "
                                         "WHERE table_name = 'resume_preparations'")).scalars())
            assert not cols & {"provider_calls", "operation"}
            assert conn.execute(text("SELECT status, attempts FROM resume_preparations")).one() == ("ready", 1)
        command.upgrade(cfg, "head")
    finally:
        if scratch is not None:
            scratch.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)'))
        admin.dispose()
