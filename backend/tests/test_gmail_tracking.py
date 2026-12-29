"""Gmail classification and tracking rules (Phase 3) on fictional messages: what counts as the sender's own text,
categories and their traps, requests (reply vs task), explicit deadlines and interview times, conversation states."""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.services import gmail_tracking as t

RECEIVED = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)


def classify(body: str, subject: str = "", *, sender: str = "jane@talentpartners.example", relevance: str = "content",
             calendar: str | None = None, received: datetime = RECEIVED) -> t.Classification:
    content = {"from": {"name": "Jane", "address": sender}, "to": [], "cc": [], "subject": subject, "body": body,
               "calendar": calendar}
    return t.classify(content, "incoming", received, relevance)


# --- the sender's own text ---

def test_quoted_replies_signatures_footers_and_marketing_are_not_the_message() -> None:
    body = ("Thanks, that works for me.\n\nOn Mon, Dec 14, 2026 at 9:00 AM Acme Talent <talent@acme.example>\nwrote:\n"
            "> Please complete the HackerRank assessment by December 28.\n> Best, Acme")
    assert t.new_text(body) == "Thanks, that works for me."
    outlook = "Sounds good.\n\nFrom: Acme Talent\nSent: Monday\nTo: Me\nSubject: Assessment\nPlease complete the test."
    assert t.new_text(outlook) == "Sounds good."
    signed = ("Hi Alex,\n\nThanks!\nCould you share your availability for a phone screen next week?\n\nBest regards,\n"
              "Jane Doe\nTechnical Recruiter | Please send resumes to jobs@talentpartners.example\n555-0100")
    assert t.new_text(signed) == "Hi Alex,\n\nThanks!\nCould you share your availability for a phone screen next week?"
    dashed = "Your application is in.\n-- \nPlease complete our survey by December 30."
    assert t.new_text(dashed) == "Your application is in."
    footer = ("Thank you for applying to Acme.\nWe will review your application shortly.\nPlease do not reply to this "
              "email.\nComplete your profile by December 30 to get more matches.\nUnsubscribe | Privacy Policy")
    assert t.new_text(footer) == "Thank you for applying to Acme.\nWe will review your application shortly."
    marketing = "Your application was sent to Example Labs.\nThe team will review it.\n\nJobs you may be interested in\nQA Lead - apply by Dec 30"
    assert t.new_text(marketing) == "Your application was sent to Example Labs.\nThe team will review it."


def test_quoted_text_and_footers_never_create_action_items() -> None:
    quoted = classify("Thanks, that works for me.\n\nOn Mon, Dec 14, 2026, Acme <talent@acme.example> wrote:\n"
                      "> Please complete the HackerRank assessment by December 28.", "Re: Next steps")
    assert quoted.category is None and quoted.action is None and quoted.deadline_on is None
    footer = classify("Thank you for applying to Acme.\nWe received your application.\n\nPlease do not reply to this "
                      "email.\nPlease complete our candidate survey by December 30.", "Application received")
    assert footer.category == "confirmation" and footer.action is None and footer.deadline_text is None
    signature = classify("Great speaking with you today, I'll share feedback soon.\n\nBest,\nJane\nRecruiter | "
                         "Please send your resume to jobs@talentpartners.example", "Today")
    assert signature.action is None


# --- categories ---

