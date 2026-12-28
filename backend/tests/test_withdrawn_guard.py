"""The withdrawn-claim guard: a line restating what the applicant corrected or removed is flagged, but an accurate,
shortened wording of a still-true accomplishment isn't flagged merely because it resembles an older paraphrase. The
first case is the false positive found in the final Phase 5 benchmark, with fictional names. Deterministic only."""

import dataclasses

import pytest

from app.agent import resume_draft_v5 as v5
from app.agent.resume_facts import build_evidence
from app.schemas import ApplicantSnapshot

SNAPSHOT = ApplicantSnapshot.model_validate({
    "experience": [
        {"employer": "Example Consulting", "title": "Software Engineer", "start_year": 2021, "end_year": 2025,
         "description": "- Migrated more than 50 legacy Salesforce Process Builder automations into Apex triggers, "
                        "Apex classes and Salesforce Flows within a large enterprise Salesforce codebase.\n"
                        "- Investigated production incidents using Splunk and OpenShift, improving root-cause "
                        "diagnostics by approximately 30%.\n"
                        "- Reduced record-update times by 40% with an inline-editing component.\n"
                        "- Worked on a team of five engineers on the billing migration."},
        {"employer": "Example Bank", "title": "Analyst", "start_year": 2019, "end_year": 2021,
         "description": "- Prepared weekly reconciliation reports for the finance team."}],
    "projects": [{"name": "Tracker", "description": "- Implemented validation of AI-generated resume drafts against "
                                                    "source facts, with per-line citations, human review and editing."}],
})
# What the applicant replaced or removed: a paraphrase replaced by more precise wording, a redundant generic
# description, a fragmentary first version, an obsolete feature, a corrected number and a corrected role.
WITHDRAWN = (
    "Migrated over 50 legacy Process Builder automations into Apex and Flows",
    "Refactored 50+ legacy business-process automations into maintainable backend services and event-driven workflows.",
    "Investigated production incidents with Splunk, improving root-cause diagnostics by approximately",
    "Implemented resume validation, source-fact citations, human review, editing, and immutable approval of "
    "AI-generated drafts.",
    "Reduced record-update times by 60% with an inline-editing component.",
    "Led a team of five engineers on the billing migration.",
)
EVIDENCE = dataclasses.replace(build_evidence(SNAPSHOT), withdrawn=WITHDRAWN)


def flagged(text: str, *facts: str, project: bool = False) -> bool:
    bullet = {"text": text, "facts": list(facts)}
    output = v5.ResumeDraftOutputV5.model_validate({
        "summary": [], "experience": [] if project else [{"ref": "X1", "bullets": [bullet]}],
        "projects": [{"ref": "P1", "bullets": [bullet]}] if project else [], "skill_groups": [], "education": [],
        "omitted": [], "gaps": []})
    return "withdrawn_fact" in {i.code for i in v5.check(EVIDENCE, output).issues}


def test_the_facts_are_where_the_cases_expect_them() -> None:
    assert EVIDENCE.facts["X1.1"].text.startswith("Migrated more than 50")
    assert EVIDENCE.facts["X2.1"].text.startswith("Prepared weekly reconciliation")
    assert EVIDENCE.facts["P1.1"].text.startswith("Implemented validation")


# 1. The benchmark's false positive: an accurate shortening of the current statement resembles the older paraphrase.
def test_an_accurate_shortening_of_the_current_migration_statement_is_not_a_withdrawn_claim() -> None:
    assert not flagged("Migrated more than 50 legacy Salesforce Process Builder automations into Apex triggers, classes "
                       "and Salesforce Flows", "X1.1")


# 2. A statement superseded by more accurate wording (the number completed): a shortened current claim passes.
def test_a_shortened_wording_of_a_superseded_statement_passes() -> None:
    assert not flagged("Investigated production incidents with Splunk and OpenShift, improving root-cause diagnostics "
                       "by about 30%", "X1.2")


# 3. An obsolete project feature stays withdrawn even though the rest of the line is current.
def test_a_retracted_project_feature_is_still_flagged() -> None:
    assert flagged("Implemented validation of AI-generated resume drafts with source-fact citations, human review and "
                   "immutable approval", "P1.1", project=True)
    assert not flagged("Implemented validation of AI-generated resume drafts against source facts, with per-line "
                       "citations and human review", "P1.1", project=True)


# 4. A corrected number: the old figure is flagged, the current one isn't.
def test_a_corrected_number_is_flagged_and_the_current_one_is_not() -> None:
    assert flagged("Reduced record-update times by 60% with an inline-editing component", "X1.3")
    assert not flagged("Reduced record-update times by 40% with an inline-editing component", "X1.3")


# 5. Attribution: the same wording cited to another employer's fact isn't supported by its citation.
def test_a_line_cited_to_another_records_fact_gets_no_exemption() -> None:
    line = "Migrated more than 50 legacy Salesforce Process Builder automations into Apex triggers, classes and " \
           "Salesforce Flows"
    output = v5.ResumeDraftOutputV5.model_validate({
        "summary": [], "experience": [{"ref": "X2", "bullets": [{"text": line, "facts": ["X2.1"]}]}], "projects": [],
        "skill_groups": [], "education": [], "omitted": [], "gaps": []})
    assert "withdrawn_fact" in {i.code for i in v5.check(EVIDENCE, output).issues}


# 6. Current evidence combined with an obsolete detail of another withdrawn description.
def test_current_evidence_combined_with_an_obsolete_detail_is_flagged() -> None:
    assert flagged("Migrated more than 50 legacy Salesforce Process Builder automations into Apex triggers and "
                   "event-driven workflows", "X1.1")


# 7. A cited active fact that doesn't support the whole claim: a technology or number it never states.
@pytest.mark.parametrize("line", [
    "Migrated more than 50 legacy Salesforce Process Builder automations into Apex triggers and Kubernetes services",
    "Migrated more than 80 legacy Salesforce Process Builder automations into Apex triggers, classes and Flows",
])
def test_a_citation_that_does_not_support_the_whole_claim_gets_no_exemption(line: str) -> None:
    assert flagged(line, "X1.1")


# 8. A genuine factual retraction isn't overridden because a similar active statement exists.
def test_a_retracted_role_is_flagged_despite_a_similar_active_statement() -> None:
    assert flagged("Led a team of five engineers on the billing migration", "X1.4")
    assert not flagged("Worked on a team of five engineers on the billing migration", "X1.4")
