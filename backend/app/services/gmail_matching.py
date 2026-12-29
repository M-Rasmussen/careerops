"""Gmail Phase 4: matching employment conversations to submitted applications, applications in preparation, saved jobs
and discovered jobs. Fixed rules, no AI, computed on this server from each conversation's own stored evidence: the
subject, excerpt, names and addresses of every message, and the posting references kept when it was stored (job-posting
URLs and stated requisition ids, `references`).

A target is a saved job (its application, if any, comes with it) or a discovered posting (grouped with its duplicates;
once saved it is its saved job). Evidence for a target:
- url: one of its posting URLs, or its ATS posting id inside a URL of that ATS;
- requisition: its requisition id stated in a message;
- employer: a counterpart's address is at the employer's own domain (never a job board, ATS or mail provider), or the
  employer's name is in a sender/recipient name, the subject or the excerpt;
- title: its title in the subject or excerpt (the longest matching wording wins);
- correspondent: a person (not a shared or no-reply mailbox) from this conversation is in another conversation linked
  to that target.
Linked automatically only on a posting URL; a requisition id or the title together with the employer; or the employer
together with a correspondent: and only when exactly one target qualifies. An employer domain or name alone, or a title
alone, is never enough: at most a suggestion. The applicant's links and rejections are never changed by matching, and
nothing here changes an application, a saved job or a discovered posting."""
from __future__ import annotations

import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import Application, Company, DiscoveredJob, GmailMessage, GmailThread, GmailThreadLink, Job
from app.schemas import JobCreate
from app.services import encryption, gmail_content

