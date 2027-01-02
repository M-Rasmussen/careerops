"""Phase 5 stabilization: the writer's length guidance measured on the template (resume-draft-v12 / resume-revise-v6),
the structured output limits stated to every writer, and the correction's overflow inputs (lines to free with a safety
margin, how bullets wrap, material recommendations first). Prompt text and inputs only: whether a real model follows
them needs a real-model evaluation. Scripted models and a fictional profile only."""

import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.agent import resume_draft_v5 as v5, resume_versions as versions
from app.services import resume_preparation, resume_render_v4 as r4
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_ai_usage import factory  # noqa: F401 (fixture)
from tests.test_hiring_review import BETTER, WRITTEN, fake_layout, overflow, review, start
from tests.test_resume_assistant import work
from tests.test_resume_v8 import b


def flat(text: str) -> str:
    return " ".join(text.split())


# --- Writer guidance ------------------------------------------------------------------------------------------------

def test_v12_and_revise_v6_and_what_replaced_them_use_render_v4() -> None:
    assert versions.PROMPT_VERSION == "resume-draft-v13" and versions.REVISE_PROMPT_VERSION == "resume-revise-v7"  # other examples only
    for version in ("resume-draft-v12", "resume-revise-v6", "resume-draft-v13", "resume-revise-v7"):
        assert version in v5.INTERVIEW_VERSIONS and version in v5.FAMILY and version in v5.BASELINE_VERSIONS
        assert version in v5.RENDER_V4_VERSIONS and version in v5.V8_VERSIONS
    assert "resume-revise-v6" in v5.REVISING and "resume-draft-v12" not in v5.REVISING
    assert versions.response_format("resume-draft-v12") == versions.response_format("resume-draft-v11")
    # Earlier drafts keep their own instructions.
    assert versions.SYSTEM_PROMPTS["resume-draft-v11"] == v5.SYSTEM_PROMPT_V11
    assert versions.SYSTEM_PROMPTS["resume-revise-v5"] == v5.SYSTEM_PROMPT_REVISE_V5


@pytest.mark.parametrize("new, old", [(v5.SYSTEM_PROMPT_V12, v5.SYSTEM_PROMPT_V11),
                                      (v5.SYSTEM_PROMPT_REVISE_V6, v5.SYSTEM_PROMPT_REVISE_V5)])
def test_only_the_length_paragraph_and_the_stated_limits_change(new: str, old: str) -> None:
    restored = new.replace(v5._V12_LENGTH, v5.OLD_LENGTH_V11).replace(v5.OUTPUT_LIMITS, "")
    assert restored == old
    for part in (v5._SOURCES, v5._OUTPUT, v5._LIMITS):  # sources, output format and hard limits verbatim
        assert part in new


def test_the_length_guidance_is_measured_capacity_with_headroom_not_a_quota() -> None:
    p = flat(v5.SYSTEM_PROMPT_V12)
    assert re.findall(r"\d+\s*-\s*\d+ words", p) == ["330-350 words"]  # the only word figure
    assert "400-450 words" not in p
    assert not re.search(r"\d+\s*-\s*\d+ (?:bullets|technical skills|skills)\b", p)  # no bullet or skill quotas
    for phrase in ("leave 2-3 lines free", "moves a whole section to page two", "That is the page's capacity, not a target",
                   "no valuable accomplishment cut needlessly", "ends a line earlier"):
        assert phrase in p


# --- Output limits: stated, and consistent with what validation enforces ----------------------------------------------

def limits() -> dict[str, int]:
    s = v5.ResumeDraftOutputV5.model_json_schema()
    d = s["$defs"]
    return {"text": d["CitedText"]["properties"]["text"]["maxLength"],
            "facts": d["CitedText"]["properties"]["facts"]["maxItems"],
            "summary": s["properties"]["summary"]["maxItems"],
            "job_bullets": d["EmploymentDraft"]["properties"]["bullets"]["maxItems"],
            "project_bullets": d["SectionDraft"]["properties"]["bullets"]["maxItems"],
            "categories": s["properties"]["skill_groups"]["maxItems"],
            "skills": d["SkillGroupDraft"]["properties"]["skills"]["maxItems"]}


def test_the_stated_limits_match_the_validated_schema() -> None:
    lim, text = limits(), flat(v5.OUTPUT_LIMITS)
    assert lim == {"text": 300, "facts": 6, "summary": 3, "job_bullets": 12, "project_bullets": 8, "categories": 8,
                   "skills": 20}
    for phrase in (f"at most {lim['text']} characters and at most {lim['facts']} fact ids",
                   f"the summary at most {lim['summary']} sentences", f"at most {lim['job_bullets']} bullets per job",
                   f"{lim['project_bullets']} per project",
                   f"at most {lim['categories']} skill categories of at most {lim['skills']} skills"):
        assert phrase in text


@pytest.mark.parametrize("version", ["resume-draft-v12", "resume-revise-v6", "resume-correct-v1", "resume-draft-v13",
                                     "resume-revise-v7", "resume-correct-v2"])
def test_every_current_writer_is_told_the_limits(version: str) -> None:
    assert v5.OUTPUT_LIMITS in versions.SYSTEM_PROMPTS[version]


