"""Revising a resume draft through conversation (Stage 4). Pure functions: no database, no network.

A revision is written against the current My Profile (so experience learned since the draft was generated can be
used), while the draft it revises cites its own, older evidence. `remap` carries the current resume onto the new
evidence: facts are matched by their stable source (the My Profile statement they came from, Stage 1), else by record
and exact text; records by the facts they hold, else by name. A citation whose fact no longer exists is dropped (the
checks then flag the line); nothing is invented. `readable` is the resume as the assistant sees it in conversation."""

from typing import Any

from app.agent.resume_draft_v5 import GeneratedResumeV5
from app.agent.resume_facts import ResumeEvidence


def fact_map(old: ResumeEvidence, new: ResumeEvidence,
             successors: dict[str, str | None] | None = None) -> tuple[dict[str, str], set[str]]:
    """Each fact id of `old` -> the same fact's id in `new` (by statement source, else record + text), and the old ids
    whose statement was corrected or withdrawn since (`successors`; a withdrawn one has no target)."""
    by_source = {f.source: f.id for f in new.facts.values() if f.source}
    by_text = {(new.record(f.record).name, f.text): f.id for f in new.facts.values()}  # type: ignore[union-attr]
    facts: dict[str, str] = {}
    changed: set[str] = set()  # old fact ids whose statement was corrected or withdrawn since
    for f in old.facts.values():
        target = by_source.get(f.source) if f.source else None
        if target is None and successors and f.source in successors:
            changed.add(f.id)
            nxt = successors[f.source]
            target = by_source.get(nxt) if nxt else None
            if target is None and nxt is None:
                continue  # withdrawn: the citation goes
        facts[f.id] = target or by_text.get((old.record(f.record).name, f.text), "")  # type: ignore[union-attr]
    return {k: v for k, v in facts.items() if v}, changed


def remap(old: ResumeEvidence, new: ResumeEvidence, content: dict[str, Any],
          successors: dict[str, str | None] | None = None, authored: set[str] | frozenset[str] = frozenset(),
          mark: bool = False) -> dict[str, Any]:
    """`content` (v5-family output, as stored) with every fact id and record ref of `old` replaced by `new`'s.
    `successors` (v8): a cited statement that was corrected maps to its current statement, and a withdrawn one is
    dropped; with `mark`, such bullets carry "outdated": true and "now" (the current wording), and lines in `authored`
    carry "written_by_applicant": true, for the writer."""
    facts, changed = fact_map(old, new, successors)

    refs: dict[str, str] = {}
    for kind, olds, news in (("X", old.experience, new.experience), ("P", old.projects, new.projects)):
        for r in olds:
            held = {facts[f.id].split(".")[0] for f in r.facts if f.id in facts}
            if len(held) == 1:
                refs[r.ref] = held.pop()
                continue
            same = [n for n in news if n.name == r.name and n.title == r.title] or [n for n in news if n.name == r.name]
            if len(same) == 1:
                refs[r.ref] = same[0].ref
    for e in old.education:
        same = [n for n in new.education if (n.institution, n.degree) == (e.institution, e.degree)]
        if len(same) == 1:
            refs[e.ref] = same[0].ref

    def cited(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for i in items:
            item: dict[str, Any] = {"text": i["text"], "facts": [facts[x] for x in i["facts"] if x in facts]}
            if mark and i["text"] in authored:
                item["written_by_applicant"] = True
            if mark and changed & set(i["facts"]):
                item["outdated"] = True
                item["now"] = [new.facts[facts[x]].text for x in i["facts"] if x in changed and x in facts]
            out.append(item)
        return out

    def sections(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"ref": refs[s["ref"]], "bullets": cited(s["bullets"])} for s in items if s["ref"] in refs]

    return {
        "summary": cited(content.get("summary", [])),
        "experience": sections(content.get("experience", [])),
        "projects": sections(content.get("projects", [])),
        "skill_groups": [{"category": g["category"], "skills": list(g["skills"])} for g in content.get("skill_groups", [])],
        "education": [refs[r] for r in content.get("education", []) if r in refs],
        "omitted": [refs[r] for r in content.get("omitted", []) if r in refs],
        "gaps": [{"requirement": g["requirement"], "note": g["note"]} for g in content.get("gaps", [])],
    }


def readable(resume: GeneratedResumeV5) -> dict[str, Any]:
    """What the resume says, in order, as the applicant sees it (no fact ids): for "the second bullet at X"."""
    def section(s: Any, project: bool) -> dict[str, Any]:
        out: dict[str, Any] = {"name": s.name, "title": s.title, "dates": s.dates or None}
        if project:
            out["bullets"] = [b.text for b in s.bullets]
        else:
            out["groups"] = [{"client_or_context": g.heading, "bullets": [b.text for b in g.bullets]} for g in s.groups]
        return out

    return {
        "summary": " ".join(s.text for s in resume.summary),
        "technical_skills": {g.category: g.skills for g in resume.skill_groups},
        "experience": [section(s, False) for s in resume.experience],
        "projects": [section(s, True) for s in resume.projects],
        "education": [", ".join(filter(None, [e.institution, e.degree, e.field_of_study, e.dates])) for e in resume.education],
        "not_on_the_resume": resume.omitted,
    }
