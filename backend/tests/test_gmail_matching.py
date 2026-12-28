"""Gmail Phase 4: matching conversations to applications, saved jobs and discovered jobs (fictional employers, postings
and messages; no Gmail or AI involved): evidence, the automatic-link rules, manual decisions, saved postings,
retention, job leads, corrections and the API."""
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.api.gmail import account_for
from app.config import GmailSettings
from app.main import app
from app.models import Application, Company, DiscoveredJob, GmailMessage, GmailThread, GmailThreadLink, Job
from app.services import encryption, gmail_matching, gmail_tracking
from app.services.gmail_account import GmailAccount

KEY = bytes(range(32))
NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)


@pytest.fixture
def sealer() -> encryption.Sealer:
    return encryption.Sealer(KEY, "careerops gmail data v1")


class World:
    def __init__(self, session: Session, sealer: encryption.Sealer) -> None:
        self.s, self.sealer, self.n = session, sealer, 0

    def company(self, name: str, domain: str | None = None) -> Company:
        c = Company(id=uuid.uuid4(), name=name, domain=domain, origin="manual", verification_status="verified")
        self.s.add(c)
        self.s.flush()
        return c

    def job(self, company: str, title: str, *, status: str | None = None, url: str | None = None) -> Job:
        j = Job(id=uuid.uuid4(), company=company, title=title, posting_url=url)
        self.s.add(j)
        self.s.flush()
        if status == "preparing":
            self.s.add(Application(id=uuid.uuid4(), job_id=j.id, status="preparing", preparation_started_at=NOW))
        elif status:
            self.s.add(Application(id=uuid.uuid4(), job_id=j.id, status=status, applied_date=date(2026, 12, 1)))
        self.s.flush()
        return j

    def posting(self, company: Company, title: str, *, pid: str | None = None, provider: str = "greenhouse",
                url: str | None = None, req: str | None = None, saved: Job | None = None) -> DiscoveredJob:
        self.n += 1
        pid = pid or str(7_000_000 + self.n)
        d = DiscoveredJob(id=uuid.uuid4(), provider=provider, source_posting_id=pid, company=company.name,
                          company_id=company.id, title=title, filter_result="match", requisition_id=req,
                          posting_url=url or f"https://boards.greenhouse.io/{company.name.lower()}/jobs/{pid}",
                          saved_job_id=saved.id if saved else None)
        self.s.add(d)
        self.s.flush()
        return d

    def conversation(self, *messages: dict[str, Any], last: datetime = NOW, state: str = "needs_action") -> GmailThread:
        t = GmailThread(id=uuid.uuid4(), gmail_thread_id=f"t{uuid.uuid4().hex[:8]}", first_message_at=last,
                        last_message_at=last, message_count=len(messages), action_state=state)
        self.s.add(t)
        self.s.flush()
        for i, m in enumerate(messages):
            gid = f"m{uuid.uuid4().hex[:10]}"
            content = {"from": m.get("from", {"name": "", "address": ""}), "to": m.get("to", []), "cc": [],
                       "subject": m.get("subject", ""), "excerpt": m.get("excerpt", ""), "deadline_text": None,
                       "interview_text": None, "refs": m.get("refs", {"urls": [], "ids": []})}
            self.s.add(GmailMessage(id=uuid.uuid4(), gmail_id=gid, thread_id=t.id, internal_date=last - timedelta(hours=9 - i),
                                    direction=m.get("direction", "incoming"), relevance="content",
                                    content=self.sealer.seal(json.dumps(content).encode(), f"message:{gid}")))
        self.s.flush()
        return t

    def match(self) -> dict[str, int]:
        return gmail_matching.match(self.s, self.sealer, NOW)

    def links(self, t: GmailThread) -> dict[str, list[tuple[Any, Any, list[str]]]]:
        out: dict[str, list[tuple[Any, Any, list[str]]]] = {"linked": [], "suggested": [], "rejected": []}
        for r in self.s.scalars(select(GmailThreadLink).where(GmailThreadLink.thread_id == t.id)):
            out[r.status].append((r.job_id or r.discovered_job_id, r.source, sorted(r.evidence)))
        return out


