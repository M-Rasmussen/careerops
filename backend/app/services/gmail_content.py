"""What CareerOps keeps of a Gmail message, decided by fixed rules (no AI, nothing sent anywhere).

`assess(message, context)` reads only a message's metadata (sender, recipients, subject, snippet, labels, list
headers) and says whether it is employment correspondence worth keeping and why:
- recruiting systems (ATS, assessment and interview-scheduling platforms) are kept;
- job boards are kept when the message is personal (a recruiter's or employer's message, an application update), never
  for alerts and recommendations: the decision is the message's, never the sender's alone;
- known correspondents (someone already in stored employment correspondence) are kept;
- otherwise the subject (and, for non-bulk mail, the snippet) must name an application, interview, assessment, offer
  or a role together with a job word. Job-alert digests are skipped and counted; everything else is not kept.
Sent messages follow the same rules from the recipients' side; replies in a stored conversation are always kept (the
caller checks the thread first). The result is a gate for Phase 3's categories and action states, not a category.

`stored_content(message)` turns a full message into the minimal record that is sealed: names and addresses, subject,
snippet, plain text (HTML reduced to text) bounded to BODY_CHARS, and inline calendar text bounded to CALENDAR_CHARS.
Parts held as attachments (an attachmentId or a file name) are never read; links are never opened. Content is untrusted
data: it is stored and shown as text, never interpreted."""
import base64
import email.utils
import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable

BODY_CHARS = 10_000
CALENDAR_CHARS = 4_000
SUBJECT_CHARS = 500
SNIPPET_CHARS = 300
NAME_CHARS = 200
MAX_RECIPIENTS = 20
MAX_LINKS = 200

RECRUITING_SYSTEMS = (
    "greenhouse.io", "greenhouse-mail.io", "lever.co", "ashbyhq.com", "smartrecruiters.com", "workable.com",
    "workablemail.com", "myworkday.com", "myworkdayjobs.com", "icims.com", "jobvite.com", "taleo.net",
    "successfactors.com", "successfactors.eu", "bamboohr.com", "breezy.hr", "applytojob.com", "jazzhr.com",
    "recruitee.com", "teamtailor.com", "teamtailor-mail.com", "gem.com", "goodtime.io", "paradox.ai", "hirevue.com",
    "hackerrank.com", "hackerrankforwork.com", "codesignal.com", "codility.com", "karat.com", "karat.io",
    "coderpad.io", "coderbyte.com", "testgorilla.com", "dover.com", "pinpointhq.com", "jobscore.com",
)
JOB_BOARDS = (
    "linkedin.com", "indeed.com", "dice.com", "ziprecruiter.com", "glassdoor.com", "monster.com", "careerbuilder.com",
    "wellfound.com", "angel.co", "builtin.com", "hired.com", "otta.com", "welcometothejungle.com", "simplyhired.com",
    "theladders.com", "jobright.ai", "joinhandshake.com", "levels.fyi",
)
# Addresses that relay a recruiter's or employer's own message
RELAYS = ("inmail-hit-reply@linkedin.com", "@indeedemail.com", "@reply.dice.com")

APPLICATION = re.compile(
    r"\b(your application|application (received|submitted|confirmation|status|update)|applications? (for|to)\b|"
    r"thanks? (you )?for (applying|your application)|thank you for your interest in|applied (for|to)\b|"
    r"your candidacy|interview (invitation|request|confirmation|scheduled|availability)|invitation to interview|"
    r"schedule (an |your )?interview|(technical|coding|online) (assessment|challenge|test)|take[- ]home|"
    r"offer letter|job offer|offer of employment|next steps? (in|for) (the|your) (process|application))", re.I)
GENERIC = re.compile(
    r"\b(interview(ing)?|recruit(er|ing|ment)|candidate|talent acquisition|hiring (manager|team)|phone screen|"
    r"screening call|technical screen|background check|reference check|onboarding)\b", re.I)
ROLE = re.compile(
    r"\b(engineer(ing)?|developer|programmer|architect|sdet|qa|tester|devops|sre|analyst|scientist|technologist|"
    r"full[- ]stack|back[- ]?end|front[- ]?end|software|automation)\b", re.I)