@pytest.mark.parametrize("subject, body, category, action", [
    ("Offer", "We are pleased to offer you the position of QA Engineer. Your offer letter is attached.", "offer", "task"),
    ("Benefits", "We offer competitive benefits and a remote-friendly culture.", None, None),
    ("Your application", "Thank you for applying. Unfortunately, we have decided to move forward with other candidates.",
     "rejection", None),
    ("Update", "After careful review we will not be moving forward with your application.", "rejection", None),
    ("Re: Tuesday", "Unfortunately I'm not available on Tuesday. Could we do Wednesday at 3pm instead?", "interview",
     "reply"),
    ("Coding challenge", "Please complete the HackerRank assessment using the link below.", "assessment", "task"),
    ("Karat", "We'd like to schedule your Karat interview. Please share your availability.", "interview", "reply"),
    ("Take-home", "Here is the take-home exercise for the next stage.", "assessment", "task"),
    ("Interview invitation", "We would like to invite you to a phone screen with our team.", "interview", "reply"),
    ("Book a time", "Please book a time for your interview here: https://calendly.com/acme/interview", "interview", "task"),
    ("Senior SDET role", "Hi, I came across your profile and have a contract role you may like. Are you open to new "
     "opportunities?", "outreach", "reply"),
    ("Documents", "Please complete the background check form and send a copy of your work authorization.", "request", "task"),
    ("Application received", "Thank you for your application to Acme. We have received your application.", "confirmation",
     None),
    ("Checking in", "Just following up on our conversation last week.", "follow_up", None),
    ("Checking in", "Following up on our chat: do you have any questions about the role?", "follow_up", "reply"),
    ("Hello", "Hope you're well.", None, None),
    # conditions and descriptions of later steps aren't signals
    ("Application received", "Thank you for applying. If your background matches, we will invite you to an interview.",
     "confirmation", None),
    ("Application received", "We received your application. If we decide not to move forward with your application, "
     "we'll let you know.", "confirmation", None),
    ("Application received", "Thank you for applying. You will be asked to complete a coding assessment later.",
     "confirmation", None),
    ("Senior SDET role", "Hi, I have a contract role you may like. Are you open to new opportunities? Any offer of "
     "employment is made by our client directly.", "outreach", "reply"),
    ("Note", "This email does not constitute an offer of employment.", None, None),
    ("Hello", "Our recruiting team will guide you through every step of the hiring process, from your first call to an "
     "offer of employment.", None, None),
    ("Offer", "We are happy to extend you an offer. Our team will send the written offer today.", "offer", "task"),
    ("Hello", "As a member you will get resume reviews and coaching through our hiring process to help you land a "
     "position and an offer of employment.", None, None),
    ("Offer", "We would like to extend you an offer for the QA Engineer position.", "offer", "task"),
    ("Next steps", "Offer of employment is contingent upon a background check. Please complete the attached form.",
     "request", "task"),
    ("Next steps", "If you haven't already, please complete the HackerRank assessment.", "assessment", "task"),
    ("Update", "Unfortunately, we will not be moving forward with your application.", "rejection", None),
    ("Documents", "We will need you to complete the background check form.", "request", "task"),
])
def test_categories_and_requests(subject: str, body: str, category: str | None, action: str | None) -> None:
    r = classify(body, subject)
    assert (r.category, r.action) == (category, action)


def test_automated_senders_get_tasks_not_replies() -> None:
    r = classify("We'd love to invite you to an interview. Please let us know your availability.\n"
                 "This mailbox is not monitored.", "Interview", sender="no-reply@ats.example", relevance="recruiting_system")
    assert (r.category, r.action) == ("interview", "task")


# --- deadlines ---

@pytest.mark.parametrize("sentence, expected, relative, has_text", [
    ("Please complete the assessment by December 28.", date(2026, 12, 28), False, True),
    ("Please complete the assessment by January 5.", date(2027, 1, 5), False, True),  # the next one after the message
    ("Please submit the form no later than Dec 30, 2026.", date(2026, 12, 30), False, True),
    ("The assessment link expires on 2027-01-04.", date(2027, 1, 4), False, True),
    ("Please complete the assessment within 48 hours.", date(2026, 12, 22), True, True),
    ("Your assessment link expires in 7 days.", date(2026, 12, 27), True, True),
    ("Please complete the assessment by Friday.", None, False, True),
    ("Please complete the assessment by 03/06.", None, False, True),
    ("Please complete the assessment within 3 business days.", None, False, True),
    ("Please complete the assessment. We'll get back to you within 5 days.", None, False, False),
    ("Please complete the assessment when you can.", None, False, False),
    ("Please complete the assessment by clicking the link below by December 28.", date(2026, 12, 28), False, True),
])
def test_deadlines_are_only_what_is_written(sentence: str, expected: date | None, relative: bool, has_text: bool) -> None:
    r = classify(sentence, "Assessment")
    assert r.action == "task"
    assert (r.deadline_on, r.deadline_relative, r.deadline_text is not None) == (expected, relative, has_text)


