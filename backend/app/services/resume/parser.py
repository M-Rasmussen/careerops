"""Deterministic, rule-based resume parser (no AI, no network). Produces suggestions only; nothing here touches the
database. Every suggestion carries the text it came from, and anything the rules can't settle is marked
"needs_review" (or left in `unrecognized`) instead of being guessed.

`ResumeParser` is the seam for a future AI-assisted parser: it must return the same `ParsedResume`, so the review
and import workflow stays unchanged."""

import re
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit, urlunsplit

from app.schemas import _phone
from app.services import technologies as vocab
from app.services.resume import skills as skilldb
from app.services.resume.files import ExtractedText, Line

Status = Literal["found", "needs_review"]
EVIDENCE_MAX = 400


@dataclass
class Suggestion:
    value: Any  # str for contact fields; a dict of Create-model fields for records
    evidence: str
    section: str | None
    status: Status = "found"
    notes: list[str] = field(default_factory=list)
    field: str | None = None  # contact field name


@dataclass
class ParsedResume:
    contact: list[Suggestion] = field(default_factory=list)
    links: list[Suggestion] = field(default_factory=list)
    education: list[Suggestion] = field(default_factory=list)
    experience: list[Suggestion] = field(default_factory=list)
    skills: list[Suggestion] = field(default_factory=list)
    unrecognized: list[tuple[str, str]] = field(default_factory=list)  # (section label, text)
    warnings: list[str] = field(default_factory=list)


class ResumeParser(Protocol):
    name: str

    def parse(self, doc: ExtractedText) -> ParsedResume: ...


# --- Sections ---

SECTION_NAMES: dict[str, tuple[str, ...]] = {
    "summary": ("summary", "professional summary", "profile", "professional profile", "objective", "career objective",
                "about", "about me", "career summary", "overview", "summary of qualifications", "qualifications"),
    "experience": ("experience", "work experience", "professional experience", "employment", "employment history",
                   "work history", "career history", "relevant experience", "professional background",
                   "experience and employment", "industry experience"),
    "education": ("education", "education and training", "academic background", "academic history",
                  "education and certifications", "academics"),
    "skills": ("skills", "technical skills", "core competencies", "competencies", "technologies",
               "skills and technologies", "tools and technologies", "technical proficiencies", "key skills",
               "skills and tools", "areas of expertise", "expertise", "tech stack", "core skills", "skills summary",
               "technical expertise", "skills and abilities"),
    "contact": ("contact", "contact information", "contact details", "contact info", "personal information",
                "personal details"),
    "other": ("projects", "personal projects", "selected projects", "key projects", "academic projects",
              "certifications", "certificates", "licenses and certifications", "certifications and licenses",
              "awards", "honors", "honors and awards", "awards and honors", "publications", "volunteer",
              "volunteering", "volunteer experience", "community involvement", "interests", "hobbies", "languages",
              "references", "activities", "leadership", "leadership experience", "affiliations", "memberships",
              "training", "courses", "coursework", "relevant coursework", "additional information", "achievements"),
}
_HEADINGS = {name: key for key, names in SECTION_NAMES.items() for name in names}
LABELS = {"header": "Top of resume", "summary": "Summary", "experience": "Experience", "education": "Education",
          "skills": "Skills", "contact": "Contact"}


def _heading_key(text: str) -> str:
    t = text.lower().replace("&", " and ").strip().rstrip(":")
    t = re.sub(r"[^a-z ]+", " ", t)
    tokens = t.split()
    if len(tokens) > 3 and all(len(x) == 1 for x in tokens):  # "E X P E R I E N C E"
        tokens = ["".join(tokens)]
    return " ".join(tokens)


def _section_of(line: Line) -> str | None:
    if len(line.text) > 50 or line.bullet:
        return None
    key = _heading_key(line.text)
    if key in _HEADINGS:
        return _HEADINGS[key]
    if line.heading:  # styled heading with an unusual name ("Professional Experience & Leadership")
        for main in ("experience", "education", "skills"):
            if main in key.split() and "volunteer" not in key:
                return main
    return None


@dataclass
class Section:
    key: str
    label: str
    lines: list[Line]


def split_sections(lines: list[Line]) -> list[Section]:
    sections = [Section("header", LABELS["header"], [])]
    for line in lines:
        key = _section_of(line)
        if key:
            label = LABELS.get(key) or line.text.strip().rstrip(":").title()
            sections.append(Section(key, label, []))
        else:
            sections[-1].lines.append(line)
    return sections


# --- Shared patterns ---