@pytest.fixture
def world(db_session: Session, sealer: encryption.Sealer) -> World:
    return World(db_session, sealer)


def person(address: str, name: str = "") -> dict[str, str]:
    return {"name": name, "address": address}


# --- what a message keeps ---

def test_references_keep_posting_links_and_stated_requisition_ids_only() -> None:
    refs = gmail_matching.references({
        "subject": "Your application (Req #TBH#4410)",
        "body": "Job ID: R-12345. See https://jobs.lever.co/acme/1b4e28ba-2fa1-11d2-883f-0016d3cca427?lever-source=mail and "
                "https://acme.example/careers?gh_jid=7000123&utm_source=x. Job id: the next step. "
                "https://acme.example/unsubscribe?u=1 https://click.mailer.example/ls/click?upn=abc "
                "https://acme.example/about",
        "links": ["https://careers.acme.example/jobs/42?token=SECRET", "https://boards.greenhouse.io/acme/jobs/7000124"]})
    assert refs["urls"] == ["boards.greenhouse.io/acme/jobs/7000124",
                            "jobs.lever.co/acme/1b4e28ba-2fa1-11d2-883f-0016d3cca427",
                            "acme.example/careers?gh_jid=7000123"]
    assert refs["ids"] == ["TBH4410", "R12345"]


# --- automatic links: strong evidence only ---