def test_no_deadline_without_a_request() -> None:
    r = classify("Thank you for applying. Applications close by December 30.", "Application received")
    assert r.action is None and r.deadline_on is None and r.deadline_text is None


# --- interviews ---

def test_a_confirmed_interview_time_needs_date_time_and_zone() -> None:
    r = classify("Your interview is scheduled for Tuesday, December 29 at 2:00 PM ET with the QA team.", "Interview confirmed")
    assert r.category == "interview" and r.action is None
    assert r.interview_at == datetime(2026, 12, 29, 14, 0, tzinfo=ZoneInfo("America/New_York"))
    assert r.interview_on == date(2026, 12, 29) and "December 29" in r.interview_text
    dateonly = classify("Your interview has been confirmed for December 29. Please confirm you can attend.", "Interview")
    assert dateonly.interview_at is None and dateonly.interview_on == date(2026, 12, 29) and dateonly.action == "reply"
    proposal = classify("Are you available for an interview on December 29 at 2:00 PM ET?", "Interview")
    assert proposal.interview_on is None and proposal.action == "reply"  # a proposal is a question, not an interview


def test_calendar_invitations() -> None:
    utc = "BEGIN:VCALENDAR\nMETHOD:REQUEST\nBEGIN:VEVENT\nDTSTART:20261229T190000Z\nSUMMARY:Interview\nEND:VEVENT\nEND:VCALENDAR"
    r = classify("Looking forward to it.", "Invitation: Interview", calendar=utc)
    assert r.category == "interview" and r.interview_at == datetime(2026, 12, 29, 19, 0, tzinfo=timezone.utc)
    zoned = utc.replace("DTSTART:20261229T190000Z", "DTSTART;TZID=America/Chicago:20261229T130000")
    assert classify("", "Invitation", calendar=zoned).interview_at == datetime(2026, 12, 29, 13, 0,
                                                                              tzinfo=ZoneInfo("America/Chicago"))
    cancelled = utc.replace("METHOD:REQUEST", "METHOD:CANCEL")
    c = classify("", "Cancelled: Interview", calendar=cancelled)
    assert c.interview_on is None and "interview.cancelled" in c.signals


def test_minimized_content_keeps_no_body() -> None:
    r = classify("Please complete the assessment by December 28.\n\n" + "More text. " * 200, "Assessment")
    kept = t.minimize({"from": {"address": "a@b.example"}, "to": [], "cc": [], "subject": "Assessment",
                       "body": "x" * 9000, "calendar": "BEGIN:VCALENDAR", "snippet": "s"}, r)
    assert set(kept) == {"from", "to", "cc", "subject", "excerpt", "deadline_text", "interview_text"}
    assert len(kept["excerpt"]) <= t.EXCERPT_CHARS and kept["deadline_text"].startswith("Please complete")


# --- conversations ---

@dataclass
class Msg:
    direction: str
    at: int  # hours after RECEIVED
    category: str | None = None
    action: str | None = None
    relevance: str = "content"
    deadline_on: date | None = None
    deadline_relative: bool = False
    interview_at: datetime | None = None
    interview_on: date | None = None
    signals: list[str] = field(default_factory=list)
    id: Any = None
    manual_category: str | None = None
    manual_action: str | None = None

    @property
    def internal_date(self) -> datetime:
        return RECEIVED + timedelta(hours=self.at)


def thread(*messages: Msg, decision: str | None = None, decided: int | None = None, now: int = 100) -> t.ThreadResult:
    for i, m in enumerate(messages):
        m.id = i
        if m.category and not m.signals:
            m.signals = [f"{m.category}.x"]
    return t.thread_state(list(messages), decision, None if decided is None else RECEIVED + timedelta(hours=decided),
                          RECEIVED + timedelta(hours=now))


