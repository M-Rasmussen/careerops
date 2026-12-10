"""Did the résumé writer do what the applicant asked? Deterministic checks of a revision's requested changes (v8).
Pure functions: no database, no network.

A checklist item (written by the career assistant from the applicant's words) is {action, where, old, new}:
- remove: `old` no longer appears in `where` (a job, client, project, "summary" or "skills"; the whole résumé when it
  names nothing that exists);
- add: most of `new`'s distinctive words (and every technology it names) appear in `where`;
- replace: both;
- edit (rewording, tone, polish): can't be checked mechanically: "unverified".
Each item gets status applied / not_applied / unverified. `kept` measures how much unrelated content survived: the
bullets of sections no request targets that are unchanged."""

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.agent import resume_draft as v4
from app.agent.resume_draft_v5 import GeneratedResumeV5
from app.agent.resume_facts import technologies_in

Action = Literal["add", "remove", "replace", "edit"]
GENERIC = {"experience", "project", "projects", "section", "bullet", "bullets", "client", "job", "role", "work", "resume",
           "the", "work", "framework", "part", "line", "entry", "position", "company"}


class ChecklistItem(BaseModel):
    """One concrete change the applicant asked for (strict structured output: every field required)."""

    model_config = ConfigDict(extra="forbid")

    action: Action
    where: Annotated[str, StringConstraints(max_length=200)]  # the job, client, project, "summary", "skills" or ""
    old: Annotated[str, StringConstraints(max_length=500)]  # what to remove/replace ("" for add/edit)
    new: Annotated[str, StringConstraints(max_length=1_000)]  # what to add / the replacement ("" for remove)


class Scope(BaseModel):
    name: str
    text: str
    bullets: list[str] = Field(default_factory=list)


def _words(text: str) -> set[str]:
    return {w for w in v4.WORD.findall(text.lower()) if w not in v4.STOPWORDS and len(w) > 2}


def scopes(resume: GeneratedResumeV5) -> list[Scope]:
    """Named parts of a résumé, most specific first: client groups, jobs, projects, then the summary and skills."""
    out: list[Scope] = []
    for s in resume.experience:
        for g in s.groups:
            if g.heading:
                out.append(Scope(name=g.heading, text="\n".join(b.text for b in g.bullets), bullets=[b.text for b in g.bullets]))
    for s in resume.experience:
        out.append(Scope(name=f"{s.name} {s.title or ''}", text="\n".join(b.text for b in s.bullets),
                         bullets=[b.text for b in s.bullets]))
    for s in resume.projects:
        out.append(Scope(name=s.name, text="\n".join(b.text for b in s.bullets), bullets=[b.text for b in s.bullets]))
    out.append(Scope(name="summary", text=" ".join(x.text for x in resume.summary)))
    out.append(Scope(name="skills technical skills", text=", ".join(resume.skills)))
    return out


def everything(resume: GeneratedResumeV5) -> str:
    return "\n".join(s.text for s in scopes(resume))


def find_scope(resume: GeneratedResumeV5, where: str) -> Scope | None:
    """The part whose name shares the most distinctive words with `where` (the most specific on a tie; None: the whole
    résumé). "Example Telecom" is the Telecom client, not another client that is also an "Example"."""
    wanted = _words(where) - GENERIC
    best, score = None, 0
    for scope in scopes(resume):
        shared = len(wanted & (_words(scope.name) - GENERIC))
        if shared > score:
            best, score = scope, shared
    return best


def _present(term: str, text: str) -> bool:
    term = " ".join(term.split())
    return bool(term) and re.search(rf"(?<![\w+#]){re.escape(term)}(?![\w+#])", text, re.IGNORECASE) is not None


def _added(new: str, text: str) -> bool:
    techs = technologies_in(new)
    if techs and not techs <= technologies_in(text):
        return False
    words = _words(new)
    return not words or len(words & _words(text)) / len(words) >= 0.6


def verify(resume: GeneratedResumeV5, items: list[ChecklistItem]) -> list[dict[str, Any]]:
    out = []
    for item in items:
        scope = find_scope(resume, item.where)
        text = scope.text if scope else everything(resume)
        status: str
        if item.action == "edit" or (item.action == "remove" and not item.old.strip()) or \
                (item.action == "add" and not item.new.strip()):
            status = "unverified"
        elif item.action == "remove":
            status = "not_applied" if _present(item.old, text) else "applied"
        elif item.action == "add":
            status = "applied" if _added(item.new, text) else "not_applied"
        else:  # replace
            gone = not item.old.strip() or not _present(item.old, text)
            status = "applied" if gone and (not item.new.strip() or _added(item.new, text)) else "not_applied"
        out.append({**item.model_dump(), "status": status, "scope": scope.name if scope else None})
    return out


def kept(before: GeneratedResumeV5, after: GeneratedResumeV5, items: list[ChecklistItem]) -> dict[str, int] | None:
    """Bullets outside every part a request names that the revision left word for word. None when a request covers
    the whole résumé (it names no part that exists), so nothing is "unrelated"."""
    targets = [find_scope(before, i.where) for i in items]
    if any(t is None for t in targets):
        return None
    targeted = {b for t in targets for b in t.bullets}  # type: ignore[union-attr]
    every = list(dict.fromkeys(b for s in scopes(before) for b in s.bullets))
    untouched = [b for b in every if b not in targeted]
    remaining = {b for s in scopes(after) for b in s.bullets}
    return {"unchanged": sum(b in remaining for b in untouched), "of": len(untouched)}
