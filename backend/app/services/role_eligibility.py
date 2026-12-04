"""Career-role eligibility of a discovered posting (Stage 1 of relevance screening). Deterministic, explainable, no AI.

Answers one question: is this posting an occupation the user is pursuing? It is separate from preference fit
(`discovery_filters.evaluate`): location, workplace, seniority and salary never affect it. The user's target
occupations are the existing role-family preferences (`DiscoveryFilters.role_families`, plus `title_keywords` /
`excluded_keywords`); there is no second preference list.

How a title is read (never by bare substring):
1. The role segment is the title before its first qualifier (", ", " - ", " | ", parentheses): "Manager, Software
   Engineering" is a manager; "Software Engineer, Sales Platform" is a software engineer.
2. Its head noun (the last word, ignoring levels such as "II" or "Intern") says what kind of job it is: an engineering
   head (engineer, developer, architect...), a management head (manager, director, head of...), a non-technical
   occupation (recruiter, account executive...), or another title word (specialist, analyst...).
3. Role-family phrases (word-bounded) say which engineering family it is. Hands-on software specialties without a family
   of their own (frontend, mobile, data, ML, security...) count under "Software engineering".
4. Titles that don't settle it use the posting's department (from the provider) and its description (technologies and
   software wording): an Engineering department or a software description makes a generic "Engineer" eligible, a Sales
   or other go-to-market department excludes a generic customer-facing engineering title, and otherwise it's unclear.

Outcomes: eligible (with its role family), excluded (with the category), unclear (evidence insufficient). The first
reason is the decision; later ones are supporting evidence. Version-stamped (CLASSIFIER_VERSION)."""

import re
from dataclasses import dataclass, field
from typing import Any

from app.services.discovery_filters import ROLE_FAMILIES, ROLE_FAMILY_KEYS, _has_word
from app.services.job_insights import technologies

CLASSIFIER_VERSION = "roles-v1"
SOFTWARE = "software"  # the family hands-on software specialties count under

ENGINEERING_HEADS = ("engineer", "engineering", "developer", "programmer", "architect", "sdet", "swe", "sre", "technologist")
MANAGEMENT_HEADS = ("manager", "director", "vp", "president", "officer", "chief", "head")
# Management wherever it appears in the role segment ("Senior Director Digital Native"); "Manager" only as the head
# noun or the first word ("Manager, Software Engineering"; a "Package Manager Engineer" is an engineer).
MANAGEMENT_ANYWHERE = re.compile(r"\b(?:head of|director|vice president|vp|chief)\b|^manager\b", re.IGNORECASE)
# Occupations that are not hands-on technical work, whatever words precede them.
NON_TECHNICAL_HEADS = {
    "recruiter": "Recruiting", "sourcer": "Recruiting", "recruiting": "Recruiting", "accountant": "Finance and accounting",
    "controller": "Finance and accounting", "bookkeeper": "Finance and accounting", "counsel": "Legal",
    "attorney": "Legal", "paralegal": "Legal", "lawyer": "Legal", "writer": "Writing and content", "editor": "Writing and content",
    "designer": "Design", "marketer": "Marketing", "representative": "Sales", "rep": "Sales", "executive": "Sales",
    "assistant": "Administration", "receptionist": "Administration", "coordinator": "Administration",
}
# Words in the role segment that name a non-technical occupation (checked only when no engineering family applies).
NON_TECHNICAL_WORDS = {
    "Sales": ("sales", "account executive", "business development", "account manager", "deal desk", "revenue", "partnerships"),
    "Marketing": ("marketing", "brand", "communications", "public relations", "growth marketing", "demand generation"),
    "Recruiting and HR": ("recruiting", "talent acquisition", "human resources", "hr", "people operations", "people partner",
                          "people business partner", "compensation", "benefits"),
    "Finance and accounting": ("finance", "financial", "accounting", "payroll", "tax", "treasury", "procurement"),
    "Legal and compliance": ("legal", "counsel", "compliance", "privacy counsel"),
    "Administration": ("administrative", "office manager", "executive assistant", "facilities", "workplace"),
    "Customer success": ("customer success", "customer experience", "account management"),
}
PRESALES = ("sales engineer", "sales engineering", "pre-sales", "presales", "pre sales")
# Engineering that isn't software (only when no software family phrase is present).
OTHER_ENGINEERING = ("mechanical", "electrical", "civil", "hardware", "manufacturing", "process", "chemical", "structural",
                     "mechatronics", "rf", "optical", "industrial", "facilities", "construction", "environmental", "field",
                     "materials", "aerospace", "biomedical", "data center", "thermal")