BULLET = re.compile(r"^\s*(?:[•●▪■◦‣∙·○►▸➢➤✓✔※*]|[-–—](?=\s))\s*")
SEPARATORS = re.compile(r"\s*[|•·◦▪●]\s*|\s{3,}|\s+[–—-]\s+")
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_YEAR = r"((?:19|20)\d\d)"
POINT = re.compile(
    rf"(?<![\w$£€.,/])(?:{_MONTH}\.?,?\s*{_YEAR}|(0?[1-9]|1[0-2])\s*/\s*{_YEAR}|{_YEAR}\s*[-/.]\s*(0[1-9]|1[0-2])(?!\d)|"
    rf"(?:(?:spring|summer|fall|autumn|winter)\s+)?{_YEAR})(?![\w%+]|[.,]\d)",
    re.IGNORECASE,
)
PRESENT = re.compile(r"(?:present|current(?:ly)?|now|today|to date|ongoing)\b", re.IGNORECASE)
RANGE_SEP = re.compile(r"\s*(?:-|–|—|to|through|thru|until|~)\s*", re.IGNORECASE)

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine",
    "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
    "ON": "Ontario", "BC": "British Columbia", "QC": "Quebec", "AB": "Alberta", "MB": "Manitoba", "SK": "Saskatchewan",
    "NS": "Nova Scotia", "NB": "New Brunswick", "NL": "Newfoundland and Labrador", "PE": "Prince Edward Island",
}
COUNTRIES = ("United States", "United States of America", "USA", "U.S.A.", "US", "U.S.", "Canada", "United Kingdom",
             "UK", "Ireland", "Germany", "France", "Spain", "Portugal", "Italy", "Netherlands", "Belgium", "Sweden",
             "Norway", "Denmark", "Finland", "Poland", "Switzerland", "Austria", "India", "Australia", "New Zealand",
             "Mexico", "Brazil", "Argentina", "Japan", "Singapore", "Philippines", "Israel", "South Africa")
_REGION_ALT = "|".join(sorted((re.escape(x) for x in (*US_STATES, *US_STATES.values())), key=len, reverse=True))
_COUNTRY_ALT = "|".join(sorted((re.escape(x) for x in COUNTRIES), key=len, reverse=True))
_CITY = r"[A-Z][A-Za-z.'’-]*(?:\s+(?:[A-Z][A-Za-z.'’-]*|de|del|la|upon|on))*?"
LOCATION = re.compile(
    rf"(?P<city>{_CITY}),\s*(?:(?P<region>{_REGION_ALT})(?:\s+(?P<postal>\d{{5}}(?:-\d{{4}})?))?(?:,\s*(?P<country>{_COUNTRY_ALT}))?"
    rf"|(?P<country2>{_COUNTRY_ALT}))(?![\w])"
)
WORKPLACE = re.compile(r"\(?\b(remote|hybrid|on-?site|in-office)\b\)?", re.IGNORECASE)
EMPLOYMENT_TYPE = re.compile(r"\(?\b(full[- ]time|part[- ]time|contract(?:or)?|freelance|temporary|internship)\b\)?", re.I)
EMPLOYMENT_LABELS = {"full": "Full-time", "part": "Part-time", "contract": "Contract", "contractor": "Contract",
                     "freelance": "Freelance", "temporary": "Temporary", "internship": "Internship"}

TITLE_WORDS = re.compile(
    r"\b(engineer(?:ing)?|developer|programmer|analyst|manager|intern|scientist|designer|consultant|specialist|lead|"
    r"director|architect|administrator|coordinator|assistant|associate|technician|officer|representative|supervisor|"
    r"tester|head|vp|vice president|president|founder|co-founder|owner|teacher|instructor|tutor|researcher|fellow|"
    r"contractor|freelancer|sre|qa|clerk|accountant|nurse|writer|editor|operator|principal|senior|junior|sr|jr|chief|"
    r"cto|ceo|cfo|cio|coo|advisor|strategist|planner|recruiter|attorney|paralegal|cashier|barista|technologist|"
    r"evangelist|advocate|member of technical staff)\b", re.IGNORECASE)
ORG_WORDS = re.compile(
    r"\b(inc|llc|ltd|limited|corp|corporation|co|company|group|gmbh|plc|llp|labs?|technologies|solutions|systems|"
    r"studios?|agency|partners|university|college|institute|bank|hospital|foundation|consulting|software|games|"
    r"services|industries|enterprises|holdings|ventures|media|networks|bureau|department|academy|clinic|council|"
    r"ministry|county|city of|state of)\b\.?", re.IGNORECASE)
INSTITUTION = re.compile(r"\b(university|college|institute|school|academy|polytechnic|conservatory|univ\.)"
                         r"|\b(?:[A-Z]{2,}U|MIT|UCLA|NYU|CUNY|SUNY)\b", re.IGNORECASE)
