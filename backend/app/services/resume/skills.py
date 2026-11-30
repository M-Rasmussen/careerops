"""Resume skill matching over the shared vocabulary (app/services/technologies.py).

Matching is whole-token and longest-first, so "Java" never matches inside "JavaScript" and "SQL" never inside
"PostgreSQL". AMBIGUOUS words ("Go", "R", "C", "Excel") are only recognised as an exact item in a skills list, never
in running text."""

import re

from app.services.technologies import ALIASES, AMBIGUOUS, BY_NAME


def lookup(item: str) -> str | None:
    """Canonical skill for one exact skills-list item ("python", "Node.js"), or None."""
    text = item.strip()
    name = ALIASES.get(text.lower())
    if name and len(text) <= 2 and text not in (name, *BY_NAME[name].aliases):
        return None  # "r", "c", "go": only as conventionally written
    return name


def category(name: str) -> str:
    return BY_NAME[name].category


_EDGE_BEFORE = r"(?<![A-Za-z0-9+#.])"  # longest alias first, so "React Native" wins over "React"
_EDGE_AFTER = r"(?![A-Za-z0-9+#])"
_PROSE = re.compile(
    _EDGE_BEFORE + "(" + "|".join(re.escape(a) for a in sorted(
        (alias for alias, name in ALIASES.items() if name not in AMBIGUOUS and alias not in {x.lower() for x in AMBIGUOUS}),
        key=len, reverse=True)) + ")" + _EDGE_AFTER,
    re.IGNORECASE,
)


def find_in_text(text: str) -> list[str]:
    """Unambiguous skills mentioned anywhere in running text, in order of first mention."""
    found: list[str] = []
    for m in _PROSE.finditer(text):
        name = ALIASES[m.group(1).lower()]
        if name not in found:
            found.append(name)
    return found