# Hands-on software specialties without their own role family: they count under Software engineering.
SOFTWARE_SPECIALTIES = ("frontend", "front-end", "front end", "mobile", "ios", "android", "data engineer", "analytics engineer",
                        "machine learning", "ml", "ai", "security", "research engineer", "forward deployed", "firmware",
                        "embedded", "web", "game", "graphics", "compiler", "distributed systems", "member of technical staff",
                        "software architect", "tech lead", "technical lead", "integration engineer", "integrations engineer")
# Engineering titles whose work is often customer-facing or pre-sales: decided by department or left unclear.
CUSTOMER_FACING = ("customer", "solutions", "solution", "partner", "professional services", "implementation", "onboarding",
                   "account", "success", "deployment")
# Head words that name no occupation by themselves: their qualifier says what the job is ("Lead, Public Relations").
GENERIC_HEADS = ("lead", "associate", "intern", "partner", "specialist", "generalist", "team", "program", "rotational")
OTHER_HEADS = ("analyst", "consultant", "scientist", "technician", "administrator", "advocate", "strategist", "auditor",
               "operator", "agent", "researcher", "tester", "staff", "owner", "investigator", "officer")
LEVEL_WORDS = {"i", "ii", "iii", "iv", "v", "1", "2", "3", "4", "5", "intern", "internship", "co-op", "coop", "trainee",
               "apprentice", "grad", "graduate", "contract", "contractor", "temporary", "remote"}
TECH_DEPARTMENTS = ("engineering", "technology", "r&d", "research and development", "research & development", "software",
                    "product development", "infrastructure", "platform", "devops", "it", "information technology",
                    "data", "security", "reliability", "sre", "qa", "quality", "development")
NON_TECH_DEPARTMENTS = ("sales", "marketing", "recruiting", "talent", "people", "human resources", "hr", "finance",
                        "accounting", "legal", "g&a", "general and administrative", "business development",
                        "partnerships", "customer success", "revenue", "go-to-market", "gtm", "field operations")
SOFTWARE_WORDS = ("software", "code", "codebase", "programming", "apis", "api", "microservices", "services", "deploy",
                  "pull requests", "unit tests", "backend", "frontend")
MIN_DESCRIPTION_TECHNOLOGIES = 3


KNOWN_HEADS = {*ENGINEERING_HEADS, *MANAGEMENT_HEADS, *NON_TECHNICAL_HEADS, *GENERIC_HEADS, *OTHER_HEADS}


@dataclass(frozen=True)
class RoleResult:
    eligibility: str  # eligible | excluded | unclear
    family: str | None  # a ROLE_FAMILIES key, "keyword" (the user's title keyword), or None
    reasons: list[str] = field(default_factory=list)


def _norm(text: str | None) -> str:
    return " ".join((text or "").replace("&", " & ").split())


def _head(segment: str) -> str:
    if re.search(r"\b(?:engineer|developer) in test\b|\bmember of (?:the )?technical staff\b", segment, re.IGNORECASE):
        return "engineer"
    words = [w.strip(".-'").lower() for w in re.findall(r"[A-Za-z0-9.&+#'-]+", segment)]
    words = [w for w in words if w and not re.fullmatch(r"(19|20)\d\d", w)]
    while len(words) > 1 and words[-1] in LEVEL_WORDS:
        words.pop()
    return words[-1] if words else ""