DEGREE = re.compile(
    # Degree words in any case; the "of Science" part must be capitalised so "in Computer Science" stays the field.
    r"(?P<long>(?i:bachelor|master|associate|doctor)(?:['’]?s)?(?:\s+(?i:degree))?(?:\s+of\s+(?:[A-Z][a-z]+)"
    r"(?:\s+(?:and\s+)?[A-Z][a-z]+)?)?|(?i:doctorate|high school diploma|diploma|certificate|ged)\b)"
    r"|(?P<short>\b(?:B\.?S\.?c?|B\.?A\.?|B\.?Eng\.?|BBA|BFA|B\.?Tech|M\.?S\.?c?|M\.?A\.?|M\.?Eng\.?|MBA|MFA|M\.?Tech|"
    r"Ph\.?\s?D\.?|J\.?D\.?|M\.?D\.?|A\.?A\.?S?\.?|A\.?S\.?|Ed\.?D\.?)(?=[\s,;:(]|$))",
)
TECH_LABEL = re.compile(r"^(?:technologies(?: used)?|tech(?:nical)? stack|stack|tools(?: used)?|environment|"
                        r"tools (?:and|&) technologies)\s*:\s*(.+)$", re.IGNORECASE)
EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
PHONE = re.compile(r"(?<![\w+])\+?\(?\d[\d\s().\-/]{5,}\d(?:\s*(?:x|ext\.?)\s*\d{1,6})?(?!\w)", re.IGNORECASE)
URL = re.compile(r"(?<![@\w.])((?:https?://|www\.)[^\s<>\"'|,]+|(?:[a-z0-9-]+\.)*(?:linkedin\.com|github\.com|gitlab\.com|"
                 r"behance\.net|dribbble\.com)/[^\s<>\"'|,]+)", re.IGNORECASE)
BARE_DOMAIN = re.compile(r"(?<![@\w.])((?:[a-z0-9-]+\.)+(?:com|dev|io|me|net|org|app|co|tech|site|page|xyz|ai|design|codes)"
                         r"(?:/[^\s<>\"'|,]*)?)(?![\w@])")


def _excerpt(*texts: str) -> str:
    text = "\n".join(t for t in texts if t)
    return text if len(text) <= EVIDENCE_MAX else text[: EVIDENCE_MAX - 1] + "…"


def _strip_bullet(text: str) -> tuple[str, bool]:
    m = BULLET.match(text)
    return (text[m.end():].strip(), True) if m and text[m.end():].strip() else (text.strip(), False)


def _tidy(text: str) -> str:
    return re.sub(r"\s{2,}", " ", text).strip(" ,;:|-–—()•·\t")


# --- Dates ---

@dataclass
class Dates:
    start: tuple[int, int | None] | None
    end: tuple[int, int | None] | None
    current: bool
    span: tuple[int, int]  # where the dates are in the text
    single: bool = False


def _point(m: re.Match[str]) -> tuple[int, int | None]:
    mon, y1, mm, y2, y3, mm3, y4 = m.groups()
    if mon:
        return int(y1), MONTHS[mon[:3].lower()]
    if mm:
        return int(y2), int(mm)
    if y3:
        return int(y3), int(mm3)
    return int(y4), None


def find_dates(text: str) -> Dates | None:
    points = list(POINT.finditer(text))
    for i, a in enumerate(points):
        rest = text[a.end():]
        sep = RANGE_SEP.match(rest)
        if not sep:
            continue
        after = rest[sep.end():]
        present = PRESENT.match(after)
        if present:
            return Dates(_point(a), None, True, (a.start(), a.end() + sep.end() + present.end()))
        if i + 1 < len(points) and points[i + 1].start() == a.end() + sep.end():
            b = points[i + 1]
            return Dates(_point(a), _point(b), False, (a.start(), b.end()))
    if points:  # a single date (e.g. a graduation date)
        a = points[-1]
        return Dates(None, _point(a), False, (a.start(), a.end()), single=True)
    return None


def _date_fields(d: Dates | None) -> dict[str, Any]:
    out: dict[str, Any] = {"start_year": None, "start_month": None, "end_year": None, "end_month": None}
    if d and d.start:
        out["start_year"], out["start_month"] = d.start
    if d and d.end:
        out["end_year"], out["end_month"] = d.end
    return out


def _cut(text: str, span: tuple[int, int]) -> str:
    return text[: span[0]] + "  |  " + text[span[1]:]


# --- Contact ---

