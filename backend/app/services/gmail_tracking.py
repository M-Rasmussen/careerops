"""Gmail classification and communication tracking (Phase 3): fixed rules, no AI, email text treated as data only.

Per message (`classify`): only what the sender actually wrote counts (`new_text`: quoted replies, forwarded and
original messages, signatures, automated footers and marketing blocks are removed first), so quoted mail or a footer
never creates an action item. It gives:
- a category (offer, rejection, assessment, interview, outreach, request, confirmation, follow_up; none = uncertain);
- what the message asks of the applicant (`action`): 'reply' (a reply answers it: outreach, scheduling, a question)
  or 'task' (a reply doesn't complete it: an assessment, a form or documents, an offer, booking through a link);
- an explicitly stated deadline, kept verbatim: a date only when unambiguous (month name and day, ISO), "within 48
  hours" computed from the message date and labelled so; weekdays, "end of week" and numeric dates stay text only;
- a confirmed interview time (calendar invitation, or "your interview is scheduled for <date> at <time> <zone>"):
  proposed times are a request, not an interview.

Per conversation (`thread_state`), from the messages' readable classification only:
- needs_action: the latest request has no reply from the applicant after it;
- reply_sent: the applicant replied, but the request is a task (the assessment or form is still open until marked
  handled: replying is not completing it);
- waiting_for_employer: the applicant replied to a request a reply answers, or wrote last;
- upcoming: a confirmed future interview and nothing to do;
- informational: confirmations, rejections, updates; uncertain: nothing recognisable (kept for manual review);
- handled / dismissed: only the applicant sets them; a newer incoming message reopens the conversation.
A rejection voids earlier requests. Completion, outcomes and undated deadlines are never inferred.
Corrections (Phase 4): the applicant may correct a received message's category and request (`correct_message`, kept
across reclassification; the conversation follows from it) and set a conversation's state (`decide`; it holds until a
newer incoming message, like handled / dismissed).

Stored content is minimized (`minimize`): names and addresses, subject, an excerpt of the new text (500 characters)
and the verbatim deadline / interview wording. The body, the calendar text and Gmail's snippet are not kept.

Retention (`purge`): unlinked conversations that are informational or dismissed are deleted when their latest message
is older than GMAIL_RETENTION_DAYS (90; never under 31, so a deleted message can't be imported again); uncertain and
open conversations, and conversations linked to a job or application, are never deleted automatically."""
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, aliased

from app.models import GMAIL_DECISIONS, GMAIL_MANUAL_CATEGORIES, GmailMessage, GmailThread, GmailThreadLink
from app.services import encryption, gmail_content

RULE_VERSION = 3  # 2: posting references kept; 3: completed assessments, promotional interview wording, replies
EXCERPT_CHARS = 500
EVIDENCE_CHARS = 240

CATEGORIES = ("offer", "interview", "assessment", "request", "rejection", "confirmation", "outreach", "follow_up",
              "reply", "uncertain")
STATES = ("needs_action", "reply_sent", "waiting_for_employer", "upcoming", "informational", "uncertain", "handled",
          "dismissed")
DECISIONS = ("handled", "dismissed")
OPEN_STATES = ("needs_action", "reply_sent", "upcoming", "uncertain")
DECISIONS, MANUAL_CATEGORIES = GMAIL_DECISIONS, GMAIL_MANUAL_CATEGORIES  # what the applicant may set

_M = re.I | re.M

# --- the text the sender wrote ---

QUOTE = re.compile(
    r"^[ \t]*On\b[^\n]{0,300}(?:\n[^\n]{0,200})?\bwrote:[ \t]*$"
    r"|^[ \t]*-{2,}[ \t]*(?:Original|Forwarded) Message[ \t]*-{2,}"
    r"|^[ \t]*-{5,}[ \t]*Forwarded message[ \t]*-{5,}"
    r"|^[ \t]*_{10,}[ \t]*$"
    r"|^[ \t]*From:[^\n]+\n(?:[^\n]*\n){0,2}?[ \t]*(?:Sent|Date):", _M)
SIGNATURE = re.compile(r"^[ \t]*--[ \t]*$|^[ \t]*Sent from my \w+", _M)
SIGNOFF = re.compile(r"^[ \t]*(?:(?:best|kind|warm|warmest|many)[ \t]+)?(?:regards|wishes|thanks|thank you|cheers|"
                     r"sincerely|best|respectfully|all the best|talk soon)[ \t]*[,.!]?[ \t]*$", re.I)
FOOTER = re.compile(
    r"unsubscribe|privacy (?:policy|notice|statement)|terms of (?:use|service)"
    r"|you(?:'re| are)? receiv(?:ing|ed) this (?:e-?mail|message|notification)"
    r"|this (?:e-?mail|message) (?:was|is being|has been) sent"
    r"|view (?:this (?:e-?mail|message) )?in (?:your |a )?browser"
    r"|manage (?:your )?(?:e-?mail |notification |communication )?(?:preferences|settings|subscriptions)"
    r"|©|\(c\) ?\d{4}|all rights reserved"
    r"|confidentiality notice|intended (?:only )?for the (?:use of the )?(?:individual|addressee|named recipient|intended recipient)"
    r"|if you (?:are not|have received this)\b"
    r"|equal (?:employment )?opportunity employer|\bEEO\b"
    r"|(?:please )?do not reply to this|(?:inbox|mailbox|address) is not monitored"
    r"|powered by (?:greenhouse|lever|workday|ashby|icims|smartrecruiters|jobvite|workable)", re.I)
MARKETING = re.compile(r"jobs? you may (?:be interested in|like)|similar jobs|recommended (?:jobs|for you)|"
                       r"more jobs (?:like|for)|download (?:the|our) app|get the app|follow us on|"
                       r"join our talent (?:community|network)", re.I)
AUTOMATED = re.compile(r"do not reply|don't reply|not monitored|no-?reply@|automated (?:message|e-?mail)", re.I)


def new_text(body: str) -> str:
    """The part of a message its sender wrote: without quoted earlier mail, signatures, footers or marketing."""
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    quoted = QUOTE.search(text)
    if quoted:
        text = text[:quoted.start()]
    lines = [line for line in text.split("\n") if not line.lstrip().startswith(">")]
    for i, line in enumerate(lines):
        if SIGNATURE.match(line):
            lines = lines[:i]
            break
    kept: list[str] = []
    seen = 0
    for line in lines:
        if line.strip() and (FOOTER.search(line) or MARKETING.search(line)):
            if seen >= 2:
                break  # an automated footer or marketing block: nothing after it is the message
            continue  # a stray footer line at the top
        seen += bool(line.strip())
        kept.append(line)
    filled = [i for i, line in enumerate(kept) if line.strip()]
    for k in range(len(filled) - 1, 0, -1):  # the last sign-off with only a short signature after it
        if SIGNOFF.match(kept[filled[k]]) and len(filled) - k - 1 <= 12:
            kept = kept[:filled[k]]
            break
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in kept)).strip()