def test_replies_and_who_acts_next() -> None:
    outreach = Msg("incoming", 0, "outreach", "reply")
    assert thread(outreach).state == "needs_action"
    r = thread(Msg("incoming", 0, "outreach", "reply"), Msg("outgoing", 2))
    assert r.state == "waiting_for_employer" and r.effective == {0: "outreach", 1: "reply"}
    r = thread(Msg("incoming", 0, "outreach", "reply"), Msg("outgoing", 2), Msg("incoming", 3), Msg("outgoing", 4),
               Msg("outgoing", 9))
    assert r.effective == {0: "outreach", 1: "reply", 2: "follow_up", 3: "reply", 4: "follow_up"}
    assert r.state == "waiting_for_employer"
    assert thread(Msg("outgoing", 0)).state == "waiting_for_employer"  # the applicant wrote first


def test_replying_does_not_complete_a_task() -> None:
    assessment = Msg("incoming", 0, "assessment", "task", deadline_on=date(2026, 12, 28))
    r = thread(assessment)
    assert (r.state, r.deadline_on, r.action_message_id) == ("needs_action", date(2026, 12, 28), 0)
    r = thread(Msg("incoming", 0, "assessment", "task", deadline_on=date(2026, 12, 28)), Msg("outgoing", 1),
               Msg("incoming", 2, None))  # "Thanks!" from the recruiter
    assert r.state == "reply_sent" and r.deadline_on == date(2026, 12, 28)
    r = thread(Msg("incoming", 0, "request", "task"), Msg("outgoing", 1))
    assert r.state == "reply_sent"
    r = thread(Msg("incoming", 0, "interview", "reply"), Msg("outgoing", 1))
    assert r.state == "waiting_for_employer"  # scheduling: a reply answers it


def test_upcoming_interviews_rejections_and_uncertain() -> None:
    at = RECEIVED + timedelta(hours=50)
    r = thread(Msg("incoming", 0, "interview", interview_at=at), now=10)
    assert r.state == "upcoming" and r.interview_at == at and r.event_message_id == 0
    assert thread(Msg("incoming", 0, "interview", interview_at=at), now=60).state == "informational"  # it has passed
    cancelled = Msg("incoming", 5, None, signals=["interview.cancelled"])
    assert thread(Msg("incoming", 0, "interview", interview_at=at), cancelled, now=10).state != "upcoming"
    r = thread(Msg("incoming", 0, "assessment", "task"), Msg("incoming", 5, "rejection"))
    assert (r.state, r.category, r.deadline_on) == ("informational", "rejection", None)
    assert thread(Msg("incoming", 0, "confirmation")).state == "informational"
    r = thread(Msg("incoming", 0, None, relevance="recruiting_system"))
    assert (r.state, r.category) == ("uncertain", "uncertain")
    r = thread(Msg("incoming", 0, None, relevance="known_correspondent"))  # unrecognized, whoever sent it
    assert (r.state, r.category) == ("uncertain", "uncertain")
    r = thread(Msg("incoming", 0, None, relevance="employer"), Msg("incoming", 5, None))
    assert (r.state, r.category) == ("uncertain", "uncertain")
    r = thread(Msg("incoming", 0, None, relevance="employer"), Msg("outgoing", 2), Msg("incoming", 5, None))
    assert (r.state, r.category) == ("informational", "follow_up")  # the applicant has answered: they know what it is
    # an answer is due only when one was asked for: replying to something that asked nothing isn't waiting
    assert thread(Msg("incoming", 0, None), Msg("outgoing", 2)).state == "informational"
    assert thread(Msg("incoming", 0, None), Msg("outgoing", 2, signals=["sent.question"])).state == "waiting_for_employer"


def test_decisions_hold_until_a_newer_incoming_message() -> None:
    r = thread(Msg("incoming", 0, "assessment", "task"), decision="handled", decided=5)
    assert r.state == "handled" and r.deadline_on is None
    r = thread(Msg("incoming", 0, "assessment", "task"), Msg("incoming", 9, "interview", "reply"), decision="handled",
               decided=5)
    assert r.state == "needs_action"  # a newer message reopens it
    assert thread(Msg("incoming", 0, None, relevance="thread"), decision="dismissed", decided=1).state == "dismissed"
    assert thread(Msg("incoming", 0, "outreach", "reply"), Msg("outgoing", 9), decision="handled", decided=5).state \
        == "handled"  # the applicant's own later message doesn't reopen it