def test_the_strict_schema_cannot_carry_the_limits_so_validation_enforces_them() -> None:
    # The provider's strict mode gets no length keywords (not every provider accepts them): the prompt is the only way
    # the model learns them, and local validation refuses the whole answer (no extra call is made for it).
    sent = json.dumps(versions.response_format("resume-correct-v1"))
    assert "maxLength" not in sent and "maxItems" not in sent
    ok = {"summary": [], "experience": [], "projects": [], "skill_groups": [], "education": [], "omitted": [], "gaps": []}
    v5.ResumeDraftOutputV5.model_validate(ok | {"summary": [b("x" * 300, "X1.1")]})
    with pytest.raises(ValidationError):
        v5.ResumeDraftOutputV5.model_validate(ok | {"summary": [b("x" * 301, "X1.1")]})
    with pytest.raises(ValidationError):
        v5.ResumeDraftOutputV5.model_validate(ok | {"summary": [b("x", *[f"X1.{i}" for i in range(7)])]})


def test_the_correction_prompt_orders_its_priorities() -> None:
    c = flat(v5.SYSTEM_PROMPT_CORRECT)
    tail = c.split("Priorities, in this order:")[1]
    assert tail.index("1. Facts and requests") < tail.index("2. One page") < tail.index("3. The review")
    for phrase in ("at least lines_to_free lines shorter", "tighten the short_last_lines bullets",
                   "never make the summary longer", "rather than removing it", "Keep the strongest engineering accomplishments",
                   "A recommendation never overrides a request, the facts, or a concise, professionally presented page",
                   "citing a fact id doesn't make every word supported", "keep every preserve fact cited"):
        assert phrase in c


# --- Measurements the correction receives ---------------------------------------------------------------------------

def _resume(*bullets: str) -> dict[str, Any]:
    return {"summary": [{"text": "Engineer."}], "experience": [{"employer": "Example Co", "title": "Engineer",
                                                               "bullets": [{"text": t} for t in bullets]}]}


def test_wrap_finds_bullets_whose_last_line_holds_a_few_words() -> None:
    from reportlab.pdfbase.pdfmetrics import stringWidth
    d = r4.DESIGN
    r4._fonts(d.font)
    avail = (8.5 - 2 * d.margins[0]) * 72 - 12 - r4.bullet_indent(d)
    words, line = "Rebuilt the reporting pipeline so failures point at their cause".split(), []
    nxt = lambda: words[len(line) % len(words)]  # noqa: E731
    while stringWidth(" ".join(line + [nxt()]), f"CO4-{d.font}", d.base[0]) <= avail - 1:
        line.append(nxt())
    one_line, spill_one = " ".join(line), " ".join(line + [nxt()])  # one word too many: a second line of one word
    two_full = " ".join(line) + " " + " ".join(line)
    w = r4.wrap(_resume(one_line, spill_one, two_full), {})
    assert spill_one in w.short_last_lines  # ends in a line of three words or fewer
    assert one_line not in w.short_last_lines and two_full not in w.short_last_lines
    assert w.summary_lines == 1


@pytest.mark.parametrize("reviewed", [False, True])
def test_the_correction_gets_the_lines_to_free_the_wrapping_and_material_recommendations_first(
        client: TestClient, factory: Callable[[], Session], model: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        reviewed: bool) -> None:
    """By default (no review) the overflow alone triggers the correction, which gets the measurements, the protected
    facts and the findings; with the optional review on, its material recommendations come first."""
    monkeypatch.setattr(resume_preparation, "AUTOMATIC_REVIEW", reviewed)
    measured = overflow(2, 3) | {"lines_to_free": 5, "wrap": {"summary_lines": 3, "short_last_lines": ["A bullet"]}}
    fake_layout(monkeypatch, measured, overflow(1))
    recs = [{"priority": "optional", "kind": "wording", "where": "Summary", "change": "Tighten.", "facts": []},
            {"priority": "material", "kind": "missing_evidence", "where": "Example Consulting",
             "change": "Lead with the 152 daily automated tests result.", "facts": ["X1.5"]}]
    app_id, provider = start(client, factory, model, reply(WRITTEN), reply(BETTER), reviews=[review(recs=recs)])
    work(factory, provider)
    assert len(provider.review_calls) == int(reviewed) and len(provider.calls) == 2
    system, user = provider.calls[-1][0]["content"], json.loads(provider.calls[-1][1]["content"])
    assert system == v5.SYSTEM_PROMPT_CORRECT_V2 and v5.OUTPUT_LIMITS in system
    assert user["layout"]["lines_to_free"] == 5 and user["layout"]["wrap"]["short_last_lines"] == ["A bullet"]
    assert user["layout"]["spill_text"] and "renderer" not in user["layout"]
    assert user["preserve"] and "validation_findings" in user and "applicant_evidence" in user
    assert "withdrawn_statements" in user
    if reviewed:
        assert [r["priority"] for r in user["review"]["recommendations"]] == ["material", "optional"]
    else:
        assert "review" not in user


def test_the_correction_prompt_forbids_first_person_and_works_without_a_review() -> None:
    c = flat(v5.SYSTEM_PROMPT_CORRECT)
    assert 'no "I", "my", "me" or "we" anywhere' in c and "for which I wrote the acceptance criteria" in c
    assert "review (only when an independent review ran)" in c and "3. The review, when present." in c