URL = re.compile(r"(?:https?://|www\.)[^\s<>()\[\]\"]+", re.I)
NOISE = re.compile(r"\[(?:image|cid|logo|inline)[^\]\n]*\]|[\u00ad\u034f\u200b-\u200f\u2060\ufeff]|[-_=*~•·|#]{3,}"
                   r"|<\s*>|\(\s*\)|\[\s*\]", re.I)
GREETING = re.compile(r"^(?:hi|hello|hey|dear)\b[^,.!?:\n]{0,40}[,!:]\s+", re.I)


def clean(text: str) -> str:
    """The words of an excerpt: without link addresses, image placeholders, rulers and repeated whitespace."""
    return " ".join(NOISE.sub(" ", URL.sub(" ", text)).split()).replace(" .", ".").replace(" ,", ",")


def display_excerpt(text: str | None, subject: str | None = None) -> str | None:
    """An excerpt for a card: cleaned, without a greeting, a repeated subject or boilerplate sentences."""
    words = clean(text or "")
    if subject and words.casefold().startswith(subject.casefold()):
        words = words[len(subject):].lstrip(" -:|.")
    words = GREETING.sub("", words)
    kept = " ".join(s for s in _sentences(words) if not (FOOTER.search(s) or MARKETING.search(s)))
    return kept or words or None


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


# --- categories ---

def _r(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.I)


PLATFORMS = _r(r"\b(?:hackerrank|codesignal|codility|coderpad|hirevue|testgorilla|codingame|devskiller|byteboard|"
               r"woven|criteria corp|pymetrics|harver|vervoe|imocha|mettl|qualified\.io|karat)\b")
ASSESS_WORDS = _r(r"\b(?:assessment|test|challenge|exercise|evaluation|questionnaire)\b")
_TEST = r"\b(?:assessment|test|challenge|exercise|evaluation)s?\b"
# (rule id, pattern, weak): a weak rule decides only when no strong rule of any category matched
RULES: dict[str, list[tuple[str, re.Pattern[str], bool]]] = {
    "offer": [
        ("offer.pleased", _r(r"\b(?:pleased|happy|delighted|excited|thrilled) to (?:offer you|extend (?:you )?(?:an|a|the) "
                             r"(?:\w+ )?offer)\b"), False),
        ("offer.letter", _r(r"\b(?:offer letter|formal offer|offer of employment|verbal offer|written offer|employment offer)\b"),
         False),
        ("offer.extend", _r(r"\bextend(?:ing)? (?:you )?(?:an|a|the) (?:\w+ )?offer\b"), False),
    ],
    "rejection": [
        ("rejection.other_candidates", _r(r"\b(?:move|moving|proceed|proceeding|go|going) forward with (?:other|another) "
                                          r"(?:candidates?|applicants?)\b|\bpursue other candidates\b|\b(?:other|another) "
                                          r"candidates? (?:whose|who|that) (?:more closely|better|closely)\b"), False),
        ("rejection.not_moving", _r(r"\b(?:not|won't|will not|unable to|decided not to|chosen not to) (?:be )?(?:moving|move|"
                                    r"proceed(?:ing)?|progress(?:ing)?|advanc(?:e|ing))(?: forward)? with (?:your "
                                    r"(?:application|candidacy)|you)\b|\bnot (?:be )?moving forward\b|\bdecided not to "
                                    r"(?:proceed|move forward|pursue)\b"), False),
        ("rejection.closed", _r(r"\b(?:position|role|requisition) has (?:now )?been filled\b|\bno longer (?:being )?"
                                r"considered\b|\bno longer under consideration\b|\b(?:were|was|have been|has been) not "
                                r"selected\b|\bnot been selected\b|\bunable to offer you\b"), False),
        ("rejection.unfortunately", _r(r"\bunfortunately\b[^.]{0,150}\b(?:your (?:application|candidacy|profile)|other "
                                       r"candidates?|(?:move|moving) forward|proceed|filled|selected|not (?:be )?(?:a|the "
                                       r"right) (?:fit|match))"), False),
    ],
    "assessment": [
        ("assessment.platform", PLATFORMS, False),  # only with an assessment word (a Karat interview is an interview)
        ("assessment.phrase", _r(r"\b(?:online|technical|coding|skills?|cognitive|personality|pre-?employment|video) "
                                 r"(?:assessment|test|challenge|exercise|evaluation)\b|\btake[- ]home\b|\bcoding "
                                 r"(?:challenge|exercise|test)\b|\bcomplete (?:the|an|your|this) (?:(?:second|next|following|"
                                 r"remaining|final) )?(?:assessment|test|"
                                 r"challenge|exercise)\b|\bassessment (?:link|invitation|invite)\b"), False),
    ],
    "interview": [
        ("interview.invite", _r(r"\b(?:invite|invitation|like|love|want) (?:you )?to (?:an? )?(?:\w+ )?(?:interview|phone "
                                r"screen)\b|\binterview (?:invitation|invite|request)\b"), False),
        ("interview.schedule", _r(r"\b(?:schedule|book|set up|arrange|coordinate)\b[^.]{0,40}\b(?:interview|phone screen)\b"),
         False),
        ("interview.confirmed", _r(r"\b(?:interview|phone screen|call)\b[^.]{0,60}\b(?:is|has been) (?:scheduled|confirmed|"
                                   r"booked|set)\b|\b(?:scheduled|confirmed|booked)\b[^.]{0,40}\b(?:interview|phone "
                                   r"screen)\b"), False),
        ("interview.round", _r(r"\bphone screen(?:ing)?\b|\b(?:first|second|third|final|next|technical|onsite|on-site) "
                               r"(?:round|interview)\b"), False),
        ("interview.call", _r(r"\b(?:invite|schedule|book|set up|arrange|hop on)\b[^.]{0,30}\b(?:call|chat|conversation|"
                              r"meeting)\b"), True),
        ("interview.availability", _r(r"\b(?:your|share|send|provide|let me know (?:your|of your)) availability\b|\bwhat "
                                      r"(?:times?|days?) (?:work|are you available)\b|\bare you available\b|\bcould we "
                                      r"(?:do|move|meet)\b|\b(?:does|would) (?:\w+ ){0,3}work for you\b|\breschedul\w*"),
         True),
        ("interview.link", _r(r"\b(?:calendly\.com|goodtime\.io|calendar\.app\.google|cal\.com|scheduling link|"
                              r"self-schedul\w*)"), True),
    ],
    "outreach": [
        ("outreach.profile", _r(r"\b(?:came across|found|reviewed|saw|viewed|impressed (?:by|with)) your (?:profile|"
                                r"resume|résumé|background|experience|linkedin)\b"), False),
        ("outreach.opportunity", _r(r"\b(?:I have|we have|I(?:'m| am) (?:working on|hiring for|recruiting for)|reaching "
                                    r"out (?:to you )?(?:about|regarding|with))\b[^.]{0,60}\b(?:opportunit(?:y|ies)|"
                                    r"opening|position|role|requirement)\b|\b(?:an?|new|exciting|great) (?:job |career |"
                                    r"contract )?opportunit(?:y|ies) (?:at|with|for)\b"), False),
        ("outreach.interest", _r(r"\b(?:are you|would you be|if you(?:'re| are)) (?:open to|interested in|looking for)\b"
                                 r"[^.]{0,60}\b(?:role|position|opportunit\w*|opening|new|contract|job)\b|\binterested in "
                                 r"(?:exploring|learning more|discussing|hearing)\b"), False),
        ("outreach.recruiter", _r(r"\b(?:I(?:'m| am) a|as a) (?:\w+ )?(?:recruiter|talent acquisition|sourcer|headhunter)\b|"
                                  r"\b(?:C2C|corp[- ]to[- ]corp)\b"), False),
    ],
    "request": [
        ("request.provide", _r(r"\b(?:please|kindly|could you|can you|would you|we need you to|we(?:'ll| will) need you to)\b"
                               r"[^.?]{0,40}\b(?:provide|send|share|submit|upload|complete|fill out|fill in|sign|return|"
                               r"forward|update)\b"), False),
        ("request.form", _r(r"\b(?:complete|fill out|fill in|submit|sign)\b[^.]{0,30}\b(?:form|questionnaire|paperwork|"
                            r"documents?|consent|authori[sz]ation)\b|\bdocusign\b"), False),
        ("request.checks", _r(r"\bbackground (?:check|screening)\b|\bwork authori[sz]ation\b|\bright to work\b|\bI-9\b|"
                              r"\bdrug (?:test|screen)\b|\b(?:salary|rate|compensation) expectations?\b|\bdesired "
                              r"(?:salary|compensation|rate)\b"), False),
    ],
    "completed": [  # an assessment the employer has: shown as an assessment that asks for nothing
        ("completed.received", _r(r"\breceived your (?:completed |submitted |finished )?(?:\w+[ -]){0,3}?" + _TEST +
                                  r"(?!\s+(?:invitation|invite|link|request|e-?mail|instructions))"), False),
        ("completed.done", _r(r"\byou(?:'ve| have)?(?: now| just| successfully)* (?:completed|submitted|finished) "
                              r"(?:\w+(?:'s)?[ -]){0,4}?" + _TEST), False),
        ("completed.status", _r(_TEST + r"(?: \w+){0,2}? (?:has been|was) (?:successfully )?(?:completed|submitted|"
                                r"received)\b|" + _TEST + r" is (?:now )?complete\b|\bassessment (?:complete|completed|"
                                r"submitted|received)\b(?! (?:by|before|within|in|on)\b)"), False),
        ("completed.thanks", _r(r"\bthank(?:s| you) for (?:completing|submitting|taking(?! the time)|finishing) "
                                r"(?:\w+(?:'s)?[ -]){0,4}?" + _TEST), False),
    ],
    "confirmation": [
        ("confirmation.received", _r(r"\b(?:we(?:'ve| have)|has been|have been|was) (?:successfully )?(?:received|"
                                     r"submitted)\b[^.]{0,40}\bapplication\b|\bapplication\b[^.]{0,40}\b(?:has been|was|is) "
                                     r"(?:successfully )?(?:received|submitted|complete)\b|\bapplication (?:received|"
                                     r"submitted|confirmation)\b"), False),
        ("confirmation.thanks", _r(r"\bthank(?:s| you) for (?:applying|your application|your interest in|submitting your "
                                   r"application)\b"), False),
        ("confirmation.applied", _r(r"\byou(?:'ve| have) (?:successfully )?applied\b|\byour application was sent\b"), False),
    ],
    "follow_up": [
        ("follow_up.checking", _r(r"\b(?:following up|follow up on|checking in|touching base|circling back)\b|\b(?:status|"
                                  r"update) (?:on|regarding|about) (?:your|the) (?:application|candidacy|interview|"
                                  r"process)\b"), False),
    ],
}
ORDER = ("offer", "rejection", "assessment", "interview", "outreach", "request", "completed", "confirmation", "follow_up")
# A signal inside a condition or a description of what may happen later isn't one: "If selected, we will invite you to
# an interview", "You will be asked to complete an assessment", "Any offer of employment is contingent on…". Read on
# the sentence up to the match ("If you haven't already, please complete…" is still a request).
CONDITION = _r(r"\b(?:if\b(?!\s+(?:you\s+)?(?:haven'?t|have not|not)\b)|should (?:you|we)\b|in the event\b|whether\b|"
               r"unless\b|in case\b)")