NAME_TOKEN = re.compile(r"^(?:[A-Z][a-zA-Z'’-]*\.?|[A-Z]\.)$")
PARTICLES = {"de", "da", "del", "della", "di", "du", "la", "le", "van", "von", "der", "den", "bin", "al", "dos", "st."}
SUFFIX = re.compile(r",?\s+(?:Jr\.?|Sr\.?|II|III|IV|Ph\.?D\.?|MBA|CPA|PMP|P\.?E\.?|M\.?D\.?)$")


def _title_case(word: str) -> str:
    return "-".join(p[:1].upper() + p[1:].lower() for p in word.split("-"))


def parse_name(segment: str) -> tuple[dict[str, str], Status, list[str]] | None:
    notes: list[str] = []
    text = segment.strip()
    if SUFFIX.search(text):
        text = SUFFIX.sub("", text)
        notes.append("A suffix or credential after the name was left out.")
    tokens = text.split()
    if not 2 <= len(tokens) <= 4 or TITLE_WORDS.search(text) or ORG_WORDS.search(text) or _section_of(Line(text)) \
            or re.search(r"(?i)\b(resume|résumé|curriculum|vitae|cv|portfolio|contact|page)\b", text):
        return None
    if not all(NAME_TOKEN.match(t) or t.lower() in PARTICLES for t in tokens) or tokens[0].lower() in PARTICLES:
        return None
    status: Status = "found"
    if text == text.upper() and any(len(t) > 2 for t in tokens):
        tokens = [_title_case(t) for t in tokens]
        notes.append("Your name is in capitals on the resume; check the capitalization.")
        status = "needs_review"
    particle = next((i for i, t in enumerate(tokens) if i > 0 and t.lower() in PARTICLES), None)
    if particle is not None:
        first, middle, last = tokens[0], tokens[1:particle], tokens[particle:]
    else:
        first, middle, last = tokens[0], tokens[1:-1], tokens[-1:]
    if middle and not all(re.fullmatch(r"[A-Z]\.?", t) for t in middle):
        status = "needs_review"
        notes.append("Check how your name is split into first, middle and last name.")
    parts = {"first_name": first, "last_name": " ".join(last)}
    if middle:
        parts["middle_name"] = " ".join(middle)
    return parts, status, notes


def _segments(text: str) -> list[str]:
    return [s.strip() for s in SEPARATORS.split(text) if s and s.strip()]


def parse_contact(lines: list[Line], all_lines: list[Line], section: str) -> list[Suggestion]:
    found: dict[str, Suggestion] = {}

    def add(name: str, value: str, evidence: str, status: Status = "found", notes: list[str] | None = None) -> None:
        if name not in found and value:
            found[name] = Suggestion(value, _excerpt(evidence), section, status, notes or [], field=name)

    for line in lines[:4]:
        first = _segments(line.text)[:1]
        name = parse_name(first[0]) if first else None
        if name:
            parts, status, notes = name
            for key, value in parts.items():
                add(key, value, line.text, status, notes)
            break

    for line in lines:
        for m in EMAIL.finditer(line.text):
            add("email", m.group(0), line.text)
        for m in PHONE.finditer(line.text):
            candidate = m.group(0).strip()
            if re.fullmatch(r"(?:19|20)\d\d\s*[-–/]\s*(?:19|20)\d\d", candidate) or candidate.count("/") > 1:
                continue
            try:
                _phone(candidate)  # same rule as the profile form
            except ValueError:
                continue
            add("phone", candidate, line.text)
        for seg in _segments(line.text):
            seg = re.sub(r"^(?:location|address|based in)\s*:?\s*", "", seg, flags=re.IGNORECASE)
            m = LOCATION.fullmatch(seg)
            if m and not re.match(r"\d", seg):
                add("city", m["city"], line.text)
                if m["region"]:
                    add("region", m["region"], line.text)
                country = m["country"] or m["country2"]
                if country:
                    add("country", country, line.text)
    if "email" not in found:  # an email address is unambiguous wherever it appears
        for line in all_lines:
            m = EMAIL.search(line.text)
            if m:
                add("email", m.group(0), line.text, "needs_review", ["Found outside the top of the resume."])
                break
    return list(found.values())


# --- Links ---

def normalize_url(raw: str) -> str | None:
    """https URL with a lower-case host, or None when unsafe or unusable (only http(s), no credentials or spaces)."""
    url = raw.strip().rstrip(".,;:)]}>'\"")
    if not url or len(url) > 2048 or re.search(r"[\s<>\"'\\^`{}]", url):
        return None
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in ("http", "https") or "@" in parts.netloc or not host or "." not in host:
        return None
    if not re.fullmatch(r"[a-z0-9.-]+", host) or host.startswith((".", "-")) or ".." in host:
        return None
    netloc = host + (f":{port}" if port else "")
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "", parts.query, ""))