def test_corrections_feed_the_conversation_state() -> None:
    r = thread(Msg("incoming", 0, None, manual_category="assessment", manual_action="task"))
    assert (r.state, r.category, r.effective) == ("needs_action", "assessment", {0: "assessment"})
    r = thread(Msg("incoming", 0, "assessment", "task"), Msg("incoming", 5, "confirmation", manual_category="rejection"))
    assert (r.state, r.category) == ("informational", "rejection")  # a corrected rejection voids the request
    r = thread(Msg("incoming", 0, "outreach", "reply", manual_category="confirmation"))
    assert r.state == "informational"  # corrected to need nothing
    assert thread(Msg("incoming", 0, "confirmation"), decision="waiting_for_employer", decided=1).state == \
        "waiting_for_employer"


# --- completed assessments, generic interview wording, advertising (Dashboard email) ---

@pytest.mark.parametrize("subject, body", [
    ("We received your completed coding assessment", "Hi Alex, Acme Robotics has received your completed assessment. If you "
     "have questions, please contact support."),
    ("Assessment update", "You have successfully completed the Acme Robotics coding challenge."),
    ("Assessment update", "You’ve completed the technical assessment. Our team will review it."),
    ("Assessment Completed", "No further action is needed."),
    ("Thank you", "Thank you for completing our online assessment. Please take our feedback survey."),
    ("Update", "Your assessment has been submitted. We will let you know about next steps."),
])
def test_a_completion_confirmation_asks_for_nothing(subject: str, body: str) -> None:
    r = classify(body, subject, sender="no-reply@tests.example", relevance="recruiting_system")
    assert (r.category, r.action, r.deadline_on) == ("assessment", None, None)
    assert any(s.startswith("completed.") for s in r.signals)


@pytest.mark.parametrize("body", [
    "Please complete the coding assessment. Once you have completed the assessment, we will review it.",
    "Reminder: you have not completed your assessment. Please complete the assessment by December 28.",
    "Please make sure you have completed the online assessment by December 28.",
    "We received your first assessment. Please complete the second assessment by December 28.",
    "Have you received your assessment link? Please complete the coding test using it.",
])
def test_open_assessments_are_not_completed(body: str) -> None:
    r = classify(body, "Assessment")
    assert (r.category, r.action) == ("assessment", "task")


def test_a_completion_with_an_interview_request_is_the_interview() -> None:
    r = classify("Thank you for completing the coding assessment. We would like to invite you to an interview. Please "
                 "share your availability.", "Next steps")
    assert (r.category, r.action) == ("interview", "reply") and "completed.thanks" in r.signals


@pytest.mark.parametrize("body", [
    "Your application was submitted. Next step: schedule an interview and prepare for the first round.",
    "Your application has been submitted to Acme Robotics. Schedule your interview prep session: get tips for the technical "
    "interview.",
    "We received your application. Some employers let you schedule an interview right away.",
])
def test_promotional_interview_wording_in_a_confirmation_is_no_invitation(body: str) -> None:
    r = classify(body, "Application submitted", sender="apply@jobboard.example", relevance="job_board")
    assert (r.category, r.action) == ("confirmation", None)
    assert not any(s.startswith("interview.") for s in r.signals)


@pytest.mark.parametrize("body, relevance", [
    ("We received your application and would like to invite you to an interview.", "job_board"),
    ("We received your application. Are you available for a phone interview this week?", "content"),
    ("Your application was received. Please schedule your interview using this page.", "recruiting_system"),
    ("Your application was received. Your interview is scheduled for December 29 at 2:00 PM ET.", "job_board"),
])
def test_genuine_invitations_next_to_a_confirmation_still_count(body: str, relevance: str) -> None:
    r = classify(body, "Your application", relevance=relevance)
    assert r.category == "interview" and (r.action or r.interview_at)


