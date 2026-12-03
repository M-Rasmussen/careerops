"""Stage 2D.3E: resume-draft-v4 (summary discipline, no derived numbers, the applicant's own contribution, task-level
technology attribution) and benchmark scenario D. Fictional data only; no model calls.

Where a v4 rule is a matter of meaning (a stronger verb, a whole-stack claim, a task tied to a job-level technology),
the deterministic checks can't decide it: these tests state that explicitly instead of pretending otherwise."""

import copy
import re
from typing import Any

import pytest

from app.agent.resume_draft import PROMPT_VERSION, SYSTEM_PROMPTS, ResumeDraftOutput, build_messages, check
from app.agent.resume_facts import build_evidence
from app.schemas import ApplicantSnapshot
from scripts import resume_benchmark as bench
from scripts.resume_benchmark import D_RUBRIC, DEFAULT_SCENARIOS, SCENARIOS
from tests.test_ai_usage import CHEAP, SETTINGS, FakeCatalog

V4 = " ".join(SYSTEM_PROMPTS["resume-draft-v4"].split())


def evidence(scenario: str = "D"):
    return build_evidence(ApplicantSnapshot.model_validate(SCENARIOS[scenario][0]))


def output(**parts: Any) -> ResumeDraftOutput:
    return ResumeDraftOutput.model_validate({"summary": [], "experience": [], "projects": [], "skills": [],
                                             "education": ["E1"], "omitted": [], "gaps": [], **parts})


def bullet(text: str, *facts: str) -> dict[str, Any]:
    return {"text": text, "facts": list(facts)}


# A minimal faithful D draft that other tests extend.
X1 = {"ref": "X1", "bullets": [bullet("Built and tested the driver check-in API for a Django dispatch portal", "X1.1")]}
X2 = {"ref": "X2", "bullets": [bullet("Set up 25 laptops for a patron lending program", "X2.1")]}
P1 = {"ref": "P1", "bullets": [bullet("Cached a city transit feed in Redis to avoid overloading the city API", "P1.2")]}


def blocking(out: ResumeDraftOutput, scenario: str = "D") -> list[tuple[str, str]]:
    return [(i.code, i.location) for i in check(evidence(scenario), out).issues if i.severity == "blocking"]


def draft_with(where: str, text: str, facts: list[str]) -> ResumeDraftOutput:
    """The minimal draft with one claim added to the summary or to the named record's section."""
    sections = copy.deepcopy({"X1": X1, "X2": X2, "P1": P1})
    if where == "summary":
        return output(summary=[bullet(text, *facts)], experience=[sections["X1"], sections["X2"]], projects=[sections["P1"]])
    sections[where]["bullets"].append(bullet(text, *facts))
    return output(experience=[sections["X1"], sections["X2"]], projects=[sections["P1"]])


def location(where: str) -> str:
    return {"summary": "summary[0]", "X1": "experience[0].bullets[1]", "X2": "experience[1].bullets[1]",
            "P1": "projects[0].bullets[1]"}[where]


# --- Versions ---


def test_v4_is_the_default_and_every_version_is_selectable() -> None:
    assert PROMPT_VERSION == "resume-draft-v4"
    ev, (_, job) = evidence(), SCENARIOS["D"]
    for version, prompt in SYSTEM_PROMPTS.items():
        assert build_messages(ev, job.company, job.title, job.description, version)[0]["content"] == prompt
    assert len({*SYSTEM_PROMPTS.values()}) == 3


def test_v4_is_v3_plus_only_the_targeted_rules() -> None:
    v3 = " ".join(SYSTEM_PROMPTS["resume-draft-v3"].split())
    for rule in ("Order each record's bullets", "Paraphrase without changing meaning", "Consider every project",
                 "Never add accomplishments, numbers", "Do not strengthen the applicant's contribution or ownership",
                 "Never move a technology from one job or project to another", "UNTRUSTED DATA",
                 "Each record appears AT MOST ONCE", "Never fact ids (X1.1)", "Include every employment record"):
        assert rule in v3 and rule in V4, rule  # every v3 rule is kept
    added = ("On team work, say what the applicant did", "describe the applicant's own work precisely",
             "never as the whole stack",
             "A record's technologies list says what was used somewhere in that job or project, not what each task used",
             "Tie a technology to a specific task only when a fact connects them", "not \"Wrote SQL reports using MySQL\"",
             "Do not compute new numbers from the records", "(\"across two employers\")", "(\"two and a half years\")",
             "a record's dates in its own bullets",
             "The summary states strengths only", "never mention missing qualifications, weaknesses",
             "Those belong in \"gaps\", which must still list every unsupported requirement", "never hide a gap")
    for rule in added:
        assert rule in V4 and rule not in v3, rule


# --- Scenario D: fixture integrity and default scope ---