def link_key(url: str) -> str:
    p = urlsplit(url)
    return ((p.hostname or "").removeprefix("www.") + p.path.rstrip("/")).lower()


def _classify(url: str, prominent: bool) -> tuple[str, Status, list[str]]:
    p = urlsplit(url)
    host = (p.hostname or "").removeprefix("www.")
    path = [s for s in p.path.split("/") if s]
    if host.endswith("linkedin.com"):
        if len(path) >= 2 and path[0] == "in":
            return "linkedin", "found", []
        return "other", "needs_review", ["A LinkedIn page that isn't a personal profile."]
    if host == "github.com":
        if len(path) == 1:
            return "github", "found", []
        return "other", "needs_review", ["Looks like a GitHub repository rather than your profile."]
    if not prominent:
        return "other", "needs_review", ["Found in the body of the resume, not with your contact details."]
    if "portfolio" in url.lower() or host.endswith((".design", "behance.net", "dribbble.com")):
        return "portfolio", "found", []
    return "website", "needs_review", ["Personal website or portfolio? Check the type."]


def parse_links(doc: ExtractedText, sections: list[Section]) -> list[Suggestion]:
    out: dict[str, Suggestion] = {}

    def add(raw: str, evidence: str, section: str, prominent: bool) -> None:
        url = normalize_url(raw)
        if not url:
            return
        key = link_key(url)
        if key in out:
            if prominent and out[key].status == "needs_review" and out[key].value["kind"] == "other":
                del out[key]  # the same link also appears with the contact details
            else:
                return
        kind, status, notes = _classify(url, prominent)
        out[key] = Suggestion({"kind": kind, "label": None, "url": url}, _excerpt(evidence), section, status, notes)

    for s in sections:
        top = s.key in ("header", "contact")
        for line in s.lines:
            for m in URL.finditer(line.text):
                add(m.group(1), line.text, s.label, top)
            if top:
                for m in BARE_DOMAIN.finditer(line.text):  # the lookbehind skips the domain of an email address
                    add(m.group(1), line.text, s.label, top)
    for target in doc.links:
        if target.lower().startswith(("http://", "https://")):
            add(target, "Hyperlink in the document: " + target, "Hyperlinks", True)
    return list(out.values())


# --- Experience and education blocks ---

ABBREVIATION_END = re.compile(r"\b(?:inc|co|corp|ltd|llc|jr|sr|st|dept|univ|[A-Z])\.$", re.IGNORECASE)


def _header_like(line: Line) -> bool:
    text, bullet = _strip_bullet(line.text)
    sentence_end = text.endswith(";") or (text.endswith(".") and not ABBREVIATION_END.search(text))
    return not bullet and not line.bullet and len(text) <= 90 and not sentence_end and bool(text) \
        and not text[:1].islower() and not TECH_LABEL.match(text)  # lower-case start: a wrapped bullet line


def _parts(text: str) -> list[str]:
    parts = [_tidy(p) for p in SEPARATORS.split(text)]
    parts = [p for p in parts if p and not re.fullmatch(r"[\W_]+", p)]
    if len(parts) == 1 and ", " in parts[0]:  # "Software Engineer, Fictional Co." (keep "Co., Inc." with the name)
        chunks = re.split(r",\s+(?!(?:inc|llc|ltd|co|corp|l\.?p)\b\.?)", parts[0], flags=re.IGNORECASE)
        parts = [_tidy(c) for c in chunks if _tidy(c)]
    return parts


def _location(text: str) -> tuple[str, str | None, str | None]:
    """Removes a trailing "City, ST" and a Remote/Hybrid/On-site marker. Returns (rest, location, workplace)."""
    workplace = None
    m = WORKPLACE.search(text)
    if m:
        word = m.group(1).lower().replace("-", "")
        workplace = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "inoffice": "onsite"}[word]
        text = text[: m.start()] + "  |  " + text[m.end():]
    location = None
    for m in LOCATION.finditer(text):
        if not text[m.end():].strip(" |,;-–—()"):  # only at the end of a heading line
            location = _tidy(m.group(0))
            text = text[: m.start()]
            break
    return text, location, workplace