def test_a_posting_url_links_automatically(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    posting = world.posting(acme, "QA Automation Engineer", pid="7000500")
    t = world.conversation({"from": person("no-reply@greenhouse-mail.io", "Hiring Team"), "subject": "Thanks!",
                            "refs": {"urls": ["boards.greenhouse.io/other-slug/jobs/7000500"], "ids": []}})
    assert world.match()["linked_auto"] == 1
    assert world.links(t)["linked"] == [(posting.id, "auto", ["url"])]


def test_the_employer_and_the_title_link_an_application(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    job = world.job("Acme Robotics", "Senior QA Engineer", status="applied")
    world.posting(acme, "Senior QA Engineer", saved=job)
    world.posting(acme, "Data Engineer")
    t = world.conversation({"from": person("jane.doe@mail.acme.example", "Jane Doe"),
                            "subject": "Your application for Sr. QA Engineer"})
    world.match()
    assert world.links(t)["linked"] == [(job.id, "auto", ["employer", "title"])]
    item = gmail_matching.summaries(world.s, [t.id])[t.id]["link"]
    assert item["target"]["kind"] == "submitted_application" and item["target"]["application_id"]


def test_a_domain_or_a_title_alone_is_only_a_suggestion(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    job = world.job("Acme Robotics", "Senior QA Engineer", status="applied")
    world.posting(acme, "Senior QA Engineer", saved=job)
    world.job("Beta Health", "Senior QA Automation Engineer")
    for _ in range(5):
        world.posting(acme, "Platform Engineer")
    domain_only = world.conversation({"from": person("jane.doe@acme.example"), "subject": "Thanks for applying"})
    title_only = world.conversation({"from": person("sam@staffing.example"),
                                     "subject": "Senior QA Automation Engineer - contract"})
    generic = world.conversation({"from": person("lee@staffing.example"), "subject": "Platform Engineer role"})
    world.match()
    assert world.links(domain_only) == {"linked": [], "suggested": [(job.id, "auto", ["employer"])], "rejected": []}
    assert [s[2] for s in world.links(title_only)["suggested"]] == [["title"]]
    assert world.links(title_only)["linked"] == [] and world.links(generic)["suggested"] == []


def test_ambiguous_titles_are_suggestions_and_the_longest_title_wins(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    payments = world.posting(acme, "Software Engineer, Payments")
    platform = world.posting(acme, "Software Engineer, Platform")
    vague = world.conversation({"from": person("recruiting@acme.example"), "subject": "Software Engineer interview"})
    exact = world.conversation({"from": person("recruiting@acme.example"),
                                "subject": "Interview: Software Engineer, Payments"})
    world.match()
    assert {s[0] for s in world.links(vague)["suggested"]} == {payments.id, platform.id}
    assert world.links(vague)["linked"] == []
    assert world.links(exact)["linked"] == [(payments.id, "auto", ["employer", "title"])]


def test_a_requisition_id_needs_the_employer(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    posting = world.posting(acme, "QA Lead", req="R-12345")
    named = world.conversation({"from": person("acme@myworkday.com", "Acme Robotics Recruiting"),
                                "subject": "Application received", "refs": {"urls": [], "ids": ["R12345"]}})
    unnamed = world.conversation({"from": person("no-reply@myworkday.com", "Workday"), "subject": "Application received",
                                  "refs": {"urls": [], "ids": ["R12345"]}})
    world.match()
    assert world.links(named)["linked"] == [(posting.id, "auto", ["employer", "requisition"])]
    assert world.links(unnamed) == {"linked": [], "suggested": [(posting.id, "auto", ["requisition"])], "rejected": []}


def test_one_word_employer_names_count_only_as_written(world: World) -> None:
    ramp = world.company("Ramp", None)
    world.posting(ramp, "Senior QA Engineer")
    lower = world.conversation({"from": person("a@b.example"), "subject": "ramp up: Senior QA Engineer role"})
    excerpt = world.conversation({"from": person("a@b.example"), "subject": "Senior QA Engineer role",
                                  "excerpt": "Ramp up quickly."})
    named = world.conversation({"from": person("a@b.example", "Ramp Talent"), "subject": "Senior QA Engineer role"})
    other = world.conversation({"from": person("a@b.example", "Ramp Labs"), "subject": "Senior QA Engineer role"})
    world.match()
    assert world.links(lower)["linked"] == world.links(excerpt)["linked"] == []
    assert world.links(named)["linked"][0][2] == ["employer", "title"]
    assert world.links(other)["linked"] == []  # "Ramp Labs" is another employer


def test_a_known_contact_alone_is_only_a_suggestion(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    job = world.job("Acme Robotics", "Senior QA Engineer", status="interviewing")
    world.posting(acme, "Senior QA Engineer", saved=job)  # saved from discovery: the employer's registry domain
    world.job("Acme Robotics", "Data Engineer", status="preparing")
    first = world.conversation({"from": person("jane.doe@acme.example"), "subject": "Hello"})
    gmail_matching.link(world.s, first.id, job_id=job.id)
    later = world.conversation({"from": person("jane.doe@acme.example"), "subject": "Quick question"})
    titled = world.conversation({"from": person("jane.doe@acme.example"), "subject": "Senior QA Engineer: next steps"})
    shared = world.conversation({"from": person("talent@acme.example"), "subject": "Quick question"})
    world.match()
    assert world.links(later) == {"linked": [], "suggested": [(job.id, "auto", ["correspondent", "employer"])],
                                  "rejected": []}  # the contact and the employer, but nothing about the job
    assert world.links(titled)["linked"] == [(job.id, "auto", ["correspondent", "employer", "title"])]
    assert all(e == ["employer"] for _, _, e in world.links(shared)["suggested"])  # a shared mailbox isn't a person
    assert world.links(first)["linked"] == [(job.id, "manual", [])]


# --- the applicant's decisions ---

def test_manual_links_unlinks_and_rejections_survive_matching(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    posting = world.posting(acme, "QA Automation Engineer")
    other = world.job("Beta Health", "QA Lead", status="applied")
    t = world.conversation({"from": person("x@acme.example"), "subject": "QA Automation Engineer next steps"})
    world.match()
    assert world.links(t)["linked"] == [(posting.id, "auto", ["employer", "title"])]
    gmail_matching.unlink(world.s, t.id)
    world.match()
    assert world.links(t) == {"linked": [], "suggested": [], "rejected": [(posting.id, "manual", ["employer", "title"])]}
    gmail_matching.link(world.s, t.id, job_id=other.id)  # a correction
    world.match()
    assert world.links(t)["linked"] == [(other.id, "manual", [])]
    u = world.conversation({"from": person("y@acme.example"), "subject": "Thanks for applying"})
    acme_job = world.job("Acme Robotics", "Support Engineer", status="applied")
    world.posting(acme, "Support Engineer", saved=acme_job)
    world.match()
    assert world.links(u)["suggested"] == [(acme_job.id, "auto", ["employer"])]
    gmail_matching.reject(world.s, u.id, job_id=acme_job.id)
    world.match()
    assert world.links(u) == {"linked": [], "suggested": [], "rejected": [(acme_job.id, "manual", ["employer"])]}
    gmail_matching.link(world.s, u.id, job_id=acme_job.id)  # linking undoes a rejection
    assert world.links(u)["linked"] == [(acme_job.id, "manual", [])] and world.links(u)["rejected"] == []


def test_a_saved_posting_moves_its_links_to_the_saved_job_and_application(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    posting = world.posting(acme, "QA Automation Engineer", pid="7000777")
    t = world.conversation({"from": person("x@acme.example"), "subject": "Hi",
                            "refs": {"urls": ["boards.greenhouse.io/acme/jobs/7000777"], "ids": []}})
    world.match()
    job = world.job("Acme Robotics", "QA Automation Engineer", status="preparing")
    posting.saved_job_id, posting.review_status = job.id, "saved"
    world.s.flush()
    world.match()
    rows = list(world.s.scalars(select(GmailThreadLink).where(GmailThreadLink.thread_id == t.id)))
    assert [(r.status, r.job_id) for r in rows] == [("linked", job.id)]
    assert gmail_matching.summaries(world.s, [t.id])[t.id]["link"]["target"]["kind"] == "preparing_application"


def test_linked_conversations_are_kept_by_retention(world: World) -> None:
    job = world.job("Acme Robotics", "QA Lead", status="rejected")
    old = NOW - timedelta(days=200)
    linked = world.conversation({"subject": "Update"}, last=old, state="informational")
    unlinked = world.conversation({"subject": "Update"}, last=old, state="informational")
    gmail_matching.link(world.s, linked.id, job_id=job.id)
    assert gmail_tracking.purge(world.s, NOW, 90) == 1
    left = set(world.s.scalars(select(GmailThread.id)))
    assert linked.id in left and unlinked.id not in left


def test_matching_never_changes_applications_jobs_or_postings(world: World) -> None:
    acme = world.company("Acme Robotics", "acme.example")
    job = world.job("Acme Robotics", "Senior QA Engineer", status="applied")
    world.posting(acme, "Senior QA Engineer", saved=job)
    world.conversation({"from": person("jane@acme.example"), "subject": "Offer: Senior QA Engineer"})

    def snapshot() -> list[Any]:
        return [world.s.execute(text(f"select md5(string_agg(row(t.*)::text, ',' order by id)) from {table} t")).scalar()
                for table in ("applications", "jobs", "discovered_jobs", "companies")]
    before = snapshot()
    world.match()
    world.match()
    assert snapshot() == before


# --- API ---

@pytest.fixture
def api(client: TestClient, tmp_path: Any) -> TestClient:
    account = GmailAccount(GmailSettings(client_id="c", client_secret="s",
                                         encryption_key="AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
                                         state_dir=str(tmp_path / "gmail"), callback_port=8001), clock=lambda: 0.0)
    app.dependency_overrides[account_for] = lambda: account
    return client


def test_api_links_leads_and_corrections(api: TestClient, db_session: Session) -> None:
    w = World(db_session, encryption.Sealer(KEY, "careerops gmail data v1"))
    acme = w.company("Acme Robotics", "acme.example")
    job = w.job("Acme Robotics", "QA Lead", status="applied")
    posting = w.posting(acme, "SDET II")
    outreach = w.conversation({"from": person("sam@staffing.example", "Sam"), "subject": "Contract SDET role",
                               "excerpt": "Are you open to a contract role?"},
                              {"direction": "outgoing", "to": [person("sam@staffing.example")], "subject": "Re: role"})
    db_session.commit()
    detail = api.get(f"/api/gmail/conversations/{outreach.id}").json()
    assert [m["direction"] for m in detail["messages"]] == ["incoming", "outgoing"]  # distinct messages kept
    assert detail["replied_at"] == detail["messages"][1]["internal_date"]  # the applicant's latest message
    assert detail["link"] is None and detail["suggestions"] == []
    assert api.get(f"/api/gmail/conversations/{uuid.uuid4()}").status_code == 404

    targets = api.get("/api/gmail/link-targets", params={"q": "SDET"}).json()
    assert [(t["kind"], t["discovered_job_id"]) for t in targets] == [("discovered_job", str(posting.id))]
    assert {t["kind"] for t in api.get("/api/gmail/link-targets").json()} == {"submitted_application"}
    body = api.put(f"/api/gmail/conversations/{outreach.id}/link", json={"discovered_job_id": str(posting.id)}).json()
    assert body["link"]["target"]["title"] == "SDET II" and body["link"]["source"] == "manual"
    assert api.put(f"/api/gmail/conversations/{outreach.id}/link", json={}).status_code == 422
    assert api.put(f"/api/gmail/conversations/{outreach.id}/link",
                   json={"job_id": str(uuid.uuid4())}).status_code == 404
    assert api.delete(f"/api/gmail/conversations/{outreach.id}/link").json()["rejected"][0]["target"]["title"] == "SDET II"

    apps = db_session.scalar(select(func.count()).select_from(Application))
    lead = api.post(f"/api/gmail/conversations/{outreach.id}/lead",
                    json={"company": "Gamma Labs (via Sam)", "title": "Contract SDET"})
    assert lead.status_code == 201 and lead.json()["link"]["target"]["kind"] == "saved_job"
    assert db_session.get(Job, uuid.UUID(lead.json()["job_id"])).title == "Contract SDET"
    assert db_session.scalar(select(func.count()).select_from(Application)) == apps  # never an application

    incoming = detail["messages"][0]["id"]
    assert api.post(f"/api/gmail/messages/{incoming}/classification",
                    json={"category": "assessment", "action": "task"}).json() == {"ok": True}
    after = api.get(f"/api/gmail/conversations/{outreach.id}").json()
    assert (after["state"], after["category"]) == ("reply_sent", "assessment")  # replied, but a task stays open
    assert after["messages"][0]["corrected"] and after["messages"][0]["category"] == "assessment"
    assert api.post(f"/api/gmail/messages/{detail['messages'][1]['id']}/classification",
                    json={"category": "offer"}).status_code == 422  # the applicant's own messages aren't classified
    assert api.post(f"/api/gmail/conversations/{outreach.id}/state", json={"state": "waiting_for_employer"}).json() == \
        {"state": "waiting_for_employer"}
    assert api.post(f"/api/gmail/conversations/{outreach.id}/state", json={"state": "upcoming"}).status_code == 422
    api.post(f"/api/gmail/messages/{incoming}/classification", json={"category": None})
    assert api.get(f"/api/gmail/conversations/{outreach.id}").json()["messages"][0]["corrected"] is False
    assert api.get("/api/gmail").json()["tracking"]["links"] == \
        {"linked_auto": 0, "linked_manual": 1, "suggested": 0, "unmatched": 0}
    assert db_session.get(Application, db_session.scalar(select(Application.id).where(
        Application.job_id == job.id))).status == "applied"


def test_api_lists_an_applications_conversations_and_finds_others(api: TestClient, db_session: Session) -> None:
    w = World(db_session, encryption.Sealer(KEY, "careerops gmail data v1"))
    acme = w.company("Acme Robotics", "acme.example")
    job = w.job("Acme Robotics", "QA Lead", status="applied")
    w.posting(acme, "QA Lead", saved=job)
    linked = w.conversation({"from": person("x@acme.example"), "subject": "QA Lead: next steps"})
    suggested = w.conversation({"from": person("y@acme.example"), "subject": "Thanks for applying"})
    other = w.conversation({"from": person("sam@staffing.example", "Sam Staffing"), "subject": "Contract role"})
    w.match()
    db_session.commit()
    ids = {c["id"] for c in api.get("/api/gmail/conversations", params={"job_id": str(job.id)}).json()}
    assert ids == {str(linked.id), str(suggested.id)}
    assert [c["id"] for c in api.get("/api/gmail/conversations", params={"q": "sam staff"}).json()] == [str(other.id)]
    assert api.get("/api/gmail/conversations", params={"q": "nothing like this"}).json() == []

