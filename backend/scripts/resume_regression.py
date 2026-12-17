"""Résumé regression and model comparison on a restored scratch copy (`careerops_regress*` databases only).

Runs résumé generations and revisions through the real preparation pipeline (request -> worker step -> checks ->
verification) with real model calls, and writes one JSON line per case as soon as it finishes.

    python -m scripts.resume_regression CASES.json OUT.jsonl --models openrouter:anthropic/claude-haiku-5.5

CASES.json (kept outside the repository: it names the applicant's applications):
    [{"name": "K-gen", "application_id": "...", "task": "generate"},
     {"name": "K-rev", "application_id": "...", "task": "revise", "base_draft_id": "...",
      "requests": [{"message_id": "...", "checklist": [{"action": "add", "where": "...", "old": "", "new": "..."}]}]}]
A revision request's verbatim text is read from its conversation message, so it's exactly what the applicant wrote.
--prompts v10,v11 runs every case with each prompt set (generation / revision versions, PROMPT_SETS) for a side-by-side
comparison; by default the current defaults are used. Each line records its prompt_version and, for v11, the writer's
hiring_analysis.

Isolation: one instance at a time (a PostgreSQL advisory lock held for the whole run; a second instance exits at once),
refused while any preparation is queued or running, and before every case the preparation row is reset and messages
added since the run started are removed, so every model sees identical inputs. Scratch copies only: the database name is
checked before anything is written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, text, update

from app.agent import resume_versions
from app.config import get_generation_settings
from app.db import get_session_factory
from app.models import AgentRun, Application, ConversationMessage, DocumentDraft, ResumePreparation
from app.services import conversations, document_drafts, resume_documents
from app.services import resume_preparation as prep
from app.services.document_drafts import view

LOCK = 4_041_099  # this script only
PREFIX = "careerops_regress"


def words(content: dict[str, Any]) -> int:
    texts = [x["text"] for x in content["summary"]]
    texts += [b["text"] for sec in content["experience"] + content["projects"] for b in sec["bullets"]]
    texts += [n for g in content.get("skill_groups", []) for n in g["skills"]]
    return sum(len(t.split()) for t in texts)


def resume_lines(resume: Any) -> list[str]:
    lines = ["SUMMARY: " + " ".join(x.text for x in resume.summary),
             "SKILLS: " + " | ".join(f"{g.category}: {', '.join(g.skills)}" for g in resume.skill_groups)]
    for sec in resume.experience:
        lines.append(f"## {sec.name} — {sec.title}")
        for g in sec.groups:
            if g.heading:
                lines.append(f"  [{g.heading}]")
            lines += [f"   - {b.text}" for b in g.bullets]
    for sec in resume.projects:
        lines.append(f"## PROJECT {sec.name}")
        lines += [f"   - {b.text}" for b in sec.bullets]
    return lines


def reset(factory, case: dict[str, Any], since: datetime) -> None:
    app_id = uuid.UUID(case["application_id"])
    with factory() as s, s.begin():
        s.execute(update(Application).where(Application.id == app_id)
                  .values(status="preparing", applied_date=None, follow_up_date=None))
        conversation = conversations.find(s, app_id)
        if conversation is not None:  # notes from earlier cases would change the next case's context
            s.execute(delete(ConversationMessage).where(ConversationMessage.conversation_id == conversation.id,
                                                        ConversationMessage.created_at > since))
        row = s.get(ResumePreparation, app_id, with_for_update=True)
        base = uuid.UUID(case["base_draft_id"]) if case.get("base_draft_id") else None
        if row is None:
            s.add(ResumePreparation(application_id=app_id, status="ready", task="generate", draft_id=base, requests=[], model_id="",
                                    questions_asked=True))
        else:
            row.status, row.task, row.draft_id, row.requests, row.error, row.instruction = "ready", "generate", base, [], None, None
            row.runner = row.claimed_at = None
            row.attempts = 0


def run_case(factory, settings, case: dict[str, Any], model_id: str) -> dict[str, Any]:
    app_id = uuid.UUID(case["application_id"])
    started = datetime.now(UTC)
    t0 = time.monotonic()
    with factory() as s:
        if case["task"] == "revise":
            for r in case["requests"]:
                message = s.get(ConversationMessage, uuid.UUID(r["message_id"]))
                change = {"verbatim": message.content, "instruction": r.get("instruction") or message.content[:300],
                          "checklist": r["checklist"], "message_id": r["message_id"], "at": started.isoformat()}
                prep.request(s, settings, app_id, task="revise", model_id=model_id, change=change, start=False)
            prep.request(s, settings, app_id, task="generate", model_id=model_id)  # "Generate updated résumé"
        else:
            prep.request(s, settings, app_id, task=case["task"], model_id=model_id)
        s.commit()
    while prep.run_next(factory, settings):
        pass
    seconds = round(time.monotonic() - t0, 1)
    with factory() as s:
        row = s.get(ResumePreparation, app_id)
        drafts = s.scalars(select(DocumentDraft).where(DocumentDraft.application_id == app_id,
                                                       DocumentDraft.created_at >= started)
                           .order_by(DocumentDraft.created_at)).all()
        runs = s.scalars(select(AgentRun).where(AgentRun.started_at >= started)  # one instance: all calls are this case's
                         .order_by(AgentRun.started_at)).all()
        out: dict[str, Any] = {
            "case": case["name"], "model": model_id, "task": case["task"], "status": row.status,
            "error": row.error, "pending_requests": len(row.requests or []), "seconds": seconds,
            "kept_base": str(row.draft_id) == case.get("base_draft_id") if case.get("base_draft_id") else None,
            "cost_usd": round(sum(float(r.reported_cost_usd or r.estimated_cost_usd or 0) for r in runs), 6),
            "calls": [{"kind": r.kind, "model": r.model, "status": r.status, "error_type": r.error_type, "input_tokens": r.input_tokens,
                       "output_tokens": r.output_tokens,
                       "seconds": round((r.finished_at - r.started_at).total_seconds(), 1) if r.finished_at else None,
                       "cost_usd": float(r.reported_cost_usd or r.estimated_cost_usd or 0),
                       "diagnostics": r.diagnostics} for r in runs],
            "attempts": [{"draft": str(d.id)[:8], "status": d.status, "error_type": d.error_type} for d in drafts],
        }
        final = s.get(DocumentDraft, row.draft_id) if row.draft_id else None
        if final is not None and final.created_at >= started and final.content:
            v = view(s, final, False)
            out |= {"draft": str(final.id), "prompt_version": final.prompt_version, "words": words(final.content),
                    "pages": resume_documents.estimate_pages(s, app_id, final.id).pages,
                    "findings": sorted(f"{i.severity}:{i.code}@{i.location}" for i in v["report"].issues)
                    if v["report"] else [],
                    "verification": final.verification, "resume": resume_lines(v["resume"]),
                    "hiring_analysis": (final.generated or {}).get("hiring_analysis")}
    return out


# Prompt sets for comparisons: (initial generation, revision). Both render with resume-render-v4.
PROMPT_SETS = {"v10": ("resume-draft-v10", "resume-revise-v4"), "v11": ("resume-draft-v11", "resume-revise-v5")}
DEFAULT_PROMPTS = (resume_versions.PROMPT_VERSION, resume_versions.REVISE_PROMPT_VERSION)


def use_prompts(name: str | None) -> None:
    generate, revise = PROMPT_SETS[name] if name else DEFAULT_PROMPTS
    document_drafts.PROMPT_VERSION = generate  # what a new draft records
    resume_versions.REVISE_PROMPT_VERSION = revise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cases")
    parser.add_argument("out")
    parser.add_argument("--models", required=True, help="comma-separated allowlisted model ids")
    parser.add_argument("--only", default="", help="comma-separated case names (default: all)")
    parser.add_argument("--prompts", default="", help=f"comma-separated prompt sets {sorted(PROMPT_SETS)} (default: current)")
    args = parser.parse_args()
    prompt_sets: list[str | None] = [p.strip() for p in args.prompts.split(",") if p.strip()] or [None]
    if unknown_sets := [p for p in prompt_sets if p not in PROMPT_SETS and p is not None]:
        print(f"Unknown prompt sets: {unknown_sets}", file=sys.stderr)
        return 2
    factory = get_session_factory()
    settings = get_generation_settings()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    if unknown := [m for m in models if settings.find(m) is None]:
        print(f"Not in GENERATION_MODELS: {unknown}", file=sys.stderr)
        return 2
    cases = json.load(open(args.cases))
    if args.only:
        cases = [c for c in cases if c["name"] in args.only.split(",")]
    lock = factory()  # held for the whole run: a second instance can't start
    name = lock.execute(text("select current_database()")).scalar()
    if not str(name).startswith(PREFIX):
        print(f"Refused: {name} isn't a {PREFIX}* scratch copy", file=sys.stderr)
        return 2
    if not lock.execute(text("select pg_try_advisory_lock(:k)"), {"k": LOCK}).scalar():
        print("Refused: another regression run holds the lock", file=sys.stderr)
        return 3
    busy = lock.scalar(select(func.count()).select_from(ResumePreparation)
                       .where(ResumePreparation.status.in_(("queued", "preparing"))))
    if busy:
        print(f"Refused: {busy} preparation(s) queued or running", file=sys.stderr)
        return 3
    since = datetime.now(UTC)
    with open(args.out, "a", encoding="utf-8") as out:
        for model_id, prompt_set in [(m, p) for p in prompt_sets for m in models]:
            use_prompts(prompt_set)
            for case in cases:
                reset(factory, case, since)
                print(f"{datetime.now(UTC):%H:%M:%S} {case['name']} {model_id} ...", flush=True)
                try:
                    result = run_case(factory, settings, case, model_id)
                except Exception as exc:  # one case's failure never stops the comparison
                    result = {"case": case["name"], "model": model_id, "status": "runner_error",
                              "error": type(exc).__name__}
                out.write(json.dumps(result, default=str) + "\n")
                out.flush()
                print(f"  -> {result['status']} pages={result.get('pages')} words={result.get('words')} "
                      f"{result.get('seconds')}s ${result.get('cost_usd')} calls="
                      f"{[c['error_type'] or 'ok' for c in result.get('calls', [])]}", flush=True)
    lock.execute(text("select pg_advisory_unlock(:k)"), {"k": LOCK})
    lock.close()
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # nothing left to finish: don't wait on library helper threads/processes (the last run lingered)