def _title_and_employer(parts: list[str]) -> tuple[str | None, str | None, list[str], bool]:
    """(title, employer, other parts, sure). Decided by explicit "at", or by job-title and organisation words."""
    for p in parts:
        m = re.fullmatch(r"(.+?)\s+(?:at|@)\s+(.+)", p)
        if m and TITLE_WORDS.search(m.group(1)):
            return _tidy(m.group(1)), _tidy(m.group(2)), [x for x in parts if x is not p], True
    titles = [p for p in parts if TITLE_WORDS.search(p) and not ORG_WORDS.search(p)]
    orgs = [p for p in parts if ORG_WORDS.search(p) and not TITLE_WORDS.search(p)]
    title = titles[0] if titles else None
    employer = orgs[0] if orgs else None
    rest = [p for p in parts if p is not title and p is not employer]
    sure = bool(title or employer)
    if title is None and rest:
        title = rest.pop(0)
    if employer is None and rest:
        employer = rest.pop(0)
    return title, employer, rest, sure and title is not None and employer is not None


def _description(lines: list[Line]) -> tuple[str | None, list[str]]:
    """Bullets become "- " lines; PDF line-wraps are joined back onto their bullet. Tech-label lines are split out."""
    out: list[str] = []
    tech: list[str] = []
    for line in lines:
        text, bullet = _strip_bullet(line.text)
        bullet = bullet or line.bullet
        m = TECH_LABEL.match(text)
        if m:
            tech += [_tidy(t) for t in re.split(r"[,;|•·]", m.group(1)) if _tidy(t)]
            continue
        if bullet:
            out.append("- " + text)
        elif out and out[-1].startswith("- ") and text[:1].islower():  # a wrapped bullet line
            out[-1] += " " + text
        else:
            out.append(text)
    tech_names = [skilldb.lookup(t) or t for t in tech]
    return ("\n".join(out) or None), list(dict.fromkeys(tech_names))


def _anchors(lines: list[Line]) -> list[int]:
    out = []
    for i, line in enumerate(lines):
        text, bullet = _strip_bullet(line.text)
        if bullet or line.bullet:
            continue
        d = find_dates(text)
        if d and (not d.single or len(text) <= 70):
            out.append(i)
    return out


def _blocks(lines: list[Line], anchors: list[int]) -> list[tuple[int, int, int]]:
    """(start, anchor, end) per entry: up to two heading lines above each dated line belong to it."""
    starts = []
    for k, a in enumerate(anchors):
        lo = anchors[k - 1] + 1 if k else 0
        s = a
        while s - 1 >= lo and a - (s - 1) <= 2 and _header_like(lines[s - 1]):
            s -= 1
        starts.append(s)
    return [(starts[k], a, starts[k + 1] if k + 1 < len(starts) else len(lines)) for k, a in enumerate(anchors)]


def parse_experience(section: Section) -> tuple[list[Suggestion], list[str]]:
    lines = section.lines
    anchors = _anchors(lines)
    if not anchors:
        return [], ["\n".join(line.text for line in lines)] if lines else []
    leftovers = ["\n".join(line.text for line in lines[: _blocks(lines, anchors)[0][0]])]
    out: list[Suggestion] = []
    for start, anchor, end in _blocks(lines, anchors):
        dates = find_dates(lines[anchor].text)
        assert dates
        head = [lines[i].text for i in range(start, anchor)] + [_cut(lines[anchor].text, dates.span)]
        body_start = anchor + 1
        texts: list[str] = []
        location = workplace = employment = None
        notes: list[str] = []

        def take(text: str) -> None:
            nonlocal location, workplace, employment
            m = EMPLOYMENT_TYPE.search(text)
            if m:
                employment = employment or EMPLOYMENT_LABELS[m.group(1).lower().split("-")[0].split(" ")[0]]
                text = text[: m.start()] + "  |  " + text[m.end():]
            text, loc, wp = _location(text)
            location, workplace = location or loc, workplace or wp
            texts.extend(_parts(text))

        for h in head:
            take(h)
        while body_start < end and body_start - anchor <= 2 and len(texts) < 2 and _header_like(lines[body_start]) \
                and not TECH_LABEL.match(lines[body_start].text):
            take(lines[body_start].text)
            body_start += 1
        title, employer, extra, sure = _title_and_employer(texts)
        if employer is None and out and title:
            prev = out[-1].value["employer"]
            if prev:
                employer = prev
                notes.append("No employer on this entry; assumed to be another role at the previous employer.")
                sure = False
        description, technologies = _description(lines[body_start:end])
        if extra:
            notes.append("Also in the heading (not imported): " + "; ".join(extra))
        if not sure:
            notes.append("Check that the job title and employer are correct and not swapped.")
        if dates.single:
            notes.append("Only one date was found for this role.")
        record = {"employer": employer or "", "title": title or "", "employment_type": employment,
                  **_date_fields(dates), "is_current": dates.current, "location": location,
                  "workplace_type": workplace, "description": description, "technologies": technologies}
        if dates.single:  # one date: don't guess whether it's the start or the end
            record.update(start_year=record["end_year"], start_month=record["end_month"], end_year=None, end_month=None)
        evidence = _excerpt(*(lines[i].text for i in range(start, min(end, body_start + 2))))
        status: Status = "found" if sure and title and employer and not dates.single else "needs_review"
        out.append(Suggestion(record, evidence, section.label, status, notes))
    return out, [x for x in leftovers if x.strip()]