LATER = _r(r"\b(?:we|our(?: \w+){1,2}|the (?:team|recruiter|hiring manager)|someone|they)\b[^.]{0,40}\b(?:will|'ll|may|"
           r"might)\b|\byou(?:'ll| will| may| might) (?:be|receive|hear)\b")
NOT_AN_OFFER = _r(r"\b(?:any|no|not|never|constitut\w*|contingent|conditional\w*|subject to)\b")  # the whole sentence
OFFER_LATER = _r(r"\b(?:will|may|might|could|can)\b|'ll\b|\bwould\b(?! (?:like|love)\b)")  # "you will get … an offer"
NOT_DONE = _r(r"\b(?:once|after|when|until|before|as soon as|not|never|yet to)\b|n't\b|\bplease\b(?! (?:note|be "
              r"advised|know)\b)|\byou (?:should|must|need|may|might)\b")
GUARDED = {"offer": (CONDITION, LATER, OFFER_LATER), "rejection": (CONDITION,), "assessment": (CONDITION, LATER),
           "interview": (CONDITION, LATER), "request": (CONDITION, LATER), "completed": (CONDITION, LATER, NOT_DONE)}


# "Please complete the second assessment" next to "we received your first one": still a task
REMAINING = _r(r"\b(?:please|must|need to|required to|asked to|invite you to)\b[^.!?\n]{0,60}\b(?:complete|take|finish|"
               r"start|begin)\b[^.!?\n]{0,40}" + _TEST + r"|\b(?:second|next|another|additional|remaining) (?:\w+ ){0,2}"
               + _TEST)
NEGATED = _r(r"\b(?:if|not|unable|already)\b|n't\b")
# Advice and advertising about interviews, never an invitation (a confirmed date still is)
PROMO = _r(r"\btips?\b|\bhow to\b|\bpractice (?:interview|question|test)|\bmock\b|\bstand out\b|\bget (?:noticed|hired|"
           r"ready)\b|\bland (?:an?|more|your)\b|\bmore interviews\b|\bincrease your\b|\bboost\b|\bprepare for (?:an?|"
           r"your|the|any|upcoming|future) (?:\w+ )?interviews?\b|\b(?:some|many|most) (?:employers|companies)\b|"
           r"\bemployers (?:may|might|can|often|who|that)\b|\bwith employers\b")