MAX_URLS, MAX_IDS, MAX_SUGGESTIONS = 20, 10, 3
ATS_PROVIDERS = ("greenhouse", "lever", "ashby", "smartrecruiters", "workable")
# never an employer's own domain: job boards, recruiting systems, mail providers
SYSTEM_DOMAINS = set(gmail_content.RECRUITING_SYSTEMS) | set(gmail_content.JOB_BOARDS) | {"indeedemail.com"}
GENERIC_DOMAINS = SYSTEM_DOMAINS | {
    "gmail.com", "googlemail.com", "google.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
    "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "himalayas.app"}
SHARED_MAILBOX = re.compile(r"^(?:no-?reply|do-?not-?reply|donotreply|notifications?|jobs?|careers?|talent|recruit\w*|"
                            r"hr|hiring|team|info|support|apply|applications?|people|hello|contact)\b", re.I)

URL = re.compile(r"https?://[^\s<>\"'\])}]+", re.I)
JOBLIKE = re.compile(r"greenhouse\.io|lever\.co|ashbyhq\.com|smartrecruiters\.com|workable\.com|myworkdayjobs\.com|"
                     r"icims\.com|jobvite\.com|/(?:jobs?|careers?|positions?|openings?|postings?|requisitions?)(?:[/?#]|$)|"
                     r"gh_jid=", re.I)
# never kept: links that may carry a personal token or only track clicks (address part), or a personal parameter
PRIVATE = re.compile(r"unsubscribe|token|login|log-in|signin|sign-in|oauth|password|verif|magic|session|preferences|"
                     r"track|click|redirect", re.I)
PRIVATE_PARAM = re.compile(r"(?:^|&)(?:token|e|email|uid|u|user(?:_?id)?|key|sig|signature|hash|code|auth|session|"
                           r"t)=", re.I)
REQ_LABEL = re.compile(r"\b(?:req(?:uisition)?|job|posting|position|opening)\s*(?:id|#|no\.?|number|code)\s*[:#.]?\s*"
                       r"([A-Z0-9][A-Z0-9#_/-]{2,24})", re.I)
REQ_SHAPE = re.compile(r"\b(?:JR|REQ|R)-?\d{4,9}\b")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# after a one-word employer name: not another capitalized word ("Example" in "Example Labs" is someone else), unless a
# hiring word ("Ramp Talent")
NOT_ANOTHER_NAME = (r"(?!\s+(?!(?:Talent|Recruiting|Recruitment|Recruiter|Hiring|Careers|Jobs|Team|HR|People|Inc|LLC|"
                    r"Corp)\b)[A-Z][a-z])")
LEGAL = re.compile(r"[,\s]+(?:inc|llc|ltd|limited|corp|corporation|co|plc|gmbh|lp|llp|pbc|s\.?a|a\.?g)\.?$", re.I)


# --- what a message keeps for matching ---

def normal_url(url: str) -> str | None:
    """host + path (lower case, no www., no trailing slash) and a Greenhouse gh_jid; nothing else of the query."""
    try:
        parts = urlsplit(url.strip().rstrip(".,;:!?"))
        host = (parts.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    jid = parse_qs(parts.query).get("gh_jid", [""])[0]
    return f"{host}{parts.path.rstrip('/').lower()}" + (f"?gh_jid={jid}" if jid.isdigit() else "")


def normal_req(value: str | None) -> str | None:
    key = re.sub(r"[^A-Z0-9]", "", (value or "").upper())
    return key if len(key) >= 3 and any(c.isdigit() for c in key) else None


def references(content: dict[str, Any]) -> dict[str, list[str]]:
    """Posting URLs (job-posting shaped, no personal tokens, query dropped) and stated requisition ids of a message,
    from its full text and link targets (kept, encrypted, with the minimized content)."""
    text = "\n".join(str(content.get(k) or "") for k in ("subject", "body", "excerpt"))
    urls: list[str] = []
    for raw in [*(content.get("links") or []), *URL.findall(text)]:
        if len(urls) >= MAX_URLS:
            break
        base, _, query = raw.partition("?")
        if JOBLIKE.search(raw) and not PRIVATE.search(base) and not PRIVATE_PARAM.search(query) \
                and (n := normal_url(raw)) and n not in urls:
            urls.append(n[:500])
    ids: list[str] = []
    for value in [m.group(1) for m in REQ_LABEL.finditer(text)] + REQ_SHAPE.findall(text):
        if (key := normal_req(value)) and key not in ids:
            ids.append(key)
    kept = content.get("refs") or {}  # classified again from minimized content: what the full text gave stays
    return {"urls": list(dict.fromkeys([*(kept.get("urls") or []), *urls]))[:MAX_URLS],
            "ids": list(dict.fromkeys([*(kept.get("ids") or []), *ids]))[:MAX_IDS]}


# --- targets ---

def norm(text: str) -> str:
    """Lower-case words padded with spaces, for whole-phrase search: " senior qa engineer "."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower().replace("&", " and ")
    text = re.sub(r"\bsr\b\.?", "senior", re.sub(r"\bjr\b\.?", "junior", text))
    return " " + " ".join(re.findall(r"[a-z0-9+#]+", text)) + " "


def _company_name(name: str) -> str:
    return LEGAL.sub("", (name or "").strip())


def _host(url: str | None) -> str | None:
    try:
        host = (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return None
    host = re.sub(r"^(?:www|careers|jobs|apply)\.", "", host)
    return host if host and not _generic(host) else None


def _generic(domain: str, domains: set[str] = GENERIC_DOMAINS) -> bool:
    return any(domain == g or domain.endswith("." + g) for g in domains)


def title_variants(title: str) -> set[str]:
    """The title and its part before " - ", " | " or ", " (parentheses dropped), at least two words each."""
    bare = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title or "")
    out = {norm(bare)}
    for sep in (" - ", " – ", " — ", " | ", ", "):
        if sep in bare:
            out.add(norm(bare.split(sep)[0]))
    return {v for v in out if len(v.split()) >= 2}


@dataclass
class Target:
    key: str  # "job:<saved job id>" or "discovered:<earliest posting id>"
    job_id: uuid.UUID | None = None
    discovered_job_id: uuid.UUID | None = None
    application_status: str | None = None
    unsaved: bool = False
    closed: bool = True
    names: set[str] = field(default_factory=set)  # padded, normalized
    single: set[str] = field(default_factory=set)  # one-word names, matched as written (or upper case)
    domains: set[str] = field(default_factory=set)
    titles: set[str] = field(default_factory=set)
    urls: set[str] = field(default_factory=set)
    posting_ids: set[str] = field(default_factory=set)
    requisitions: set[str] = field(default_factory=set)

    @property
    def rank(self) -> tuple[int, bool, str]:
        level = 0 if self.application_status not in (None, "preparing") else 1 if self.application_status else \
            2 if self.job_id else 3
        return level, self.closed and level == 3, self.key

    def add_name(self, name: str) -> None:
        bare = _company_name(name)
        n = norm(bare)
        if len(n.strip()) >= 3:
            (self.single if len(n.split()) == 1 else self.names).add(bare if len(n.split()) == 1 else n)


class Index:
    """Every possible target with what identifies it (loaded per matching run)."""

    def __init__(self, session: Session) -> None:
        self.targets: dict[str, Target] = {}
        self.discovered_key: dict[uuid.UUID, str] = {}
        apps = dict(session.execute(select(Application.job_id, Application.status)).all())
        for j in session.execute(select(Job.id, Job.company, Job.title, Job.posting_url, Job.unsaved_at)):
            t = self.targets[f"job:{j.id}"] = Target(f"job:{j.id}", job_id=j.id, application_status=apps.get(j.id),
                                                     unsaved=j.unsaved_at is not None, closed=False)
            t.add_name(j.company)
            t.titles |= title_variants(j.title)
            if (u := normal_url(j.posting_url or "")):
                t.urls.add(u)
            if (h := _host(j.posting_url)):
                t.domains.add(h)
        companies = {c.id: c for c in session.execute(select(Company.id, Company.name, Company.domain, Company.website,
                                                                  Company.careers_url))}
        rows = list(session.execute(select(
            DiscoveredJob.id, DiscoveredJob.provider, DiscoveredJob.source_posting_id, DiscoveredJob.company,
            DiscoveredJob.company_id, DiscoveredJob.title, DiscoveredJob.posting_url, DiscoveredJob.application_url,
            DiscoveredJob.canonical_url, DiscoveredJob.requisition_id, DiscoveredJob.saved_job_id,
            DiscoveredJob.duplicate_of_id, DiscoveredJob.closed_at)))
        saved = {r.id: r.saved_job_id for r in rows if r.saved_job_id}
        for r in rows:
            job = r.saved_job_id or saved.get(r.duplicate_of_id)
            key = f"job:{job}" if job and f"job:{job}" in self.targets else f"discovered:{r.duplicate_of_id or r.id}"
            self.discovered_key[r.id] = key
            t = self.targets.get(key)
            if t is None:
                t = self.targets[key] = Target(key, discovered_job_id=r.duplicate_of_id or r.id)
            t.closed = t.closed and r.closed_at is not None
            t.add_name(r.company)
            company = companies.get(r.company_id)
            if company:
                t.add_name(company.name)
                t.domains |= {d for d in (company.domain, _host(company.website), _host(company.careers_url))
                              if d and not _generic(d)}
            t.titles |= title_variants(r.title)
            t.urls |= {u for u in map(normal_url, (r.posting_url or "", r.application_url or "", r.canonical_url or ""))
                       if u}
            if r.provider in ATS_PROVIDERS:
                t.posting_ids.add(r.source_posting_id.lower())
            if (req := normal_req(r.requisition_id)):
                t.requisitions.add(req)
        self.by: dict[str, dict[str, set[str]]] = {k: {} for k in ("url", "pid", "req", "domain", "name", "single")}
        for t in self.targets.values():
            for kind, values in (("url", t.urls), ("pid", t.posting_ids), ("req", t.requisitions),
                                 ("domain", t.domains), ("name", t.names), ("single", t.single)):
                for v in values:
                    self.by[kind].setdefault(v, set()).add(t.key)

    def key_of(self, link: GmailThreadLink) -> str | None:
        if link.job_id:
            return f"job:{link.job_id}"
        return self.discovered_key.get(link.discovered_job_id) if link.discovered_job_id else None


# --- a conversation's evidence ---

@dataclass
class Facts:
    raw: str = ""  # names + subjects, as written (one-word employer names)
    text: str = " "  # normalized: subjects + excerpts (titles)
    named: str = " "  # normalized: names + subjects + excerpts (employer names)
    domains: set[str] = field(default_factory=set)
    people: set[str] = field(default_factory=set)
    urls: set[str] = field(default_factory=set)
    ids: set[str] = field(default_factory=set)


def facts(contents: list[tuple[str, dict[str, Any]]]) -> Facts:
    """From (direction, decrypted content) of every message of a conversation."""
    f, raw, words, names = Facts(), [], [], []
    for direction, c in contents:
        parties = [c.get("from") or {}] if direction == "incoming" else [*(c.get("to") or []), *(c.get("cc") or [])]
        names += [str(p.get("name") or "") for p in parties]
        words += [str(c.get("subject") or ""), str(c.get("excerpt") or "")]
        for p in parties:
            address = str(p.get("address") or "").lower()
            domain = address.rsplit("@", 1)[-1] if "@" in address else ""
            if domain and not _generic(domain):
                f.domains.add(domain)
            if domain and not _generic(domain, SYSTEM_DOMAINS) and not SHARED_MAILBOX.match(address):
                f.people.add(address)  # a person, even at a mail provider; never a shared or system mailbox
        refs = c.get("refs") or {}
        f.urls |= set(refs.get("urls") or [])
        f.ids |= set(refs.get("ids") or [])
    f.raw = "\n".join(names + words[::2])
    f.text, f.named = norm(" \n ".join(words)), norm(" \n ".join(names + words))
    return f


@dataclass
class Evidence:
    codes: set[str] = field(default_factory=set)
    title: int = 0  # words of the longest matching title wording

    def stored(self) -> list[str]:
        return sorted(self.codes | ({"title"} if self.title else set()))


def _posting_ids(url: str) -> set[str]:
    host = url.split("/", 1)[0]
    ids = set(UUID.findall(url))
    if "greenhouse.io" in host or "smartrecruiters.com" in host or "gh_jid=" in url:
        ids |= set(re.findall(r"(?<![\d])\d{6,15}(?![\d])", url))
    if host.endswith("workable.com"):
        ids |= set(re.findall(r"/j/([0-9a-z]{8,12})(?:/|$)", url))
    return ids


def candidates(index: Index, f: Facts, correspondents: dict[str, set[str]]) -> dict[str, Evidence]:
    """`correspondents`: person -> the one target another conversation with them is linked to."""
    ev: dict[str, Evidence] = {}

    def add(keys: set[str] | None, code: str) -> None:
        for k in keys or ():
            ev.setdefault(k, Evidence()).codes.add(code)
    for url in f.urls:
        add(index.by["url"].get(url), "url")
        for pid in _posting_ids(url):
            add(index.by["pid"].get(pid), "url")
    for rid in f.ids:
        add(index.by["req"].get(rid), "requisition")
    for domain in f.domains:
        labels = domain.split(".")
        for i in range(len(labels) - 1):  # mail.acme.com -> mail.acme.com, acme.com
            add(index.by["domain"].get(".".join(labels[i:])), "employer")
    for name, keys in index.by["name"].items():
        if name in f.named:
            add(keys, "employer")
    for name, keys in index.by["single"].items():
        if re.search(rf"(?<!\w)(?:{re.escape(name)}|{re.escape(name.upper())})(?!\w){NOT_ANOTHER_NAME}", f.raw):
            add(keys, "employer")
    for person in f.people:
        add(correspondents.get(person), "correspondent")
    titled = set(ev) | {k for k, t in index.targets.items() if t.job_id}  # title alone: saved jobs and applications
    for k in titled:
        best = max((len(v.split()) for v in index.targets[k].titles if v in f.text), default=0)
        if best:
            ev.setdefault(k, Evidence()).title = best
    return ev


def choose(ev: dict[str, Evidence], index: Index) -> tuple[str | None, list[str]]:
    """(the automatic link, if exactly one target qualifies; else suggestions), most relevant first."""
    def rank(k: str) -> tuple[Any, ...]:
        return index.targets[k].rank

    def has(k: str, code: str) -> bool:
        return code in ev[k].codes
    titled = [k for k in ev if has(k, "employer") and ev[k].title]
    best = max((ev[k].title for k in titled), default=0)
    steps = [  # job-specific evidence only: a known contact (correspondent) with the employer is never enough
        [k for k in ev if has(k, "url")],
        [k for k in ev if has(k, "employer") and has(k, "requisition")],
        [k for k in titled if ev[k].title == best],
    ]
    for keys in steps:
        if len(keys) == 1:
            return keys[0], []
        if keys:
            return None, sorted(keys, key=rank)[:MAX_SUGGESTIONS]
    weak = [k for k in ev if has(k, "requisition") or has(k, "correspondent")]
    employer = [k for k in ev if has(k, "employer") and index.targets[k].job_id]
    if len(employer) <= MAX_SUGGESTIONS:  # the employer alone: its applications and saved jobs, if only a few
        weak += employer
    alone = [k for k in ev if ev[k].title >= 3 and index.targets[k].job_id]
    if len(alone) == 1:  # a distinctive title alone, matching one saved job or application
        weak += alone
    return None, sorted(dict.fromkeys(weak), key=rank)[:MAX_SUGGESTIONS]


# --- running it ---

def _contents(session: Session, sealer: encryption.Sealer, thread_ids: list[Any]) -> dict[Any, list[tuple[str, dict]]]:
    out: dict[Any, list[tuple[str, dict]]] = {t: [] for t in thread_ids}
    for m in session.execute(select(GmailMessage.thread_id, GmailMessage.direction, GmailMessage.gmail_id,
                                    GmailMessage.content).where(GmailMessage.thread_id.in_(thread_ids))
                             .order_by(GmailMessage.internal_date)):
        try:
            out[m.thread_id].append((m.direction, json.loads(sealer.open(m.content, f"message:{m.gmail_id}"))))
        except (encryption.Unreadable, ValueError):
            continue
    return out


def match(session: Session, sealer: encryption.Sealer, now: datetime) -> dict[str, int]:
    """Recomputes the automatic links and suggestions of every conversation (each locked while it changes); manual
    links and rejections stay as the applicant left them. Returns counts by outcome."""
    index = Index(session)
    thread_ids = list(session.scalars(select(GmailThread.id)))
    found = {t: facts(c) for t, c in _contents(session, sealer, thread_ids).items()}
    linked_with: dict[str, dict[str, set[Any]]] = {}  # person -> target -> the conversations linking them
    for link in session.scalars(select(GmailThreadLink).where(GmailThreadLink.status == "linked")):
        # never from a link that itself rested on a correspondent (no chains)
        if (link.source == "manual" or "correspondent" not in link.evidence) and (key := index.key_of(link)):
            for person in found.get(link.thread_id, Facts()).people:
                linked_with.setdefault(person, {}).setdefault(key, set()).add(link.thread_id)
    counts = {"linked_auto": 0, "linked_manual": 0, "suggested": 0, "unmatched": 0}
    for thread_id in thread_ids:
        if session.execute(select(GmailThread.id).where(GmailThread.id == thread_id).with_for_update()).first() is None:
            continue
        rows = list(session.scalars(select(GmailThreadLink).where(GmailThreadLink.thread_id == thread_id)
                                    .execution_options(populate_existing=True)))
        others = {p: {k for k, threads in targets.items() if threads - {thread_id}} for p, targets in linked_with.items()}
        ev = {} if any(r.status == "linked" and r.source == "manual" for r in rows) else \
            candidates(index, found.get(thread_id, Facts()), {p: k for p, k in others.items() if len(k) == 1})
        for r in rows:
            if r.status == "rejected":
                ev.pop(index.key_of(r) or "", None)
        auto, suggestions = choose(ev, index) if ev else (None, [])
        outcome = _store(session, index, thread_id, rows, auto, suggestions, ev)
        counts[outcome] += 1
    session.flush()
    return counts


def _store(session: Session, index: Index, thread_id: Any, rows: list[GmailThreadLink], auto: str | None,
           suggestions: list[str], ev: dict[str, Evidence]) -> str:
    by_key = _resolve(session, index, rows)
    if any(r.status == "linked" and r.source == "manual" for r in by_key.values()):
        for r in by_key.values():
            if r.source == "auto":
                session.delete(r)
        return "linked_manual"
    wanted = [*((k, "suggested") for k in suggestions), *([(auto, "linked")] if auto else [])]
    for key, r in by_key.items():
        if r.source == "auto" and key not in dict(wanted):
            session.delete(r)
    for key, status in wanted:
        if status == "linked":
            session.flush()  # the previous link is gone or a suggestion first: one linked row per conversation
        r = by_key.get(key)
        if r is not None and r.source == "manual":
            continue  # a rejection: never overridden (and already left out of the evidence)
        if r is None:
            t = index.targets[key]
            r = by_key[key] = GmailThreadLink(id=uuid.uuid4(), thread_id=thread_id, job_id=t.job_id,
                                              discovered_job_id=None if t.job_id else t.discovered_job_id, source="auto")
            session.add(r)
        r.status, r.evidence = status, ev[key].stored()
    return "linked_auto" if auto else "suggested" if suggestions else "unmatched"


def _resolve(session: Session, index: Index, rows: list[GmailThreadLink]) -> dict[str, GmailThreadLink]:
    """A conversation's rows by target. A discovered posting saved since becomes its saved job; if that leaves the same
    target twice, the applicant's row (then a link) is kept."""
    by_key: dict[str, GmailThreadLink] = {}
    for r in sorted(rows, key=lambda r: (r.source == "manual", r.status == "linked"), reverse=True):
        key = index.key_of(r)
        if key is None:
            continue
        if key in by_key:
            session.delete(r)
        else:
            by_key[key] = r
    session.flush()
    for key, r in by_key.items():
        if r.job_id is None and key.startswith("job:"):
            r.job_id = index.targets[key].job_id
    return by_key


# --- the applicant's decisions (each locks the conversation; matching locks it too) ---

def _lock(session: Session, thread_id: Any) -> None:
    if session.execute(select(GmailThread.id).where(GmailThread.id == thread_id).with_for_update()).first() is None:
        raise LookupError("No such conversation.")


def _target(session: Session, job_id: uuid.UUID | None, discovered_job_id: uuid.UUID | None) -> tuple[Any, Any]:
    """(job_id, discovered_job_id) of an existing target: a saved posting is its saved job."""
    if job_id is not None:
        if session.get(Job, job_id) is None:
            raise LookupError("No such saved job.")
        return job_id, None
    posting = session.get(DiscoveredJob, discovered_job_id) if discovered_job_id else None
    if posting is None:
        raise LookupError("No such job.")
    root = session.get(DiscoveredJob, posting.duplicate_of_id) if posting.duplicate_of_id else posting
    saved = posting.saved_job_id or root.saved_job_id
    return (saved, None) if saved else (None, root.id)


def _row(session: Session, thread_id: Any, job_id: Any, discovered_job_id: Any) -> GmailThreadLink | None:
    where = GmailThreadLink.job_id == job_id if job_id else (GmailThreadLink.discovered_job_id == discovered_job_id) \
        & GmailThreadLink.job_id.is_(None)
    return session.scalars(select(GmailThreadLink).where(GmailThreadLink.thread_id == thread_id, where)).first()


def link(session: Session, thread_id: Any, *, job_id: uuid.UUID | None = None,
         discovered_job_id: uuid.UUID | None = None) -> None:
    """The applicant links a conversation (replacing any link, automatic or theirs). Never changes an application."""
    _lock(session, thread_id)
    job, posting = _target(session, job_id, discovered_job_id)
    for r in session.scalars(select(GmailThreadLink).where(GmailThreadLink.thread_id == thread_id,
                                                           GmailThreadLink.source == "auto")):
        session.delete(r)  # the applicant decides now; matching leaves this conversation alone from here
    for r in session.scalars(select(GmailThreadLink).where(GmailThreadLink.thread_id == thread_id,
                                                           GmailThreadLink.status == "linked")):
        session.delete(r)
    session.flush()
    r = _row(session, thread_id, job, posting)
    if r is None:
        r = GmailThreadLink(id=uuid.uuid4(), thread_id=thread_id, job_id=job, discovered_job_id=posting)
        session.add(r)
    r.status, r.source, r.evidence = "linked", "manual", []
    session.flush()


def unlink(session: Session, thread_id: Any) -> None:
    """Removes the conversation's link; that target is then never linked or suggested automatically again."""
    _lock(session, thread_id)
    r = session.scalars(select(GmailThreadLink).where(GmailThreadLink.thread_id == thread_id,
                                                      GmailThreadLink.status == "linked")).first()
    if r is not None:
        r.status, r.source = "rejected", "manual"
    session.flush()


def reject(session: Session, thread_id: Any, *, job_id: uuid.UUID | None = None,
           discovered_job_id: uuid.UUID | None = None) -> None:
    """"Not this one": a suggested target is never suggested or linked automatically again for this conversation."""
    _lock(session, thread_id)
    job, posting = _target(session, job_id, discovered_job_id)
    r = _row(session, thread_id, job, posting)
    if r is None:
        r = GmailThreadLink(id=uuid.uuid4(), thread_id=thread_id, job_id=job, discovered_job_id=posting)
        session.add(r)
    elif r.status == "linked":
        raise ValueError("That job is linked; unlink it instead.")
    r.status, r.source = "rejected", "manual"
    session.flush()


def save_lead(session: Session, thread_id: Any, data: JobCreate) -> uuid.UUID:
    """Saves a job lead from the conversation (e.g. recruiter outreach) and links them. Never creates an application."""
    _lock(session, thread_id)
    values = data.model_dump()
    if data.posting_url is not None:
        values["posting_url"] = str(data.posting_url)
    job = Job(id=uuid.uuid4(), **values)
    session.add(job)
    session.flush()
    link(session, thread_id, job_id=job.id)
    return job.id


# --- reading ---

def describe(session: Session, links: list[GmailThreadLink]) -> dict[Any, dict[str, Any]]:
    """What each link points to (by link id): kind, company, title and the ids to open it."""
    job_ids = {r.job_id for r in links if r.job_id}
    postings = {d.id: d for d in session.scalars(select(DiscoveredJob).where(
        DiscoveredJob.id.in_({r.discovered_job_id for r in links if r.discovered_job_id and not r.job_id})))}
    job_ids |= {d.saved_job_id for d in postings.values() if d.saved_job_id}
    jobs = {j.id: j for j in session.scalars(select(Job).where(Job.id.in_(job_ids)))}
    apps = {a.job_id: a for a in session.scalars(select(Application).where(Application.job_id.in_(job_ids)))}
    out: dict[Any, dict[str, Any]] = {}
    for r in links:
        posting = postings.get(r.discovered_job_id) if not r.job_id else None
        job = jobs.get(r.job_id or (posting.saved_job_id if posting else None))
        if job is not None:
            app = apps.get(job.id)
            kind = "saved_job" if app is None else "preparing_application" if app.status == "preparing" \
                else "submitted_application"
            out[r.id] = {"kind": kind, "company": job.company, "title": job.title, "job_id": str(job.id),
                         "discovered_job_id": None, "application_id": str(app.id) if app else None,
                         "application_status": app.status if app else None, "closed": False}
        elif posting is not None:
            out[r.id] = {"kind": "discovered_job", "company": posting.company, "title": posting.title, "job_id": None,
                         "discovered_job_id": str(posting.id), "application_id": None, "application_status": None,
                         "closed": posting.closed_at is not None}
    return out


def summaries(session: Session, thread_ids: list[Any]) -> dict[Any, dict[str, Any]]:
    """Per conversation: its link, suggestions and rejected targets, for display."""
    rows = list(session.scalars(select(GmailThreadLink).where(GmailThreadLink.thread_id.in_(thread_ids))
                                .order_by(GmailThreadLink.created_at)))
    targets = describe(session, rows)
    out: dict[Any, dict[str, Any]] = {t: {"link": None, "suggestions": [], "rejected": []} for t in thread_ids}
    for r in rows:
        if r.id not in targets:
            continue
        item = {"target": targets[r.id], "source": r.source, "evidence": list(r.evidence)}
        if r.status == "linked":
            out[r.thread_id]["link"] = item
        else:
            out[r.thread_id]["suggestions" if r.status == "suggested" else "rejected"].append(item)
    return out


def threads_for_job(session: Session, job_id: Any) -> list[Any]:
    """Conversations linked to, or suggested for, a saved job (and so its application)."""
    return list(session.scalars(select(GmailThreadLink.thread_id).distinct().where(
        GmailThreadLink.job_id == job_id, GmailThreadLink.status.in_(("linked", "suggested")))))


def counts(session: Session) -> dict[str, int]:
    linked = dict(session.execute(select(GmailThreadLink.source, func.count()).where(GmailThreadLink.status == "linked")
                                  .group_by(GmailThreadLink.source)).all())
    suggested = session.scalar(select(func.count(func.distinct(GmailThreadLink.thread_id))).where(
        GmailThreadLink.status == "suggested")) or 0
    total = session.scalar(select(func.count()).select_from(GmailThread)) or 0
    done = linked.get("auto", 0) + linked.get("manual", 0)
    return {"linked_auto": linked.get("auto", 0), "linked_manual": linked.get("manual", 0), "suggested": suggested,
            "unmatched": max(0, total - done - suggested)}


def search(session: Session, q: str, limit: int) -> list[dict[str, Any]]:
    """Targets the applicant can link to: applications and saved jobs (all, or matching `q`), and open discovered
    postings matching `q` (company or title)."""
    pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" if q else None
    jobs = select(Job).outerjoin(Application, Application.job_id == Job.id).where(
        or_(Job.unsaved_at.is_(None), Application.id.is_not(None))).order_by(Job.created_at.desc()).limit(limit)
    if pattern:
        jobs = jobs.where(or_(Job.company.ilike(pattern, escape="\\"), Job.title.ilike(pattern, escape="\\")))
    # unsaved link objects, only to reuse `describe` (never added to the session)
    links = [GmailThreadLink(id=uuid.uuid4(), job_id=j.id) for j in session.scalars(jobs)]
    if pattern and len(q) >= 2:
        postings = select(DiscoveredJob.id).where(
            DiscoveredJob.closed_at.is_(None), DiscoveredJob.duplicate_of_id.is_(None),
            DiscoveredJob.saved_job_id.is_(None),
            or_(DiscoveredJob.company.ilike(pattern, escape="\\"), DiscoveredJob.title.ilike(pattern, escape="\\")),
        ).order_by(DiscoveredJob.posted_at.desc().nulls_last()).limit(limit)
        links += [GmailThreadLink(id=uuid.uuid4(), discovered_job_id=d) for d in session.scalars(postings)]
    targets = describe(session, links)
    return [targets[r.id] for r in links if r.id in targets][:limit * 2]