def parse_education(section: Section) -> tuple[list[Suggestion], list[str]]:
    lines = section.lines
    anchors = [i for i, line in enumerate(lines) if _header_like(line) and INSTITUTION.search(line.text)]
    degree_first = bool(anchors) and anchors[0] > 0 and bool(DEGREE.search(lines[anchors[0] - 1].text))
    if not anchors:
        anchors = [i for i, line in enumerate(lines) if _header_like(line) and DEGREE.search(line.text)]
    if not anchors:
        return [], ["\n".join(line.text for line in lines)] if lines else []
    starts = [a - 1 if degree_first and a > 0 and (k == 0 or a - 1 > anchors[k - 1]) else a for k, a in enumerate(anchors)]
    leftovers = ["\n".join(line.text for line in lines[: starts[0]])]
    out: list[Suggestion] = []
    for k, start in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(lines)
        block = lines[start:end]
        head_n = 0
        while head_n < min(3, len(block)) and _header_like(block[head_n]) and not re.match(r"(?i)(gpa|honou?rs|coursework|relevant)", block[head_n].text):
            head_n += 1
        head_n = max(head_n, 1)
        head = [line.text for line in block[:head_n]]
        notes_lines = [_strip_bullet(line.text)[0] for line in block[head_n:]]
        joined = "  |  ".join(head)
        dates = find_dates(joined)
        notes: list[str] = []
        if dates:
            joined = _cut(joined, dates.span)
        expected = bool(re.search(r"\b(expected|anticipated)\b", joined, re.IGNORECASE))
        joined = re.sub(r"\b(expected|anticipated|graduat(?:ed|ion)|class of)\b:?", " ", joined, flags=re.IGNORECASE)
        institution = degree = field_of_study = location = None
        degree_part = None
        for raw in joined.split("  |  "):
            text, loc, _ = _location(raw)
            location = location or loc
            for part in _parts(text):
                if institution is None and INSTITUTION.search(part) and not DEGREE.search(part):
                    institution = part
                    continue
                m = DEGREE.search(part)
                if degree is None and m:
                    degree, degree_part = _tidy(m.group(0)), part
                    tail = re.sub(r"^\s*(?:degree\s+)?(?:in|of|:|,|-|–)\s*", "", part[m.end():]).strip()
                    field_of_study = _tidy(tail) or None
                elif degree is not None and field_of_study is None and part is not degree_part and not INSTITUTION.search(part):
                    field_of_study = part
        record = {"institution": institution or "", "degree": degree, "field_of_study": field_of_study,
                  **_date_fields(dates), "currently_attending": bool(dates and dates.current), "location": location,
                  "notes": "\n".join(n for n in notes_lines if n) or None}
        if dates and dates.single:
            notes.append("One date found; it was treated as the graduation date.")
        if expected:
            notes.append("The resume says this graduation date is expected.")
        if not institution:
            notes.append("No institution name found.")
        if not degree:
            notes.append("No degree found.")
        status: Status = "found" if institution and degree else "needs_review"
        out.append(Suggestion(record, _excerpt(*(line.text for line in block[:head_n + 1])), section.label, status, notes))
    return out, [x for x in leftovers if x.strip()]


# --- Skills ---

PROFICIENCY = {"beginner": "beginner", "basic": "beginner", "familiar": "beginner", "intermediate": "intermediate",
               "proficient": "advanced", "advanced": "advanced", "expert": "expert"}
CATEGORY_LABELS = {"languages": vocab.LANG, "programming languages": vocab.LANG, "programming": vocab.LANG,
                   "frameworks": vocab.FW, "libraries": vocab.FW, "frameworks and libraries": vocab.FW,
                   "databases": vocab.DB, "cloud": vocab.CLOUD, "cloud and infrastructure": vocab.CLOUD,
                   "devops": vocab.DEVOPS, "testing": vocab.TEST, "tools": vocab.TOOLS}


