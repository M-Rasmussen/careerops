"""Stage 2D.7A: "Requirements to Verify". The gaps a draft lists (job requirements its evidence didn't support, written
by the model) are classified here deterministically against that draft's own frozen evidence. No model call, nothing
stored: the result is recomputed when a draft is read, and the gap text itself (requirement and note) is shown
unchanged. It describes the evidence, never the applicant: missing evidence is never presented as a missing skill.

Statuses (CLASSIFIER_VERSION):
- partially_supported: an accomplishment in the evidence shows a technology the requirement names, or most of its
  distinctive words. Related, but the draft still listed it as unsupported, so it's never upgraded to "met".
- not_documented: the profile mentions some of the requirement's words (a fact, a title, a skill or a technology list),
  but no accomplishment shows it: the experience may simply not be written down.
- not_demonstrated: nothing in the evidence mentions any of its distinctive words.
- uncertain: nothing distinctive to compare (or durations whose dates weren't recorded with the draft).
- supported_by_dates: a duration requirement for a role ("2+ years as a software engineer") that the dated employment
  with that role in its title meets as a lower bound. Never written onto a resume.

Word matching is literal (light suffix stripping only): synonyms are missed, which is why the wording of every label
is about what CareerOps found, not about the applicant. Durations are lower bounds: a missing month counts as the
latest start / earliest end in that year, overlapping jobs count once, records without a start year (or a past job
without an end) aren't counted, and a current job runs until `as_of` (the draft's creation)."""

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from app.agent.resume_draft_v5 import _candidates, evidenced
from app.agent.resume_facts import Fact, RecordEvidence, ResumeEvidence, technologies_in

CLASSIFIER_VERSION = "requirements-v1"
Status = Literal["partially_supported", "not_documented", "not_demonstrated", "uncertain", "supported_by_dates"]

# Words that say nothing about what the work was (they appear in almost every requirement or profile).
GENERIC = frozenset("""
a an the and or of in on at to for with by from as is are be being been this that these those any all some such other
our your their its it we you they who which what when where how than then into onto per via etc plus more most least
experience experienced years year yrs strong solid proven demonstrated excellent good great deep hands hand on-hands
knowledge understanding ability able familiarity familiar proficiency proficient expertise expert skill skills skilled
working work works worked use used using utilize utilizing including include includes related relevant similar equivalent
preferred required requirement requirements must should nice minimum least ideally bonus desired plus degree
software engineer engineers engineering develop developer developers development developing build building built
perform performing performed team teams environment environments professional role roles position job company
system systems solution solutions application applications product products project projects tool tools technology
technologies new modern high quality best practice practices across multiple various within based level senior junior
""".split())
_WORD = re.compile(r"[a-z][a-z0-9+#]*(?:[.-][a-z0-9+#]+)*")
_YEARS = re.compile(r"(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)\s*\+?\s*(?:(?:-|–|to)\s*\d+(?:\.\d+)?\s*\+?\s*)?"
                    r"(?:years?|yrs?)\b", re.IGNORECASE)
_NUMBERS = {w: n for n, w in enumerate("one two three four five six seven eight nine ten".split(), start=1)}
_ROLE = re.compile(r"\bas an? ([a-z][a-z /&+-]{2,60}?)(?=$|[,.;:()]| or | and | with | in | at | for | using )",
                   re.IGNORECASE)


def stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def terms(text: str) -> set[str]:
    """Distinctive words, lowercased and lightly stemmed ("reviews", "reviewed", "reviewing" -> "review")."""
    return {stem(w) for w in _WORD.findall(text.casefold()) if w not in GENERIC and len(w) > 1} - GENERIC


@dataclass(frozen=True)
class Duration:
    required_years: float
    months_at_least: int  # dated time that counts (lower bound); 0 when none
    scope: Literal["role", "total"]  # role: jobs whose title has `role`; total: all dated employment
    role: str | None
    records: tuple[str, ...]  # refs counted
    undated: tuple[str, ...]  # refs that couldn't be counted (missing dates)


def _month(point: tuple[int, int | None], start: bool) -> int:
    year, month = point
    return year * 12 + ((month or (12 if start else 1)) - 1)  # missing month: latest start / earliest end


def dated_months(records: list[RecordEvidence], as_of: date) -> tuple[int, tuple[str, ...], tuple[str, ...]]:
    """Months covered by these records' dates, overlaps counted once: (months, counted refs, uncounted refs)."""
    spans: list[tuple[int, int]] = []
    counted: list[str] = []
    undated: list[str] = []
    now = as_of.year * 12 + as_of.month - 1
    for r in records:
        p = r.period
        if p is None or p.start is None or (p.end is None and not p.current):
            undated.append(r.ref)
            continue
        start, end = _month(p.start, True), (_month(p.end, False) if p.end else now)
        if end > start:
            spans.append((start, end))
        counted.append(r.ref)
    total, reach = 0, -1
    for start, end in sorted(spans):
        if end > reach:
            total += end - max(start, reach)
            reach = end
    return total, tuple(counted), tuple(undated)


def _years(text: str) -> float | None:
    m = _YEARS.search(text)
    if m is None:
        return None
    word = m.group(1).casefold()
    return float(_NUMBERS.get(word, 0) or word)


def _span(months: int) -> str:
    years, rest = divmod(months, 12)
    parts = [f"{years} year{'s' * (years != 1)}"] if years else []
    if rest or not parts:
        parts.append(f"{rest} month{'s' * (rest != 1)}")
    return " ".join(parts)