# In an application confirmation, only a sentence that invites the applicant counts: not "Next step: schedule an interview"
DIRECT = _r(r"\b(?:we|I|they|(?:the|our) (?:\w+ ){0,2}(?:employer|team|manager|recruiter)|employer)\b[^.!?\n]{0,60}\b(?:like|"
            r"love|want|invit\w+|pleased|excited|happy)\b|\byou(?:'ve| have) been invited\b|\byou(?:'re| are) invited\b|"
            r"\binterview (?:invitation|invite|request)\b|\bare you available\b|\byour availability\b|\bwhat (?:times?|"
            r"days?)\b")
PLEASE = _r(r"\bplease\b|\bkindly\b")


def _bounds(text: str, m: re.Match[str]) -> tuple[int, int]:
    start = max(text.rfind(c, 0, m.start()) for c in ".!?\n") + 1
    return start, min((i for i in (text.find(c, m.end()) for c in ".!?\n") if i >= 0), default=len(text))


def _advertised(text: str, m: re.Match[str], rule_id: str, applied: bool, board: bool) -> bool:
    """Interview wording that invites nobody: advice, or generic next steps in an application confirmation."""
    if rule_id == "interview.confirmed":
        return False
    sentence = text[slice(*_bounds(text, m))]
    return bool(PROMO.search(sentence)) or applied and not (
        DIRECT.search(sentence) or not board and PLEASE.search(sentence))


def _hypothetical(text: str, m: re.Match[str], category: str) -> bool:
    start, end = _bounds(text, m)
    if any(p.search(text, start, m.start()) for p in GUARDED.get(category, ())):
        return True
    if category == "offer":
        return bool(NOT_AN_OFFER.search(text, start, end))
    return False
INTERVIEW_ASKS = {"interview.invite", "interview.schedule", "interview.call", "interview.availability", "interview.link"}
ASKS_REPLY = _r(r"\blet (?:me|us) know\b|\bplease (?:reply|respond|confirm|advise|get back)\b|\bget back to (?:me|us)\b")
YOU = _r(r"\b(?:you|your)\b")


DECLINES = _r(r"\b(?:not|no longer) (?:be )?(?:interested|looking|pursuing|moving forward)\b|\b(?:I'll|I will|I'd like to|"
              r"I must|have to) (?:pass|decline|withdraw)\b|\baccepted (?:another|a different) (?:offer|position|role)\b")
FIRST_PERSON = re.compile(r"\b(?:I|[Mm]y)\b")
BULK_SENDER = _r(r"^(?:no-?reply|do-?not-?reply|notifications?|jobs?|careers?|alerts?|news\w*|info|team|hello|talent|"
                 r"recruit\w*|updates?|marketing)\b")


def _asks_reply(text: str) -> bool:
    return bool(ASKS_REPLY.search(text)) or any(s.endswith("?") and YOU.search(s) for s in _sentences(text))


# --- dates ---

MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_MONTH = (r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
DATES = [
    re.compile(r"\b(?:(?:mon|tue|tues|wed|wednes|thu|thur|thurs|fri|sat|satur|sun)(?:day)?\.?,?\s+)?" + _MONTH +
               r"\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<year>20\d{2}))?", re.I),
    re.compile(r"\b(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH + r"\b\.?(?:,?\s+(?P<year>20\d{2}))?", re.I),
    re.compile(r"\b(?P<year>20\d{2})-(?P<month>\d{2})-(?P<day>\d{2})\b"),
]
VAGUE = re.compile(r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|today|tonight|end of (?:the )?"
                   r"(?:day|week|month)|eod|eow|this week|next week|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b", re.I)
TIME = re.compile(r"\b(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)(?![a-z])", re.I)
ZONE = re.compile(r"\b(?P<tz>E[SD]?T|C[SD]?T|M[SD]?T|P[SD]?T|UTC|GMT)\b|\b(?P<name>Eastern|Central|Mountain|Pacific)\b")
ZONES = {"E": "America/New_York", "C": "America/Chicago", "M": "America/Denver", "P": "America/Los_Angeles"}
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10, "fourteen": 14,
           "twenty-four": 24, "forty-eight": 48, "seventy-two": 72}
CUE = _r(r"\b(?:no later than|by|before|due(?: date)?(?: by| on| is)?|deadline(?: is| of)?|expire[sd]?(?: on| at)?)\b:?")
RELATIVE = _r(r"\b(?:within|in(?: the next)?)\s+(?P<n>\d{1,3}|" + "|".join(NUMBERS) + r")\s+(?P<business>business\s+|"
              r"working\s+)?(?P<unit>hours?|days?)\b")
PROMISE = _r(r"\b(?:we|our team|the team|someone|they|the hiring manager)\b[^.]{0,30}\b(?:will|'ll|aim to|hope to|expect "
             r"to)\b|\bget back to you\b|\bhear (?:back )?from us\b|\breach out to you\b")
FOR_YOU = _r(r"\b(?:you|your|please|complete|submit|respond|reply|return|sign|finish|expire[sd]?|link|assessment|test|"
             r"offer)\b")


def _resolve(m: re.Match[str], received: date) -> date | None:
    month = m["month"]
    number = int(month) if month.isdigit() else MONTHS[month[:3].lower()]
    try:
        if m["year"]:
            return date(int(m["year"]), number, int(m["day"]))
        when = date(received.year, number, int(m["day"]))
        return date(received.year + 1, number, int(m["day"])) if when < received - timedelta(days=7) else when
    except ValueError:
        return None


def _first_date(text: str, received: date) -> tuple[date, re.Match[str]] | None:
    found = [(m.start(), m) for pattern in DATES for m in pattern.finditer(text)]
    for _, m in sorted(found, key=lambda x: x[0]):
        when = _resolve(m, received)
        if when:
            return when, m
    return None


def _clip(text: str, limit: int = EVIDENCE_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def deadline(text: str, received: datetime) -> tuple[date | None, bool, str | None]:
    """(date, relative, wording) of the first deadline stated for the applicant; (None, False, wording) when only vague
    wording (a weekday, a numeric date) is given; nothing for the employer's own promises ("we'll reply within 5 days")."""
    for sentence in _sentences(text):
        if PROMISE.search(sentence) or not FOR_YOU.search(sentence):
            continue
        for cue in CUE.finditer(sentence):  # "by clicking the link below by December 28": every cue is tried
            after = sentence[cue.end():cue.end() + 60]
            found = _first_date(after, received.date())
            if found and found[1].start() <= 25:
                return found[0], False, _clip(sentence)
            if VAGUE.search(after[:30]):
                return None, False, _clip(sentence)
        rel = RELATIVE.search(sentence)
        if rel and (sentence.lower().find("within") >= 0 or re.search(r"\bexpire", sentence, re.I)):
            n = int(rel["n"]) if rel["n"].isdigit() else NUMBERS[rel["n"].lower()]
            if rel["business"]:
                return None, False, _clip(sentence)  # business days: holidays unknown, not computed
            hours = n if rel["unit"].lower().startswith("hour") else n * 24
            return (received + timedelta(hours=hours)).date(), True, _clip(sentence)
    return None, False, None


VEVENT = re.compile(r"BEGIN:VEVENT(.*?)END:VEVENT", re.S)
DTSTART = re.compile(r"^DTSTART(?P<params>[^:\n]*):(?P<v>\d{8}(?:T\d{6}Z?)?)", re.M)
SUMMARY = re.compile(r"^SUMMARY[^:\n]*:(?P<v>[^\n]*)", re.M)


def _calendar(calendar: str | None) -> tuple[datetime | None, date | None, str | None, bool] | None:
    """(at, on, wording, cancelled) of an inline calendar invitation."""
    text = (calendar or "").replace("\r\n", "\n").replace("\n ", "").replace("\n\t", "")
    event = VEVENT.search(text)
    if not event:
        return None
    if re.search(r"^METHOD:CANCEL|^STATUS:CANCELLED", text, re.M | re.I):
        return None, None, "Calendar cancellation", True
    start = DTSTART.search(event.group(1))
    if not start:
        return None
    v, params = start["v"], start["params"]
    on = date(int(v[:4]), int(v[4:6]), int(v[6:8]))
    summary = SUMMARY.search(event.group(1))
    wording = _clip("Calendar invitation: " + (summary["v"].strip() if summary else ""))
    if "T" not in v:
        return None, on, wording, False
    clock = time(int(v[9:11]), int(v[11:13]))
    zone = re.search(r"TZID=([^;:]+)", params)
    if v.endswith("Z"):
        at = datetime.combine(on, clock, timezone.utc)
    elif zone:
        try:
            at = datetime.combine(on, clock, ZoneInfo(zone.group(1).strip('"')))
        except (ZoneInfoNotFoundError, ValueError):
            return None, on, wording, False
    else:
        return None, on, wording, False  # floating time: the zone isn't stated
    return at, at.date(), wording, False


def interview_time(text: str, received: datetime) -> tuple[datetime | None, date | None, str | None]:
    """A confirmed interview stated in the text: (at, on, wording). `at` needs a date, a time and a zone."""
    confirmed = next(p for rule_id, p, _ in RULES["interview"] if rule_id == "interview.confirmed")
    for match in confirmed.finditer(text):
        window = text[max(0, match.start() - 60):match.end() + 200]
        found = _first_date(window, received.date())
        if not found:
            continue
        on, date_match = found
        rest = window[date_match.end():date_match.end() + 60]
        clock, zone = TIME.search(rest), ZONE.search(rest)
        wording = _clip(window[max(0, date_match.start() - 80):date_match.end() + 60])
        if not clock or not zone:
            return None, on, wording
        hour = int(clock["h"]) % 12 + (12 if clock["ap"].lower().startswith("p") else 0)
        minute = int(clock["m"] or 0)
        if hour > 23 or minute > 59:
            return None, on, wording
        tz = timezone.utc if (zone["tz"] or "") in ("UTC", "GMT") else ZoneInfo(ZONES[(zone["tz"] or zone["name"])[0].upper()])
        return datetime.combine(on, time(hour, minute), tz), on, wording
    return None, None, None


# --- one message ---

@dataclass
class Classification:
    category: str | None = None  # None: nothing recognisable (the conversation decides: follow-up, reply or uncertain)
    action: str | None = None  # 'reply' | 'task'
    signals: list[str] = field(default_factory=list)
    deadline_on: date | None = None
    deadline_relative: bool = False
    deadline_text: str | None = None
    interview_at: datetime | None = None
    interview_on: date | None = None
    interview_text: str | None = None
    excerpt: str = ""

    def columns(self) -> dict[str, Any]:
        return {"category": self.category, "action": self.action, "signals": self.signals,
                "deadline_on": self.deadline_on, "deadline_relative": self.deadline_relative,
                "interview_at": self.interview_at, "interview_on": self.interview_on, "rule_version": RULE_VERSION}


def _excerpt(text: str, at: int | None) -> str:
    start = 0 if at is None or at < 150 else at - 150
    piece = text[start:start + 4 * EXCERPT_CHARS]  # link addresses are dropped, so more than the limit
    if start:
        piece = "…" + piece.split(" ", 1)[-1]
    piece = clean(piece)
    return piece if len(piece) <= EXCERPT_CHARS else piece[:EXCERPT_CHARS - 1].rsplit(" ", 1)[0] + "…"


def classify(content: dict[str, Any], direction: str, received: datetime, relevance: str = "",
             previous: Any = None) -> Classification:
    """The category, request, deadline and interview of one stored message (the applicant's own messages get only an
    excerpt and whether they ask something or decline: the conversation decides whether they are replies or
    follow-ups). `previous` (a stored message's classification): when only the minimized content is left, what earlier
    rules found in text that is no longer kept still counts, unless the rules now refuse it in the text that is."""
    minimized = content.get("body") is None
    # a link address inside a kept excerpt would split the wording the rules read
    body = content["body"] if not minimized else clean(content.get("excerpt") or "")
    written = new_text(body)
    plain = written.replace("’", "'")  # same length: positions hold
    if direction == "outgoing":
        sent = [name for name, p in (("sent.decline", DECLINES), ("sent.question", ASKS_REPLY)) if p.search(plain)]
        if "?" in URL.sub(" ", plain) and "sent.question" not in sent:
            sent.append("sent.question")
        return Classification(signals=sent, excerpt=_excerpt(written, None))
    subject = str(content.get("subject") or "")
    text = f"{subject}\n{plain}".replace("’", "'")
    earlier = set(previous.signals or []) if minimized and previous is not None else set()
    applied = any(rule_id in earlier or p.search(text) for rule_id, p, _ in RULES["confirmation"]
                  if rule_id != "confirmation.thanks")
    hits: dict[str, list[tuple[str, int | None, bool]]] = {}
    for category, rules in RULES.items():
        for rule_id, pattern, weak in rules:
            found = list(pattern.finditer(text))
            m = next((m for m in found if not _hypothetical(text, m, category) and not (
                category == "interview" and _advertised(text, m, rule_id, applied, relevance == "job_board"))), None)
            if m and not (rule_id == "assessment.platform" and not ASSESS_WORDS.search(text)):
                hits.setdefault(category, []).append((rule_id, m.start(), weak))
            elif not found and rule_id in earlier:
                hits.setdefault(category, []).append((rule_id, None, weak))
    if "completed" in hits and not any(not NEGATED.search(m.group(0)) and not _hypothetical(text, m, "assessment")
                                       for m in REMAINING.finditer(text)):
        # the assessment is done: only an interview, a background check, an offer or a decision can still follow
        for category in ("assessment", "outreach"):
            hits.pop(category, None)
        hits["request"] = [h for h in hits.get("request", []) if h[0] == "request.checks"]
        hits["interview"] = [(rule_id, at, False) for rule_id, at, _ in hits.get("interview", [])]
    calendar = _calendar(content.get("calendar"))
    if calendar and not calendar[3] or "interview.calendar" in earlier:
        hits.setdefault("interview", []).append(("interview.calendar", 0, False))
    category = next((c for c in ORDER if any(not weak for _, _, weak in hits.get(c, []))), None) \
        or next((c for c in ORDER if hits.get(c)), None)
    signals = sorted(r for c in hits.values() for r, _, _ in c)
    if calendar and calendar[3] or "interview.cancelled" in earlier:
        signals.append("interview.cancelled")
    automated = relevance == "recruiting_system" or bool(AUTOMATED.search(body) or AUTOMATED.search(str(
        (content.get("from") or {}).get("address", ""))))
    sender = str((content.get("from") or {}).get("address", ""))
    if category is None and BULK_SENDER.match(sender) and len({m.group(0)[:3].lower() for m in gmail_content.DIGEST.finditer(
            text)}) > 1:
        signals.append("marketing.digest")  # several job-advertising phrases from a shared mailbox, nothing personal
    elif category == "outreach" and automated and not FIRST_PERSON.search(text):
        signals.append("marketing.automated")
    result = Classification(category="assessment" if category == "completed" else category, signals=signals)
    ids = {r for r, _, _ in hits.get(category or "", [])}
    if category in ("offer", "assessment", "request"):
        result.action = "task"
    elif category == "interview":
        if ids & INTERVIEW_ASKS or (not ids & {"interview.confirmed", "interview.calendar"} and _asks_reply(written)):
            result.action = "task" if "interview.link" in ids or automated else "reply"
        elif _asks_reply(written):
            result.action = "task" if automated else "reply"  # e.g. "please confirm you can attend"
    elif category == "outreach" and "marketing.automated" not in signals:
        result.action = "task" if automated else "reply"
    elif category == "follow_up" and _asks_reply(written):
        result.action = "task" if automated else "reply"
    if result.action:
        result.deadline_on, result.deadline_relative, result.deadline_text = deadline(written, received)
        if minimized and previous is not None and previous.action and not result.deadline_text:
            result.deadline_on, result.deadline_relative = previous.deadline_on, previous.deadline_relative
            result.deadline_text = content.get("deadline_text")
    if category == "interview":
        if calendar and not calendar[3]:
            result.interview_at, result.interview_on, result.interview_text = calendar[0], calendar[1], calendar[2]
        else:
            result.interview_at, result.interview_on, result.interview_text = interview_time(text, received)
            if minimized and previous is not None and not result.interview_on:
                result.interview_at, result.interview_on = previous.interview_at, previous.interview_on
                result.interview_text = content.get("interview_text")
    first = min((at for r, at, _ in hits.get(category or "", []) if at is not None), default=None)
    result.excerpt = body if minimized else _excerpt(
        written, None if first is None else max(0, first - len(subject) - 1))
    return result


def minimize(content: dict[str, Any], result: Classification) -> dict[str, Any]:
    """What is kept of a message: who, the subject, an excerpt and the verbatim deadline / interview wording."""
    return {"from": content.get("from"), "to": content.get("to") or [], "cc": content.get("cc") or [],
            "subject": content.get("subject"), "excerpt": result.excerpt, "deadline_text": result.deadline_text,
            "interview_text": result.interview_text}


# --- one conversation ---

@dataclass
class ThreadResult:
    category: str
    state: str
    deadline_on: date | None
    deadline_relative: bool
    interview_at: datetime | None
    interview_on: date | None
    action_message_id: Any
    event_message_id: Any
    effective: dict[Any, str]


def _future(at: datetime | None, on: date | None, now: datetime) -> bool:
    return at > now if at else bool(on and on >= now.date())


def _action(m: Any) -> str | None:
    return m.manual_action if getattr(m, "manual_category", None) else m.action


def thread_state(messages: list[Any], decision: str | None, decided_at: datetime | None, now: datetime,
                 elsewhere: list[Any] = []) -> ThreadResult:  # noqa: B006 - never changed
    """`messages` (oldest first) carry the readable classification: direction, internal_date, relevance, category,
    action, signals, deadline_on, deadline_relative, interview_at, interview_on. `elsewhere`: messages of other
    conversations that answer one of these (In-Reply-To): they count as replies, never as requests here."""
    effective: dict[Any, str] = {}
    for i, m in enumerate(messages):
        if m.direction == "outgoing":
            effective[m.id] = "reply" if i and messages[i - 1].direction == "incoming" else "follow_up"
        elif getattr(m, "manual_category", None):
            effective[m.id] = m.manual_category  # the applicant's correction
        elif m.signals and m.category:
            effective[m.id] = m.category
        else:
            effective[m.id] = "follow_up" if i else "uncertain"  # unrecognized: kept for review, whoever sent it
    incoming = [m for m in messages if m.direction == "incoming"]
    strong = [m for m in incoming if effective[m.id] not in ("follow_up", "uncertain")]
    unknown = not strong and any(effective[m.id] == "uncertain" and "marketing.digest" not in (m.signals or [])
                                 for m in incoming) \
        and not any(m.direction == "outgoing" for m in messages)  # once the applicant wrote, they know what it is
    category = effective[strong[-1].id] if strong else "uncertain" if unknown else effective[incoming[-1].id] \
        if incoming else "follow_up"

    rejected = max((m.internal_date for m in incoming if effective[m.id] == "rejection"), default=None)
    live = [m for m in incoming if rejected is None or m.internal_date > rejected]
    request = next((m for m in reversed(live) if _action(m) and getattr(m, "completed_by", None) is None), None)
    events = [m for m in live if m.interview_at or m.interview_on or "interview.cancelled" in (m.signals or [])]
    event = events[-1] if events and "interview.cancelled" not in (events[-1].signals or []) else None

    timeline = sorted([*messages, *elsewhere], key=lambda m: m.internal_date)
    last = timeline[-1]
    sent = set(last.signals or []) if last.direction == "outgoing" else set()
    if request is not None:
        replied = any(m.direction == "outgoing" and m.internal_date > request.internal_date for m in timeline)
        state = "needs_action" if not replied else "reply_sent" if _action(request) == "task" else \
            "informational" if last.direction == "incoming" or "sent.decline" in sent else "waiting_for_employer"
    elif last.direction == "outgoing":  # an answer is due only if the applicant asked something or wrote first
        first = all(m.direction == "outgoing" for m in timeline)
        state = "waiting_for_employer" if (first or "sent.question" in sent) and "sent.decline" not in sent \
            else "informational"
    elif unknown:
        state = "uncertain"
    else:
        state = "informational"
    if event is not None and state in ("waiting_for_employer", "informational") \
            and _future(event.interview_at, event.interview_on, now):
        state = "upcoming"
    if decision and not any(m.internal_date > decided_at for m in incoming):
        state = decision  # the applicant's decision holds until a newer incoming message
    open_request = request if state in ("needs_action", "reply_sent") else None
    return ThreadResult(
        category=category, state=state,
        deadline_on=open_request.deadline_on if open_request else None,
        deadline_relative=bool(open_request and open_request.deadline_relative),
        interview_at=event.interview_at if event else None, interview_on=event.interview_on if event else None,
        action_message_id=open_request.id if open_request else None, event_message_id=event.id if event else None,
        effective=effective)


# --- database ---

def track(session: Session, thread_ids: Any, now: datetime) -> None:
    """Recomputes each conversation (counts, dates, category, state, deadline, interview) from its messages, with the
    thread row locked (decisions from the API lock it too). A conversation without messages is deleted."""
    for thread_id in thread_ids:
        thread = session.execute(select(GmailThread).where(GmailThread.id == thread_id).with_for_update()
                                 .execution_options(populate_existing=True)).scalar_one_or_none()
        if thread is None:
            continue
        messages = list(session.scalars(select(GmailMessage).where(GmailMessage.thread_id == thread_id)
                                        .order_by(GmailMessage.internal_date, GmailMessage.gmail_id)
                                        .execution_options(populate_existing=True)))
        if not messages:
            session.delete(thread)
            continue
        r = thread_state(messages, thread.decision, thread.decided_at, now, answers(session, [thread_id])[thread_id])
        for m in messages:
            if m.category != r.effective[m.id] and not m.manual_category:  # a correction keeps the automatic one
                m.category = r.effective[m.id]
        thread.message_count, thread.first_message_at = len(messages), messages[0].internal_date
        thread.last_message_at = messages[-1].internal_date
        thread.category, thread.action_state = r.category, r.state
        thread.deadline_on, thread.deadline_relative = r.deadline_on, r.deadline_relative
        thread.interview_at, thread.interview_on = r.interview_at, r.interview_on
        thread.action_message_id, thread.event_message_id = r.action_message_id, r.event_message_id
        if thread.decision and r.state != thread.decision:
            thread.decision = thread.decided_at = None  # reopened by a newer incoming message
        if thread.hidden_through and any(m.direction == "incoming" and m.internal_date > thread.hidden_through
                                         for m in messages):
            thread.hidden_through = None  # something new from them: back on the Dashboard
    session.flush()


def answers(session: Session, thread_ids: list[Any]) -> dict[Any, list[GmailMessage]]:
    """Per conversation, the messages of other conversations that answer one of its messages (In-Reply-To)."""
    out: dict[Any, list[GmailMessage]] = {t: [] for t in thread_ids}
    own, other = aliased(GmailMessage), aliased(GmailMessage)
    for thread_id, m in session.execute(select(own.thread_id, other).join(other, other.reply_ref == own.message_ref).where(
            own.thread_id.in_(thread_ids), other.thread_id != own.thread_id)):
        out[thread_id].append(m)
    return out


def hide(session: Session, thread_id: Any, hidden: bool, seen: datetime | None, now: datetime) -> bool:
    """The applicant hides a conversation from the Dashboard, or shows it again. Nothing else changes: its state, link,
    messages and retention stay. `seen` = the latest message they saw, so one that arrived meanwhile isn't hidden.
    Returns whether it is hidden now."""
    thread = session.execute(select(GmailThread).where(GmailThread.id == thread_id).with_for_update()).scalar_one_or_none()
    if thread is None:
        raise LookupError("No such conversation.")
    thread.hidden_through = min(seen or thread.last_message_at, thread.last_message_at) if hidden else None
    session.flush()
    track(session, [thread.id], now)
    return thread.hidden_through is not None


def decide(session: Session, thread_id: Any, action: str, now: datetime) -> str:
    """The applicant sets a conversation's state (handled, dismissed or a corrected one: needs_action, reply_sent,
    waiting_for_employer, informational), or reopens it (automatic again). It holds until a newer incoming message.
    Returns the new state."""
    if action != "reopen" and action not in DECISIONS:
        raise ValueError("Unknown state.")
    thread = session.execute(select(GmailThread).where(GmailThread.id == thread_id).with_for_update()).scalar_one_or_none()
    if thread is None:
        raise LookupError("No such conversation.")
    if action == "reopen":
        thread.decision = thread.decided_at = None
    else:
        thread.decision, thread.decided_at = action, now
    session.flush()
    track(session, [thread.id], now)
    return thread.action_state


def purge(session: Session, now: datetime, days: int) -> int:
    """Retention: informational or dismissed conversations whose latest message is older than `days` (never under 31),
    unless linked to a job or application (kept until Gmail data is deleted), or holding the confirmation that
    completed another conversation's request (without it that request would open again). Hiding changes nothing here."""
    cutoff = now - timedelta(days=max(31, days))
    linked = select(GmailThreadLink.id).where(GmailThreadLink.thread_id == GmailThread.id,
                                              GmailThreadLink.status == "linked").exists()
    done, request = aliased(GmailMessage), aliased(GmailMessage)
    confirms = select(done.id).join(request, request.completed_by == done.id).where(
        done.thread_id == GmailThread.id, request.thread_id != done.thread_id).exists()
    return session.execute(delete(GmailThread).where(GmailThread.action_state.in_(("informational", "dismissed")),
                                                     GmailThread.last_message_at < cutoff, ~linked, ~confirms)).rowcount


def correct_message(session: Session, message_id: Any, category: str | None, action: str | None, now: datetime) -> None:
    """The applicant corrects a received message's classification (None = automatic again); the conversation's state
    follows from it. Kept across reclassification."""
    m = session.get(GmailMessage, message_id)
    if m is None:
        raise LookupError("No such message.")
    if m.direction != "incoming":
        raise ValueError("Only messages you received can be corrected.")
    if category is not None and category not in MANUAL_CATEGORIES or action not in (None, "reply", "task"):
        raise ValueError("Unknown category or action.")
    session.execute(select(GmailThread.id).where(GmailThread.id == m.thread_id).with_for_update())
    session.refresh(m)
    m.manual_category, m.manual_action = category, action if category else None
    session.flush()
    track(session, [m.thread_id], now)


def counts(session: Session) -> dict[str, Any]:
    states = dict(session.execute(select(GmailThread.action_state, func.count()).group_by(GmailThread.action_state)).all())
    categories = dict(session.execute(select(GmailThread.category, func.count()).group_by(GmailThread.category)).all())
    return {"states": {s: states.get(s, 0) for s in STATES}, "categories": {c: categories.get(c, 0) for c in CATEGORIES},
            "open": sum(states.get(s, 0) for s in OPEN_STATES),
            "hidden": session.scalar(select(func.count()).where(GmailThread.hidden_through.is_not(None)))}


def gmail_url(account_email: str | None, gmail_id: str, in_spam: bool) -> str:
    """Opens the message's conversation in Gmail (the connected account when known)."""
    user = f"?authuser={quote(account_email)}" if account_email else ""
    return f"https://mail.google.com/mail/u/{user}#{'spam' if in_spam else 'all'}/{gmail_id}"


def _read(sealer: encryption.Sealer | None, m: GmailMessage | None) -> dict[str, Any] | None:
    if m is None or sealer is None:
        return None
    try:
        return json.loads(sealer.open(m.content, f"message:{m.gmail_id}"))
    except (encryption.Unreadable, ValueError):
        return None


def messages(session: Session, sealer: encryption.Sealer | None, account_email: str | None,
             thread_id: Any) -> list[dict[str, Any]]:
    """Every message of a conversation, oldest first, each as it was classified (and corrected)."""
    out = []
    for m in session.scalars(select(GmailMessage).where(GmailMessage.thread_id == thread_id)
                             .order_by(GmailMessage.internal_date, GmailMessage.gmail_id)):
        c = _read(sealer, m)
        who = (c.get("from") if m.direction == "incoming" else (c.get("to") or [None])[0]) if c else None
        out.append({
            "id": str(m.id), "internal_date": m.internal_date.isoformat(), "direction": m.direction,
            "in_spam": m.in_spam, "category": m.manual_category or m.category, "automatic_category": m.category,
            "action": _action(m), "corrected": m.manual_category is not None,
            "subject": c.get("subject") if c else None, "counterpart": who, "excerpt": c.get("excerpt") if c else None,
            "deadline_on": m.deadline_on.isoformat() if m.deadline_on else None,
            "deadline_text": c.get("deadline_text") if c else None,
            "interview_text": c.get("interview_text") if c else None,
            "gmail_url": gmail_url(account_email, m.gmail_id, m.in_spam), "unreadable": c is None})
    return out


def is_completion(m: Any) -> bool:
    return not m.manual_category and any(s.startswith("completed.") for s in m.signals or [])


def completed(incoming: list[Any]) -> bool:
    """The latest recognized message confirms a completed assessment and asks for nothing."""
    m = next((m for m in reversed(incoming) if (m.manual_category or m.category) not in ("follow_up", "uncertain", None)), None)
    return bool(m) and is_completion(m) and m.category == "assessment" and not m.action


STATE_ORDER = {s: i for i, s in enumerate(("needs_action", "reply_sent", "upcoming", "uncertain", "waiting_for_employer",
                                           "informational", "handled", "dismissed"))}


def conversations(session: Session, sealer: encryption.Sealer | None, account_email: str | None,
                  states: list[str] | None, limit: int, thread_id: Any = None,
                  thread_ids: list[Any] | None = None, hidden: bool | None = None) -> list[dict[str, Any]]:
    """Conversations for display, most urgent first (deadlines and interviews soonest), decrypted (untrusted text,
    shown as text only)."""
    query = select(GmailThread)
    if states:
        query = query.where(GmailThread.action_state.in_(states))
    if thread_id is not None:
        query = query.where(GmailThread.id == thread_id)
    if thread_ids is not None:
        query = query.where(GmailThread.id.in_(thread_ids))
    if hidden is not None:
        query = query.where(GmailThread.hidden_through.is_not(None) if hidden else GmailThread.hidden_through.is_(None))
    far = date.max

    def key(t: GmailThread) -> tuple[Any, ...]:
        soon = t.deadline_on or (t.interview_at.date() if t.interview_at else t.interview_on) or far
        return STATE_ORDER.get(t.action_state or "uncertain", 9), soon, -t.last_message_at.timestamp()
    threads = sorted(session.scalars(query), key=key)[:limit]
    by_thread: dict[Any, list[GmailMessage]] = {t.id: [] for t in threads}
    for m in session.scalars(select(GmailMessage).where(GmailMessage.thread_id.in_(list(by_thread)))
                             .order_by(GmailMessage.internal_date)):
        by_thread[m.thread_id].append(m)
    answered = answers(session, list(by_thread))

    def read(m: GmailMessage | None) -> dict[str, Any] | None:
        return _read(sealer, m)
    out = []
    for t in threads:
        messages = by_thread[t.id]
        latest = messages[-1]
        request = next((m for m in messages if m.id == t.action_message_id), None)
        incoming = [m for m in messages if m.direction == "incoming"]
        shown = request or (incoming[-1] if incoming else latest)  # the card's subject, date and excerpt: one message
        content, event = read(shown), read(next((m for m in messages if m.id == t.event_message_id), None))
        action = content if request else None
        timeline = sorted([*messages, *answered[t.id]], key=lambda m: m.internal_date)
        sent = next((m for m in reversed(timeline) if m.direction == "outgoing"), None)
        heard = [m.internal_date for m in timeline if m.direction == "incoming"]
        tasks = [m for m in incoming if _action(m) == "task"]
        who = None
        if content:
            who = content.get("from") if shown.direction == "incoming" else (content.get("to") or [None])[0]
        out.append({
            "id": str(t.id), "category": t.category, "state": t.action_state, "decision": t.decision,
            "message_count": t.message_count, "last_message_at": t.last_message_at.isoformat(),
            "last_direction": latest.direction, "in_spam": any(m.in_spam for m in messages),
            "shown_at": shown.internal_date.isoformat(), "shown_direction": shown.direction,
            "replied_at": sent.internal_date.isoformat() if sent else None,
            "you_replied": bool(sent and heard and heard[0] < sent.internal_date),  # else the applicant wrote first
            "employer_responded_at": heard[-1].isoformat() if sent and heard and heard[-1] > sent.internal_date else None,
            "asks": _action(request) if request else None,
            "completed": t.action_state == "informational" and completed(incoming),
            "resolved": t.action_state == "informational" and bool(tasks) and incoming[-1] is tasks[-1]
            and tasks[-1].completed_by is not None,  # its confirmation came in another conversation
            "repeated": t.repeated_by is not None and t.decision is None,
            "completion_hint_at": t.completion_hint_at.isoformat() if t.completion_hint_at else None,
            "marketing": bool(incoming) and not sent and all(
                not m.manual_category and any(s.startswith("marketing.") for s in m.signals) for m in incoming),
            "hidden": t.hidden_through is not None,
            "subject": content.get("subject") if content else None, "counterpart": who,
            "excerpt": display_excerpt(content.get("excerpt"), content.get("subject")) if content else None,
            "deadline_on": t.deadline_on.isoformat() if t.deadline_on else None, "deadline_relative": t.deadline_relative,
            "deadline_text": action.get("deadline_text") if action else None,
            "interview_at": t.interview_at.isoformat() if t.interview_at else None,
            "interview_on": t.interview_on.isoformat() if t.interview_on else None,
            "interview_text": event.get("interview_text") if event else None,
            "gmail_url": gmail_url(account_email, latest.gmail_id, latest.in_spam), "unreadable": content is None,
        })
    return out