def parse_skills(section: Section, seen: set[str]) -> tuple[list[Suggestion], list[str]]:
    out: list[Suggestion] = []
    leftovers: list[str] = []
    for line in section.lines:
        text, _ = _strip_bullet(line.text)
        label = None
        proficiency_label = None
        proficient = ""  # the resume's word when it isn't one of the profile's levels ("Familiar", "Proficient")
        m = re.match(r"^([A-Za-z][A-Za-z &/+-]{1,40}):\s*(.+)$", text)
        if m:
            label, text = m.group(1).strip(), m.group(2)
            proficiency_label = PROFICIENCY.get(label.lower())
            proficient = label.lower() if proficiency_label and label.lower() != proficiency_label else ""
        unknown = []
        for raw in re.split(r"[,;|•·](?![^()]*\))|\s{3,}", text):
            item = re.sub(r"^(?:and|&)\s+", "", raw.strip()).strip(" .")
            if not item:
                continue
            notes: list[str] = []
            prof, word_proficient = proficiency_label, proficient
            pm = re.search(r"\((beginner|basic|familiar|intermediate|proficient|advanced|expert)\)", item, re.IGNORECASE)
            if pm:
                word = pm.group(1).lower()
                prof, word_proficient = PROFICIENCY[word], word if PROFICIENCY[word] != word else ""
                item = (item[: pm.start()] + item[pm.end():]).strip()
            years = None
            ym = re.search(r"\(?\b(\d{1,2})\+?\s*(?:years?|yrs?)\b\)?", item, re.IGNORECASE)
            if ym:
                years = int(ym.group(1))
                item = (item[: ym.start()] + item[ym.end():]).strip()
            if word_proficient:
                notes.append(f"“{word_proficient.title()}” on the resume was mapped to {prof.title()}; check the level.")
            name = skilldb.lookup(item)
            category = CATEGORY_LABELS.get((label or "").lower()) or (skilldb.category(name) if name else None) \
                or (label.title() if label and not proficiency_label else "Other")
            status: Status = "needs_review" if word_proficient else "found"
            if name is None:
                if len(item) > 40 or len(item.split()) > 4 or re.search(r"[.!?]\s", item) or not re.search(r"[A-Za-z]", item):
                    unknown.append(item)
                    continue
                name, status = item, "needs_review"
                notes.append("Not in CareerOps' skill dictionary; check it's a skill you want to list.")
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            out.append(Suggestion({"name": name, "category": category, "proficiency": prof, "years_experience": years},
                                  _excerpt(line.text), section.label, status, notes))
        if unknown:
            leftovers.append(", ".join(unknown))
    return out, leftovers


# --- Parser ---

class RuleBasedParser:
    name = "rules-v1"

    def parse(self, doc: ExtractedText) -> ParsedResume:
        sections = split_sections(doc.lines)
        result = ParsedResume(warnings=list(doc.warnings))
        top = [line for s in sections if s.key in ("header", "contact") for line in s.lines]
        result.contact = parse_contact(top, doc.lines, LABELS["header"])
        result.links = parse_links(doc, sections)
        if not any(s.key in ("experience", "education", "skills") for s in sections):
            result.warnings.append("No Experience, Education or Skills headings were recognised, so only contact "
                                   "details and links were extracted. The full text is shown for reference.")
        used_header = {s.evidence for s in result.contact} | {s.evidence for s in result.links}
        seen_skills: set[str] = set()
        for s in sections:
            leftovers: list[str] = []
            if s.key == "experience":
                found, leftovers = parse_experience(s)
                result.experience += found
            elif s.key == "education":
                found, leftovers = parse_education(s)
                result.education += found
            elif s.key == "skills":
                found, leftovers = parse_skills(s, seen_skills)
                result.skills += found
            elif s.key in ("header", "contact"):
                leftovers = ["\n".join(line.text for line in s.lines if not any(line.text in e for e in used_header))]
            else:
                leftovers = ["\n".join(line.text for line in s.lines)]
            result.unrecognized += [(s.label, text) for text in leftovers if text.strip()]
        if result.experience and not any(x.status == "found" for x in result.experience):
            result.warnings.append("Employment entries couldn't be separated reliably; review each one carefully.")
        for s in sections:  # unambiguous skills mentioned outside the skills list: suggested, not selected
            if s.key in ("skills", "header", "contact"):
                continue
            for name in skilldb.find_in_text("\n".join(line.text for line in s.lines)):
                if name.lower() not in seen_skills:
                    seen_skills.add(name.lower())
                    evidence = next(line.text for line in s.lines if name.lower() in line.text.lower()
                                    or any(a in line.text.lower() for a in vocab.ALIASES if vocab.ALIASES[a] == name))
                    result.skills.append(Suggestion(
                        {"name": name, "category": skilldb.category(name), "proficiency": None, "years_experience": None},
                        _excerpt(evidence), s.label, "needs_review", [f"Mentioned under {s.label}, not in a skills list."]))
        return result