JOB = re.compile(
    r"\b(opportunit(y|ies)|role|position|opening|job|contract|c2c|w2|full[- ]time|hiring|requirement|vacancy)\b", re.I)
BOARD_PERSONAL = re.compile(
    r"\b(sent you a (message|note)|new message|messaged you|message from|inmail|replied|recruiter|reached out|"
    r"contacted you|invit(ed|ation) (you )?to apply|interested in your (profile|background)|your application|"
    r"application (was )?(sent|viewed|submitted)|viewed your application|applied|interview|employer)\b", re.I)
DIGEST = re.compile(
    r"\b(job alerts?|jobs? for you|new jobs|jobs you may|recommended (jobs|for you)|jobs? matching|matching jobs|"
    r"job recommendations|similar jobs|top jobs|jobs near you|(is|are) hiring|daily digest|weekly digest|"
    r"\d+\+? (new )?(jobs|roles|positions)|viewed your profile|appeared in \d* ?searches|salary insights)\b", re.I)
DIGEST_SENDERS = ("jobalerts", "jobalert", "jobs-listings", "alert", "alerts", "digest", "recommendations")


@dataclass
class Context:
    """What the rules know about this mailbox: the account's own address, keyed hashes of known correspondents
    (`lookup` makes one from an address), employer domains from the company registry."""

    account: str
    lookup: Callable[[str], str]
    known: set[str] = field(default_factory=set)
    employer_domains: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Decision:
    keep: bool
    reason: str  # a GMAIL_RELEVANCE value when kept, a GMAIL_SKIPPED value when not