def test_automated_advertising_is_not_recruiter_outreach() -> None:
    ad = classify("New opportunity at Acme Robotics! Are you interested in a new role?", "A new role", sender="no-reply@board.example")
    assert (ad.category, ad.action) == ("outreach", None) and "marketing.automated" in ad.signals
    person = classify("I came across your profile and have a new role. Are you interested in a new role?", "A role",
                      sender="no-reply@board.example")
    assert (person.category, person.action) == ("outreach", "task")
    digest = classify("Acme is hiring. 25 new jobs for engineers. See all.", "This week", sender="jobs@board.example")
    assert digest.category is None and digest.signals == ["marketing.digest"]
    assert thread(Msg("incoming", 0, None, signals=["marketing.digest"])).state == "informational"
    assert classify("Acme is hiring. 25 new jobs for engineers.", "Hi", sender="sam@staffing.example").signals == []


def test_the_applicants_own_message_says_whether_an_answer_is_due() -> None:
    def sent(body: str) -> list[str]:
        return t.classify({"subject": "Re: Role", "body": body}, "outgoing", RECEIVED).signals
    assert sent("Thanks, got it.") == []
    assert sent("Thanks! When would the team like to talk?") == ["sent.question"]
    assert sent("Thank you, but I'm no longer interested.") == ["sent.decline"]
    asked = Msg("incoming", 0, "outreach", "reply")
    assert thread(asked, Msg("outgoing", 1, signals=["sent.decline"])).state == "informational"
    assert thread(Msg("incoming", 0, "rejection"), Msg("outgoing", 1)).state == "informational"
    assert thread(Msg("incoming", 0, "interview", "reply"), Msg("outgoing", 1), Msg("incoming", 2, None)).state == \
        "informational"  # they answered: no longer waiting


def test_answers_filed_under_another_conversation_count_as_replies_only() -> None:
    messages = [Msg("incoming", 0, "interview", "reply", signals=["interview.x"], id=0)]
    now = RECEIVED + timedelta(hours=50)
    assert t.thread_state(messages, None, None, now, [Msg("outgoing", 1, id="o")]).state == "waiting_for_employer"
    r = t.thread_state(messages, None, None, now, [Msg("outgoing", 1, id="o"), Msg("incoming", 2, "request", "task", id="i")])
    assert (r.state, r.action_message_id, set(r.effective)) == ("informational", None, {0})


def test_stored_excerpts_are_classified_again_without_losing_what_the_full_text_gave() -> None:
    before = Msg("incoming", 0, "request", "task", signals=["request.form"], deadline_on=date(2026, 12, 28))
    kept = {"from": {"address": "talent@acme.example"}, "subject": "Next steps", "excerpt": "Hello Alex, thanks for your time.",
            "deadline_text": "Return the form by December 28."}
    r = t.classify(kept, "incoming", RECEIVED, "content", previous=before)
    assert (r.category, r.action, r.deadline_on, r.deadline_text) == \
        ("request", "task", date(2026, 12, 28), "Return the form by December 28.")
    # what the current rules refuse in the text that is there doesn't stay; the confirmation was outside the excerpt
    before = Msg("incoming", 0, "interview", "reply", signals=["confirmation.received", "interview.schedule"])
    kept = {"from": {"address": "apply@board.example"}, "subject": "Acme Robotics",
            "excerpt": "Next step: schedule https://click.board.example/x?y=1 your interview"}
    r = t.classify(kept, "incoming", RECEIVED, "job_board", previous=before)
    assert (r.category, r.action, r.signals) == ("confirmation", None, ["confirmation.received"])
    assert "http" not in r.excerpt


def test_display_excerpts_drop_links_greetings_and_boilerplate() -> None:
    raw = ("Coding assessment Hi Alex, Acme Robotics received your assessment. View it (https://click.mail.example/ls/"
           "click?upn=abc123) [image: Logo] ======  \u200b\u200b Thanks for your time. You are receiving this email because "
           "you applied. Unsubscribe here.")
    shown = t.display_excerpt(raw, "Coding assessment")
    assert shown == "Acme Robotics received your assessment. View it Thanks for your time."
    assert t.display_excerpt("Unsubscribe here.") == "Unsubscribe here."  # never emptied
    assert t.display_excerpt(None) is None
