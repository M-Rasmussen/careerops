"""Deterministic résumé skill categories (Stage 2D.5A foundation for the later v5 Technical Skills section).

The applicant's own skills and categories are never changed: this only computes a résumé category next to them.
Order of evidence, first that decides wins:
1. The applicant's own category, when its words point to exactly one résumé category ("Programming Languages" ->
   Languages, "Cloud & Devops" -> Cloud & DevOps). A category naming several or none ("Frameworks and Libraries",
   "Other") doesn't decide, and neither does a bare catch-all ("Tools", "Misc") when the vocabulary knows a specific
   category (REST APIs filed under "Tools" -> Backend); "Platforms & Tools" written out is an explicit choice and kept.
2. The shared technology vocabulary (app/services/technologies.py), with frameworks split into Backend and Frontend.
3. Otherwise None: uncategorized. An uncategorized skill is kept and shown as such; it is never dropped or guessed.
Duplicates (the same skill under another spelling or alias, "Postgres" / "PostgreSQL") are marked with the name they
repeat, never removed: the caller decides what to show."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.agent.resume_facts import SkillEvidence, canonical
from app.services.resume import skills as skilldb
from app.services.technologies import BY_NAME

CATEGORIES = ("Languages", "Backend", "Frontend", "Databases", "Cloud & DevOps", "Platforms & Tools", "Testing", "Data & AI")

# Words in an applicant's category name -> résumé category. Whole words only, so "Databases" never matches "data".
_KEYWORDS = {
    "Languages": ("language", "languages", "programming"),
    "Backend": ("backend", "back-end", "server", "server-side", "api", "apis"),
    "Frontend": ("frontend", "front-end", "ui"),
    "Databases": ("database", "databases", "db", "dbs", "datastores", "store", "stores", "storage"),
    "Cloud & DevOps": ("cloud", "devops", "infrastructure", "ci/cd", "deployment", "containers"),
    "Platforms & Tools": ("tools", "tooling", "platforms", "platform"),
    "Testing": ("testing", "test", "tests", "qa", "quality"),
    "Data & AI": ("data", "analytics", "ai", "ml", "machine", "llm", "llms"),
}
_VOCABULARY = {"Programming Languages": "Languages", "Databases": "Databases", "Cloud and Infrastructure": "Cloud & DevOps",
               "DevOps": "Cloud & DevOps", "Testing": "Testing", "Data and Analytics": "Data & AI",
               "Tools": "Platforms & Tools"}
_FRONTEND = {"React", "Angular", "Vue.js", "Svelte", "Next.js", "jQuery", "Redux", "Tailwind CSS", "Bootstrap", "React Native"}
_BACKEND = {".NET", "Ruby on Rails", "Node.js", "Django", "Flask", "FastAPI", "Spring Boot", "Spring", "GraphQL", "gRPC",
            "Express", "ASP.NET", "Laravel", "SQLAlchemy", "Pydantic", "Celery", "REST APIs"}
_WORD = re.compile(r"[a-z0-9/+#.-]+")


@dataclass(frozen=True)
class CategorizedSkill:
    name: str  # as the applicant wrote it
    original_category: str  # as the applicant wrote it
    category: str | None  # one of CATEGORIES, or None: uncategorized
    duplicate_of: str | None = None  # the earlier skill (by name) this one repeats


def from_original(original: str) -> str | None:
    words = set(_WORD.findall(original.casefold().replace("&", " ")))
    found = {category for category, keys in _KEYWORDS.items() if words & set(keys)}
    return found.pop() if len(found) == 1 else None


def from_vocabulary(name: str) -> str | None:
    known = skilldb.lookup(name)
    if known is None:
        return None
    if known in _FRONTEND:
        return "Frontend"
    if known in _BACKEND:
        return "Backend"
    return _VOCABULARY.get(BY_NAME[known].category)


_CATCH_ALL = {"tools", "tool", "tooling", "other", "others", "misc", "miscellaneous", "general", "technical", "and"}


def category(name: str, original: str) -> str | None:
    own, known = from_original(original), from_vocabulary(name)
    if known and set(_WORD.findall(original.casefold().replace("&", " "))) <= _CATCH_ALL:
        return known  # a catch-all bucket isn't a deliberate category
    return own or known


def categorize(skills: Iterable[SkillEvidence]) -> list[CategorizedSkill]:
    """Every skill, in the applicant's order, with its résumé category and duplicate marker."""
    first: dict[str, str] = {}
    out = []
    for s in skills:
        key = canonical(s.name)
        out.append(CategorizedSkill(s.name, s.category, category(s.name, s.category), first.get(key)))
        first.setdefault(key, s.name)
    return out