def headers(message: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for h in (message.get("payload") or {}).get("headers") or []:
        if isinstance(h, dict) and isinstance(h.get("name"), str) and isinstance(h.get("value"), str):
            out.setdefault(h["name"].lower(), h["value"])
    return out


def addresses(value: str | None) -> list[tuple[str, str]]:
    """(name, address) pairs with a plausible address, lower-cased addresses."""
    pairs = email.utils.getaddresses([value or ""])
    return [(name.strip()[:NAME_CHARS], addr.strip().lower()) for name, addr in pairs if "@" in addr][:MAX_RECIPIENTS]


def _domain(address: str) -> str:
    return address.rsplit("@", 1)[-1]


def _under(domain: str, suffixes: tuple[str, ...] | set[str]) -> bool:
    return any(domain == s or domain.endswith("." + s) for s in suffixes)


def labels(message: dict) -> set[str]:
    return {x for x in message.get("labelIds") or [] if isinstance(x, str)}


def assess(message: dict, ctx: Context) -> Decision:
    labs, h = labels(message), headers(message)
    if "TRASH" in labs:
        return Decision(False, "trash")
    if "DRAFT" in labs:
        return Decision(False, "draft")
    if "CHAT" in labs:
        return Decision(False, "chat")
    subject = h.get("subject", "")
    snippet = html.unescape(str(message.get("snippet") or ""))
    bulk = bool(h.get("list-unsubscribe") or h.get("list-id")) or h.get("precedence", "").lower() in ("bulk", "list")
    if "SENT" in labs:
        others = [a for _, a in addresses(h.get("to")) + addresses(h.get("cc")) if a != ctx.account]
        if any(ctx.lookup(a) in ctx.known for a in others):
            return Decision(True, "known_correspondent")
        if APPLICATION.search(subject) or GENERIC.search(subject) or (ROLE.search(subject) and JOB.search(subject)):
            return Decision(True, "content")
        if any(_under(_domain(a), RECRUITING_SYSTEMS) or _under(_domain(a), ctx.employer_domains) for a in others) \
                and (JOB.search(subject) or ROLE.search(subject)):
            return Decision(True, "employer")
        return Decision(False, "unrelated")

    sender = (addresses(h.get("from")) or [("", "")])[0][1]
    if not sender or sender == ctx.account:
        return Decision(False, "self" if sender else "unrelated")
    domain, local = _domain(sender), sender.split("@", 1)[0]
    if (DIGEST.search(subject) or local in DIGEST_SENDERS) and not APPLICATION.search(subject):
        return Decision(False, "digest")
    if any(sender == r or (r.startswith("@") and sender.endswith(r)) for r in RELAYS):
        return Decision(True, "job_board")
    if _under(domain, RECRUITING_SYSTEMS):
        return Decision(True, "recruiting_system")
    if _under(domain, JOB_BOARDS):
        personal = BOARD_PERSONAL.search(subject) or BOARD_PERSONAL.search(snippet) or APPLICATION.search(subject)
        return Decision(True, "job_board") if personal else Decision(False, "unrelated")
    if ctx.lookup(sender) in ctx.known:
        return Decision(True, "known_correspondent")
    if APPLICATION.search(subject):
        return Decision(True, "employer" if _under(domain, ctx.employer_domains) else "content")
    if _under(domain, ctx.employer_domains) and (GENERIC.search(subject) or (ROLE.search(subject) and JOB.search(subject))
                                                 or (JOB.search(subject) and not bulk)):
        return Decision(True, "employer")
    if not bulk and (GENERIC.search(subject) or (ROLE.search(subject) and JOB.search(subject))
                     or APPLICATION.search(snippet)):
        return Decision(True, "content")
    return Decision(False, "unrelated")


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "article"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "a" and len(self.links) < MAX_LINKS:
            href = dict(attrs).get("href")
            if href and href.lower().startswith(("http://", "https://")):
                self.links.append(href[:2048])
        if tag in ("script", "style", "head", "title"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head", "title"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def _parse(markup: str) -> _Text:
    parser = _Text()
    parser.feed(markup)
    parser.close()
    return parser


def _tidy(text: str) -> str:
    lines = [re.sub(r"[ \t ]+", " ", line).strip() for line in text.replace("\r\n", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _walk(part: dict) -> Any:
    yield part
    for child in part.get("parts") or []:
        if isinstance(child, dict):
            yield from _walk(child)


def _inline(part: dict) -> str | None:
    """A part's own text, or None when it is an attachment (never fetched) or empty."""
    body = part.get("body") or {}
    if body.get("attachmentId") or part.get("filename") or not isinstance(body.get("data"), str):
        return None
    raw = base64.urlsafe_b64decode(body["data"] + "=" * (-len(body["data"]) % 4))
    charset = "utf-8"
    for h in part.get("headers") or []:
        if isinstance(h, dict) and str(h.get("name", "")).lower() == "content-type":
            found = re.search(r'charset="?([\w.:-]+)"?', str(h.get("value", "")), re.I)
            charset = found.group(1) if found else charset
    try:
        return raw.decode(charset, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def stored_content(message: dict) -> tuple[dict[str, Any], bool]:
    """(the record to seal, whether the body was cut at BODY_CHARS)."""
    h = headers(message)
    plain, markup, calendar = [], [], []
    for part in _walk(message.get("payload") or {}):
        mime = str(part.get("mimeType", "")).lower()
        if mime in ("text/plain", "text/html", "text/calendar"):
            text = _inline(part)
            if text:
                (plain if mime == "text/plain" else markup if mime == "text/html" else calendar).append(text)
    parsed = _parse("\n".join(markup))
    body = _tidy("\n\n".join(plain) if plain else "".join(parsed.parts))
    sender = (addresses(h.get("from")) or [("", "")])[0]
    record = {
        "from": {"name": sender[0], "address": sender[1]},
        "to": [{"name": n, "address": a} for n, a in addresses(h.get("to"))],
        "cc": [{"name": n, "address": a} for n, a in addresses(h.get("cc"))],
        "subject": h.get("subject", "")[:SUBJECT_CHARS],
        # in memory only: keyed hashes of these are kept, to recognize a reply sent in another conversation
        "message_id": h.get("message-id", "").strip(), "in_reply_to": h.get("in-reply-to", "").strip(),
        "snippet": html.unescape(str(message.get("snippet") or ""))[:SNIPPET_CHARS],
        "body": body[:BODY_CHARS],
        "calendar": "\n".join(calendar)[:CALENDAR_CHARS] or None,
        "links": parsed.links,  # link targets of the HTML part, in memory only (gmail_matching keeps posting URLs)
    }
    return record, len(body) > BODY_CHARS