def _duration(requirement: str, evidence: ResumeEvidence, as_of: date) -> Duration | None:
    years = _years(requirement)
    if years is None:
        return None
    role_match = _ROLE.search(requirement)
    role = role_match.group(1).strip() if role_match else None
    jobs = list(evidence.experience)
    if role:
        wanted = {stem(w) for w in _WORD.findall(role.casefold())}
        jobs = [r for r in jobs if r.title and wanted <= {stem(w) for w in _WORD.findall(r.title.casefold())}]
    months, counted, undated = dated_months(jobs, as_of)
    return Duration(years, months, "role" if role else "total", role, counted, undated)


def _related_facts(req_terms: set[str], techs: set[str], evidence: ResumeEvidence) -> list[tuple[Fact, RecordEvidence]]:
    vocab = evidence.vocabulary
    found: list[tuple[Fact, RecordEvidence]] = []
    need = 1 if len(req_terms) <= 1 else 2
    for r in (*evidence.experience, *evidence.projects):
        candidates = _candidates(evidence, r)
        for f in r.facts:
            if f.kind != "accomplishment":
                continue
            if techs & evidenced(f.text, vocab, candidates) or len(req_terms & terms(f.text)) >= need:
                found.append((f, r))
    return found


def _mentioned(req_terms: set[str], techs: set[str], evidence: ResumeEvidence) -> list[str]:
    """Requirement words found anywhere in the evidence (facts, titles, technology lists, skills, education)."""
    corpus = [f.text for f in evidence.facts.values()]
    corpus += [f"{r.name} {r.title or ''} {' '.join(r.technologies)}" for r in (*evidence.experience, *evidence.projects)]
    corpus += [s.name for s in evidence.skills]
    corpus += [f"{e.degree or ''} {e.field_of_study or ''}" for e in evidence.education]
    words: set[str] = set()
    for text in corpus:
        words |= terms(text) & req_terms
        words |= {t for t in techs if t in technologies_in(text, evidence.vocabulary)}
    return sorted(words)


def classify(requirement: str, evidence: ResumeEvidence, as_of: date) -> dict[str, Any]:
    req_terms = terms(requirement)
    techs = technologies_in(requirement, evidence.vocabulary)
    related = _related_facts(req_terms, techs, evidence)
    duration = _duration(requirement, evidence, as_of)
    out: dict[str, Any] = {"evidence": [{"id": f.id, "record": r.ref, "record_name": r.name, "text": f.text}
                                        for f, r in related[:3]], "duration": None}
    projects_only = bool(related) and all(r.ref.startswith("P") for _, r in related)

    role_words = {stem(w) for w in _WORD.findall((duration.role or "").casefold())} if duration else set()
    if duration is not None and not techs and not req_terms - role_words:
        # A duration of a role or of employment in general: the dates can say something. A technology's or a topic's
        # ("3+ years of Python", "2 years in customer support") can't: those are classified by their words below.
        out["duration"] = {"required_years": duration.required_years, "months_at_least": duration.months_at_least,
                           "scope": duration.scope, "role": duration.role, "records": list(duration.records),
                           "undated": list(duration.undated)}
        need = duration.required_years * 12
        note = " Some jobs have incomplete dates, so it may be more." if duration.undated else ""
        if not evidence.experience or all(r.period is None for r in evidence.experience):
            return out | {"status": "uncertain", "explanation": "This draft's evidence has no structured employment dates "
                          "to compare (it was captured before CareerOps recorded them)."}
        if duration.scope == "role":
            if duration.months_at_least >= need:
                return out | {"status": "supported_by_dates", "explanation":
                              f"Your dated jobs titled like \"{duration.role}\" add up to at least "
                              f"{_span(duration.months_at_least)}. CareerOps doesn't add years to your resume."}
            if duration.months_at_least:
                return out | {"status": "partially_supported", "explanation":
                              f"Your dated jobs titled like \"{duration.role}\" add up to at least "
                              f"{_span(duration.months_at_least)}.{note}"}
            total, _, _ = dated_months(list(evidence.experience), as_of)
            return out | {"status": "not_documented", "explanation":
                          f"No job in this draft's evidence is titled like \"{duration.role}\" (your dated employment adds "
                          f"up to at least {_span(total)} in total). CareerOps doesn't decide which roles count."}
        if duration.months_at_least:
            return out | {"status": "partially_supported", "explanation":
                          f"Your dated employment adds up to at least {_span(duration.months_at_least)} in total. "
                          f"CareerOps can't tell how much of it is relevant.{note}"}
        return out | {"status": "uncertain", "explanation": "No employment dates to compare."}

    if not req_terms and not techs:
        return out | {"status": "uncertain", "explanation": "CareerOps can't compare this requirement automatically."}
    years_note = " The dates can't show how long you used it." if duration is not None else ""
    if related:
        where = "only in personal projects" if projects_only else "in your evidence"
        return out | {"status": "partially_supported", "explanation":
                      f"Related accomplishments appear {where}, but they don't fully establish this requirement.{years_note}"}
    mentioned = _mentioned(req_terms, techs, evidence)
    if mentioned:
        return out | {"status": "not_documented", "explanation":
                      f"Your profile mentions {', '.join(mentioned[:4])}, but no accomplishment shows this. "
                      f"Your experience may not be written down yet.{years_note}"}
    return out | {"status": "not_demonstrated", "explanation":
                  "Nothing in this draft's evidence mentions it. That's missing evidence, not proof you lack it."}


def classify_gaps(gaps: list[Any], evidence: ResumeEvidence, as_of: date) -> list[dict[str, Any]]:
    """Each gap (requirement + the generator's note, both unchanged) with its classification, in the draft's order."""
    return [{"requirement": g.requirement, "note": g.note, **classify(g.requirement, evidence, as_of)} for g in gaps]