def _segment(title: str) -> str:
    """The role part of a title: its first part (before a qualifier) whose head word is an occupation, so "Manager,
    Software Engineering" is a manager and "Senior, Backend Engineer" or "Large Enterprise, Account Executive" read
    past the leading label. Without any, the first part."""
    t = re.sub(r"[\(\[].*?[\)\]]", " ", title)
    parts = [" ".join(p.split()) for p in re.split(r",|\s[-–—|:]\s|\s/\s", t)]
    parts = [p for p in parts if p]
    def specific_role(p: str) -> bool:
        h = _head(p)
        if h not in KNOWN_HEADS or h in GENERIC_HEADS:
            return False
        if h == "engineering":  # "Software Engineering" is a role; ", Engineering" / "Product & Engineering" is a department
            return bool(_families(p, True) or _any(p, SOFTWARE_SPECIALTIES))
        if len(p.split()) == 1:  # "Manager" / "Engineer" are roles; a lone "Executive" is an audience label
            return h in ENGINEERING_HEADS or h in MANAGEMENT_HEADS
        return True
    specific = (p for p in parts if specific_role(p))
    generic = (p for p in parts if _head(p) in GENERIC_HEADS)  # "Intern, Software Engineering" is an engineering role
    return next(specific, None) or next(generic, None) or (parts[0] if parts else "")


def _any(text: str, phrases: tuple[str, ...]) -> str | None:
    return next((p for p in phrases if _has_word(text, p)), None)


def _families(text: str, engineering: bool) -> list[str]:
    """Every role family whose phrase appears (word-bounded), most specific first. "Engineering" reads as "engineer"
    ("Software Engineering Intern"). Under a non-engineering head only descriptive phrases count ("Production Support
    Specialist"), never ones that are themselves an occupation ("developer" in "Developer Advocate")."""
    text = re.sub(r"\bengineering\b", "engineer", text, flags=re.IGNORECASE)
    def usable(phrase: str) -> bool:
        return engineering or phrase.split()[-1] not in ENGINEERING_HEADS
    found = {k: max((len(p) for p in phrases if usable(p) and _has_word(text, p)), default=0) for k, (_, _, phrases) in ROLE_FAMILIES.items()}
    # Most specific (longest) phrase first: "Software Development Engineer in Test" is SDET, not generic software.
    return sorted((k for k, n in found.items() if n), key=lambda k: -found[k])


def _department(department: str | None) -> str | None:
    """technical | non_technical | None (unknown or both)."""
    if not department:
        return None
    tech, non = _any(department, TECH_DEPARTMENTS), _any(department, NON_TECH_DEPARTMENTS)
    return "technical" if tech and not non else "non_technical" if non and not tech else None


def _software_description(description: str | None) -> bool:
    text = description or ""
    return len(technologies(text)) >= MIN_DESCRIPTION_TECHNOLOGIES and _any(text, SOFTWARE_WORDS) is not None