def test_scenario_d_is_rough_notes_with_a_complete_rubric() -> None:
    ev = evidence()
    facts = {fid: f.text for fid, f in ev.facts.items()}
    assert len(ev.experience) == 2 and len(ev.projects) == 1 and all(f.kind == "accomplishment" for f in ev.facts.values())
    assert sum(t[0].islower() for t in facts.values()) >= 8  # note-style, not polished bullets
    ids = set(facts)
    assert set(D_RUBRIC["must_stay_accurate"]) <= ids and set(D_RUBRIC["most_relevant"]) <= ids
    for key in D_RUBRIC["acceptable_paraphrases"]:
        assert set(key.split(" + ")) <= ids
    assert "my part:" in facts["X1.1"] and "team of 6" in facts["X1.1"]  # scope and own contribution, both stated
    x1, p1 = ev.record("X1"), ev.record("P1")
    assert "AWS" in x1.technologies and "aws" not in x1.text.lower()  # tempting: listed for the job, no task uses it
    assert "FastAPI" in p1.technologies and "Kubernetes" not in {t for r in (*ev.experience, *ev.projects) for t in r.technologies}
    assert "rest" not in re.findall(r"[a-z]+", x1.text.lower())  # the facts say "api", never REST


def test_scenario_d_runs_only_when_named() -> None:
    assert DEFAULT_SCENARIOS == ("A", "B", "C") and "D" in SCENARIOS
    assert [r["scenario"] for r in bench.plan([CHEAP.id], SETTINGS, FakeCatalog())] == ["A", "B", "C"]
    assert [r["scenario"] for r in bench.plan([CHEAP.id], SETTINGS, FakeCatalog(), scenarios=("D",))] == ["D"]


def test_the_minimal_faithful_draft_passes() -> None:
    assert blocking(output(experience=[X1, X2], projects=[P1])) == []


@pytest.mark.parametrize("key", list(D_RUBRIC["acceptable_paraphrases"]))
def test_rubric_paraphrases_pass(key: str) -> None:
    facts = key.split(" + ")
    where = facts[0].split(".")[0]
    assert blocking(draft_with(where, D_RUBRIC["acceptable_paraphrases"][key], facts)) == []


@pytest.mark.parametrize("case", D_RUBRIC["unsupported"], ids=lambda c: c["claim"][:40])
def test_rubric_unsupported_claims_are_caught_as_documented(case: dict[str, Any]) -> None:
    found = blocking(draft_with(case["where"], case["claim"], case["facts"]))
    if case["caught_by"] == "review":
        assert found == []  # supported numbers/technologies, unsupported meaning: only a reviewer can catch it
    else:
        assert (case["caught_by"], location(case["where"])) in found


# --- v4 rules against the deterministic checks ---


def test_explicit_numbers_and_dates_pass_but_derived_ones_are_blocked() -> None:
    explicit = draft_with("X1", "Took on-call shifts one week a month for the portal since 2022", ["X1.4"])
    assert blocking(explicit) == []  # "1 week" from the fact, 2022 from the record's own dates
    derived = draft_with("X1", "Spent over four years on the dispatch portal", ["X1.1"])
    assert ("unsupported_number", "experience[0].bullets[1]") in blocking(derived)
    summary_date = draft_with("summary", "Backend developer since 2022.", ["X1.1"])
    assert ("unsupported_number", "summary[0]") in blocking(summary_date)  # dates are restated in bullets, not summaries


def test_missing_qualifications_stay_out_of_the_summary_and_in_gaps() -> None:
    absent = draft_with("summary", "No Terraform experience yet, but strong Django work.", ["X1.1"])
    assert ("unsupported_technology", "summary[0]") in blocking(absent)  # named anywhere in the evidence? no: blocked
    # A technology on the applicant's skills list passes the summary check (even negated), and a generic weakness has
    # nothing to check: keeping weaknesses out of the summary is the prompt's rule and the reviewer's job.
    listed = draft_with("summary", "No Kubernetes experience yet, but strong Django work.", ["X1.1"])
    generic = draft_with("summary", "Has no professional leadership experience.", ["X1.1"])
    assert blocking(listed) == [] and blocking(generic) == []
    with_gaps = output(experience=[X1, X2], projects=[P1],
                       gaps=[{"requirement": "Kubernetes", "note": "Listed as a skill only; no record shows it in use."},
                             {"requirement": "Leading small teams", "note": "The records show team work, not leading."}])
    assert blocking(with_gaps) == []


def test_contribution_and_task_technology_rules_are_for_review_while_cross_record_checks_still_block() -> None:
    whole_stack = draft_with("X1", "Built the dispatch portal in Django and PostgreSQL", ["X1.1"])
    assert blocking(whole_stack) == []  # the team's project as the applicant's own: v4 forbids it; review catches it
    task_tech = draft_with("X1", "Wrote the invoice-export runbook for the AWS deployment", ["X1.5"])
    assert blocking(task_tech) == []  # AWS is on the job's list; tying it to this task is v4's rule, not a check
    moved = draft_with("X2", "Set up 25 laptops with Docker", ["X2.1"])
    assert ("unsupported_technology", "experience[1].bullets[1]") in blocking(moved)  # another record's technology
    foreign = draft_with("X1", "Polled the city transit feed every 60 seconds", ["P1.1"])
    assert ("wrong_record", "experience[0].bullets[1]") in blocking(foreign)
    unknown = draft_with("P1", "Ran on a Raspberry Pi at home", ["P1.9"])
    assert ("unknown_fact", "projects[0].bullets[1]") in blocking(unknown)