def classify(title: str | None, department: str | None, description: str | None, criteria: dict[str, Any]) -> RoleResult:
    """`criteria` is a DiscoveryFilters dump; only its role preferences are read."""
    title = _norm(title)
    segment, dept = _segment(title), _department(department)
    head = _head(segment)
    wanted = criteria.get("role_families") or list(ROLE_FAMILY_KEYS)  # none chosen = every family
    label = lambda f: ROLE_FAMILIES[f][0]  # noqa: E731
    dept_note = [f"Department: {department}"] if department else []

    def family_result(families: list[str], why: str) -> RoleResult:
        chosen = [f for f in families if f in wanted]
        if chosen:
            return RoleResult("eligible", chosen[0], [f"{label(chosen[0])}: {why}", *dept_note])
        return RoleResult("excluded", families[0], [f"{label(families[0])} isn't one of your role families ({why})"])

    # 1. The user's own title words decide first.
    if hit := _any(title, tuple(criteria.get("excluded_keywords") or ())):
        return RoleResult("excluded", None, [f'Title contains your excluded keyword "{hit}"'])
    if hit := _any(title, tuple(criteria.get("title_keywords") or ())):
        return RoleResult("eligible", "keyword", [f'Title matches your keyword "{hit}"', *dept_note])

    # 2. People and program management (the head of the role, not a word anywhere in it).
    if head in MANAGEMENT_HEADS or MANAGEMENT_ANYWHERE.search(segment):
        return RoleResult("excluded", None, [f'Management role ("{segment}")'])

    engineering = head in ENGINEERING_HEADS
    families = _families(title if engineering else segment, engineering)
    presales = _any(title, PRESALES)

    # 3. Pre-sales engineering, and engineering that isn't software.
    if engineering and presales and not any(f != "support" for f in families):
        return RoleResult("excluded", None, [f'Pre-sales engineering ("{presales}")'])
    # The role segment decides: "Hardware Engineer, Server Infrastructure" is hardware, whatever its qualifier says.
    if engineering and not _families(segment, True) and (other := _any(segment, OTHER_ENGINEERING)) \
            and not _any(segment, SOFTWARE_SPECIALTIES):
        return RoleResult("excluded", None, [f'Engineering outside software ("{other}")'])

    # 4. A role family named in the title.
    if families:
        return family_result(families, f'title "{title}"')

    # 5. Non-technical occupations (head noun, or occupation words in the role segment).
    if head in NON_TECHNICAL_HEADS:
        return RoleResult("excluded", None, [f'{NON_TECHNICAL_HEADS[head]} role ("{segment}")'])
    if not engineering:
        # The role segment; the qualifier too only after a head word that names no occupation ("Senior Lead, Public
        # Relations"), never after an occupation ("Member of Technical Staff, Financial Data" stays technical).
        scope = title if head in GENERIC_HEADS and not _any(segment, SOFTWARE_SPECIALTIES) else segment
        for category, words in NON_TECHNICAL_WORDS.items():
            if hit := _any(scope, words):
                return RoleResult("excluded", None, [f'{category} role ("{hit}")'])

    # 6. Hands-on software specialties count under Software engineering.
    if engineering or head == "lead":
        # A specialty in the qualifier counts only for a role that isn't customer-facing ("Lead Engineer, Applied AI",
        # not "Customer Engineer, Enterprise AI").
        in_qualifier = engineering and not _any(segment, CUSTOMER_FACING)
        if spec := _any(segment, SOFTWARE_SPECIALTIES) or (_any(title, SOFTWARE_SPECIALTIES) if in_qualifier else None):
            return family_result([SOFTWARE], f'software specialty "{spec}"')

    # 7. Titles that don't settle it: department, then the description.
    software_text = _software_description(description)
    evidence = (["Description describes software work"] if software_text else []) + dept_note
    if engineering:
        facing = _any(segment, CUSTOMER_FACING)
        if dept == "non_technical":
            return RoleResult("excluded", None, [f'Engineering title in a non-technical department ("{department}")'])
        if dept == "technical" and (not facing or software_text):
            return family_result([SOFTWARE], f'engineering title in a technical department ("{department}")')
        if not facing and software_text:
            return family_result([SOFTWARE], "generic engineering title; the description describes software work")
        why = f'Customer-facing engineering title ("{facing}"); department and description don\'t settle it' if facing \
            else "Generic engineering title; department and description don't settle it"
        return RoleResult("unclear", None, [why, *evidence])
    if dept == "non_technical":
        return RoleResult("excluded", None, [f'Not a technical title, in a non-technical department ("{department}")'])
    if dept == "technical" or software_text or head == "lead":
        return RoleResult("unclear", None, [f'Title "{segment}" doesn\'t name an engineering role', *evidence])
    return RoleResult("excluded", None, [f'Not a hands-on technical role ("{segment}")'])
