"""Decides what goes into an application form. Pure functions over plain data: no browser, no database, no HTTP, so any
executor can use the result. An unfamiliar question is never guessed: it goes to the applicant.

A preparation (fictional here) is {"answers": {topic: value}, "options": {topic: {offered option: True}}, "documents":
{kind: {"name", "sha256"}}, "custom": {question: answer}, "known": {sha256: {"kind", "employer"}} (every document CareerOps
prepared, for any application), "others": [other employers], "secret": key for fingerprints}."""

import hashlib
import hmac
import json
import re
from typing import Any

# Exact questions (normalized) -> what they ask for. Different questions stay different topics.
QUESTIONS = {
    "first name": "first_name", "last name": "last_name", "full name": "full_name", "your name": "full_name",
    "email": "email", "email address": "email", "phone": "phone", "phone number": "phone", "mobile phone": "phone",
    "linkedin profile": "linkedin", "city": "city", "location": "city",
    "earliest start date": "start_date", "when can you start": "start_date",
    "are you legally authorized to work in the united states": "work_authorized",
    "will you now or in the future require sponsorship": "needs_sponsorship",
    "how would you like to work": "work_modes", "preferred office": "office",
    "what is your gender": "gender", "gender": "gender", "veteran status": "veteran",
    "are you a veteran": "veteran_any",  # not the same question as protected veteran status
    "school": "school", "current employer": "current_employer", "current company": "current_employer",
    "desired salary": "salary", "years of python experience": "years_python",
    "send me updates about this application by email": "application_updates",
}
DOCUMENTS = {"resume": "resume", "resume cv": "resume", "cover letter": "cover_letter"}
SENSITIVE = {"gender", "veteran", "veteran_any"}  # used to fill; never stored from the page, logged or shown
PERSONAL = {"first_name", "last_name", "full_name", "email", "phone", "linkedin", "city"}
BACKGROUND = {"years_python", "school", "current_employer"}
# Facts about the applicant that are the same for every employer: an answer to one may be used again later in the same run.
# Never here: eligibility, start dates, workplace preferences, written answers, demographics, declarations.
CARRIED = PERSONAL | {"years_python", "current_employer"}
# Optional ones stay empty, whatever is prepared or preselected; required ones are ordinary questions.
HELD_BACK = re.compile(r"\b(salary|compensation|pay expectations?|references|marketing|newsletter|talent (community|pool|network)|future (openings|opportunities))\b")
PLACEHOLDER = re.compile(r"test(ing)?|asdf\w*|qwerty|foo(bar)?|tbd|todo|placeholder|sample|your answer( here)?|lorem ipsum.*|(blah ?)+|([a-z])\3{2,}")
APPLICANT_ONLY = re.compile(r"\b(certify|attest|signature|sign here|i agree|i consent|terms|social security|ssn|date of birth|password)\b")


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("é", "e")).strip()


def topic_of(label: str) -> str | None:
    return QUESTIONS.get(norm(label))


def sensitive(label: str) -> bool:
    """The value the applicant enters is never kept, so it is never entered again for them either."""
    return topic_of(label) in SENSITIVE or bool(APPLICANT_ONLY.search(norm(label)))


def _answer(field: dict[str, Any], prep: dict[str, Any]) -> tuple[str | None, str | None]:
    """(value, reason there is none)."""
    label = norm(field["label"])
    if APPLICANT_ONLY.search(label):
        return None, "Only you can answer this, on the form"
    topic = QUESTIONS.get(label)
    value = prep["answers"].get(topic) if topic else prep["custom"].get(label)
    if value is None:
        return None, "No approved answer"
    offered = field.get("options")
    if offered is not None:
        wanted = value.split("|")
        approved = {norm(o) for o in (prep["options"].get(topic) or {})}
        # the answer itself, or an option the applicant approved as meaning the same for this question
        chosen = [o for o in offered if o in wanted or norm(o) in approved]
        if len(chosen) != len(wanted):
            return None, "Your answer isn't one of the options"
        value = "|".join(chosen)
    if field.get("maxLength") and len(value) > field["maxLength"]:
        return None, f"Your answer is longer than {field['maxLength']} characters"
    return value, None


def _agrees(topic: str | None, kind: str, value: str, answer: str) -> bool:
    """The same answer, not a similar one."""
    if kind == "checkboxes":
        return set(value.split("|")) == set(answer.split("|"))
    if topic == "phone":
        a, b = (re.sub(r"\D", "", x)[-10:] for x in (value, answer))
        return a == b != ""
    if topic == "years_python":
        a, b = (re.findall(r"\d+", x) for x in (value, answer))
        return a == b != []
    return " ".join(value.lower().split()) == " ".join(answer.lower().split())


def _malformed(field: dict[str, Any], value: str) -> str | None:
    topic = topic_of(field["label"])
    if (topic == "email" or field["kind"] == "email") and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        return "This isn't an email address"
    if topic == "linkedin" and not re.fullmatch(r"(https?://)?[^\s/]+\.[^\s]+", value):
        return "This isn't a web address"
    if field.get("maxLength") and len(value) > field["maxLength"]:
        return f"Longer than {field['maxLength']} characters"
    return None


def _questionable(field: dict[str, Any], value: str, prep: dict[str, Any]) -> str | None:
    """Only what fixed rules can tell. Whether an answer is good or fits the question isn't judged."""
    if field["kind"] not in ("text", "textarea"):
        return None
    if PLACEHOLDER.fullmatch(norm(value)) or not re.search(r"\w", value):
        return "This looks like a placeholder"
    if field["kind"] == "textarea":
        named = [e for e in prep.get("others", []) if f" {norm(e)} " in f" {norm(value)} "]
        if named:
            return f"This names another employer: {', '.join(named)}"
    return None


def group_of(field: dict[str, Any]) -> str:
    label, topic = norm(field["label"]), topic_of(field["label"])
    if field["kind"] == "file":
        return {"resume": "Résumé", "cover_letter": "Cover letter"}.get(DOCUMENTS.get(label, ""), "Other documents")
    if APPLICANT_ONLY.search(label):
        return "Declarations"
    return "Demographic selections" if topic in SENSITIVE else "Personal information" if topic in PERSONAL else \
        "Employment and education" if topic in BACKGROUND else "Screening questions"


def plan(read: dict[str, Any], prep: dict[str, Any], edits: dict[str, str | None], failed: dict[str, str], acknowledged: set[str],
         carried: dict[str, dict[str, str]] | None = None, kept: dict[str, str] | None = None, files: dict[str, str] | None = None,
         restore: set[str] | None = None, refused: set[str] | None = None) -> dict[str, Any]:
    """`edits`: what the applicant entered themselves, on the page or in CareerOps, kept across reloads (None = a sensitive
    answer: known to be theirs, value not kept). `failed`: fields that already refused a value. `acknowledged`: fields the
    applicant says they have dealt with. `carried`: their answers in earlier applications that they want used in this run, by
    topic. `kept`: warnings they decided to go against, each for one exact answer (its `mark`). `files`: the contents
    (sha256) of what is attached. `restore`: attachments of theirs they want replaced by the prepared document.
    `refused`: fields that didn't take the prepared answer, so the applicant was already asked for another one.

    `rows` judges every field as the page shows it *now*, never what we tried to enter. "verified" needs something independent
    of the form that agrees; that an answer exists, or that the applicant typed it, is never enough. A warning is advice: it
    comes with `choices` and ends when the applicant decides."""
    items: list[dict[str, Any]] = []
    needs: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    carried, kept, files, restore = carried or {}, kept or {}, files or {}, restore or set()
    prep = prep | {"answers": prep["answers"] | {t: c["value"] for t, c in carried.items()}}

    for f in read["fields"]:
        key, value, topic = f["key"], f["value"], topic_of(f["label"])
        only_you, private = bool(APPLICANT_ONLY.search(norm(f["label"]))), sensitive(f["label"])
        source = "My Profile" if topic in PERSONAL | BACKGROUND else "your saved answer"

        def row(status: str, detail: str = "") -> None:
            rows.append({"key": key, "label": f["label"], "group": group_of(f), "status": status, "detail": detail, "required": f["required"]}
                        | ({"document": {"name": value, "sha256": files.get(key, "")}} if f["kind"] == "file" and value else {}))

        def ask(reason: str, status: str = "attention", **more: Any) -> None:
            row(status, reason)
            needs.append({"key": key, "label": f["label"], "reason": reason, "kind": f["kind"], "options": f.get("options"),
                          "maxLength": f.get("maxLength"), "unreadable": f["kind"] == "unsupported", "choices": [], "mark": "", "shown": "", "expected": "",
                          "answerable": f["kind"] not in ("file", "unsupported") and not only_you} | more)

        def warn(reason: str, status: str = "attention", expected: str = "", choices: tuple[str, ...] = ()) -> None:
            """The mark stands for this question, this answer and what it was compared with: when one changes, the decision ends."""
            seen = json.dumps([norm(f["label"]), f["required"], f.get("options"), value, files.get(key), expected, reason])
            mark = hmac.new(prep.get("secret", "").encode(), seen.encode(), "sha256").hexdigest()
            if kept.get(key) == mark:
                row("confirmed", f"You kept this. {reason}")
            else:
                ask(reason, status, answerable=False, choices=[*choices, "keep"], mark=mark, shown="" if private else value[:200], expected=expected[:200])

        def enter(item: dict[str, Any]) -> None:
            if key in failed:
                ask(failed[key], "failed")
            else:
                items.append({"key": key} | item)
                row("unverified", "Not entered yet")

        def judge_own() -> None:
            if private:
                return row("provided", "Completed by you")
            expected = _answer(f, prep)[0] if topic else None
            if problem := _malformed(f, value):
                ask(problem)
            elif expected and _agrees(topic, f["kind"], value, expected):
                row("verified", f"Agrees with {source}")
            elif expected and key in (refused or ()) and source != "My Profile":
                row("provided", "Your choice; your saved answer couldn't be entered here")
            elif expected:
                warn(f"Differs from {source}", "conflict", expected, ("prepared", "keep_run") if topic in CARRIED else ("prepared",))
            elif problem := _questionable(f, value, prep):
                warn(problem)
            elif value == prep["custom"].get(norm(f["label"])):
                row("verified", "The prepared answer")
            else:
                row("provided", "CareerOps has nothing to compare it with")

        if f["kind"] == "unsupported":
            if f["byUser"] or key in acknowledged:
                row("provided", "You completed this; CareerOps can't read this kind of control")
            elif f["required"] or only_you:
                ask("Complete this on the form: CareerOps can't fill or read this kind of control")
            else:
                row("skipped", "Optional, and CareerOps can't fill or read it")
        elif f["kind"] == "file":
            kind = DOCUMENTS.get(norm(f["label"]))
            document = prep["documents"].get(kind) if kind else None
            attach = {"document": {"kind": kind, "name": document["name"], "sha256": document["sha256"]}} if document else {}
            known = prep.get("known", {}).get(files.get(key))
            if key in restore and document:
                enter(attach | {"own": True})
            elif f["byUser"] or key in edits:
                if value and document and files.get(key) == document["sha256"]:
                    row("verified", "The prepared document, attached by you")
                elif value and (kind or known):
                    warn(f"This is the {known['kind'].replace('_', ' ').replace('resume', 'résumé')} prepared for {known['employer']}" if known else
                         "CareerOps doesn't know this file", "conflict" if known else "attention", document["name"] if document else "", ("prepared",) if document else ())
                elif value:
                    row("provided", "Attached by you; CareerOps can't check it")
                elif edits.get(key) != "":
                    ask("You attached a file yourself, and the page lost it", "missing" if f["required"] else "attention")
                elif f["required"]:
                    ask("You removed this, and it's required", "missing")
                else:
                    row("skipped", "Optional, left out by you")
            elif key in failed and not value:
                ask(failed[key], "failed")
            elif document and value == document["name"] and files.get(key, document["sha256"]) == document["sha256"]:
                row("verified", f"The page shows {value}")
            elif document:
                enter(attach)
            elif value:  # e.g. kept by the site from an earlier visit
                warn("Attached by the site; CareerOps doesn't know this file")
            elif f["required"]:
                ask("Required here, and none is prepared for this application" if kind else "An unfamiliar document is requested", "missing")
            else:
                row("skipped", "Optional, left out: none is prepared for this application")
        elif f["byUser"] or key in edits:  # theirs, cleared fields included; also when the page or a reload changed it since
            own = value if key not in edits else edits[key]
            if own is not None and own != value:
                enter({"value": own, "own": True})
            elif value:
                judge_own()
            elif own is None:  # we can't put this one back
                ask("You completed this yourself, and the page lost it", "missing" if f["required"] else "attention")
            elif f["required"]:
                ask("You cleared this, and it's required", "missing")
            else:
                row("skipped", "Optional, left blank by you")
        elif not f["required"] and HELD_BACK.search(norm(f["label"])) and f["kind"] in ("text", "textarea", "checkbox"):
            if value:
                enter({"value": ""})
            else:
                row("skipped", "Optional, left blank unless you fill it in")
        elif key in failed and not value:
            ask(failed[key], "failed")
        else:
            answer, reason = _answer(f, prep)
            if answer is not None:
                if not _agrees(topic, f["kind"], value, answer):
                    enter({"value": answer})
                elif problem := _questionable(f, value, prep):
                    warn(problem)
                elif topic in carried:
                    row(carried[topic]["status"], f"Your answer from {carried[topic]['from']}, for this run")
                else:
                    row("verified")
            elif value and only_you and key not in acknowledged:
                ask("The site filled this in itself, and only you can answer it. Check it on the form")
            elif value and f["required"]:  # nobody chose it
                warn("Filled in by the site; CareerOps has nothing to compare it with", "unverified")
            elif value:
                row("unverified", "Optional, filled in by the site; CareerOps has nothing to compare it with" + ("" if private else f": {value[:80]}"))
            elif f["required"]:
                ask(reason or "", "missing")
            else:
                row("skipped", f"Optional, left blank. {reason}")
    if items:
        documents = [i for i in items if "document" in i]  # first and alone: the site may read them and fill fields itself
        return {"items": documents or items, "next": "fill", "needsYou": needs, "rows": rows}
    return {"items": [], "needsYou": needs, "rows": rows, "next": "needs_you" if needs else "advance" if read["canAdvance"] else "ready"}


# worst first; a group is as bad as its worst field
WORDS = {"failed": "couldn't be filled", "missing": "missing", "conflict": "conflicting", "attention": "to check", "unverified": "unverified",
         "provided": "entered by you", "confirmed": "confirmed by you", "verified": "verified", "skipped": "optional left out", "not_applicable": ""}
WORST = list(WORDS)
OPEN = {"failed", "missing", "conflict", "attention"}
GROUPS = ("Résumé", "Cover letter", "Other documents", "Personal information", "Employment and education", "Screening questions",
          "Demographic selections", "Declarations")


def checklist(rows: list[dict[str, Any]], errors: dict[str, bool], documents: dict[str, Any], complete: bool) -> dict[str, Any]:
    """One line per kind of information. `errors`: messages the site shows now -> still open. `complete`: the form's last page
    was read, so what wasn't asked won't be. `clear`: nothing is open. `clean`: every required answer is verified as well, the
    only thing that may be shown as fully verified."""
    def line(name: str, mine: list[dict[str, Any]]) -> dict[str, str]:
        statuses = [r["status"] for r in mine]
        return {"name": name, "status": min(statuses, key=WORST.index, default="not_applicable"),
                "detail": ", ".join(f"{statuses.count(s)} {word}" for s, word in WORDS.items() if s in statuses)}

    lines = [{"name": "Employer and position", "status": "verified", "detail": "Address, posting number and names match"}]
    for name, kind in zip(GROUPS, ("resume", "cover_letter", *[""] * 6)):
        mine = [r for r in rows if r["group"] == name]
        if kind and len(mine) == 1:
            lines.append({"name": name, "status": mine[0]["status"], "detail": mine[0]["detail"]})
        elif mine:
            lines.append(line(name, mine))
        elif kind:
            lines.append({"name": name, "status": "not_applicable", "detail": "Not known until the whole form was read" if not complete else
                          "This form doesn't take one" + ("; the prepared one isn't sent" if kind in documents else "")})
    required = [r for r in rows if r["required"]]
    lines.append(line("Required fields", required))
    lines.append({"name": "Messages from the site", "status": "failed" if any(errors.values()) else "unverified" if errors else "verified",
                  "detail": "Still shown: " + " ".join(errors) if errors else "The page shows no error"})
    statuses = {r["status"] for r in rows}
    clear = not errors and not OPEN & statuses and not any(r["status"] == "unverified" for r in required)
    return {"lines": lines, "details": sorted((r for r in rows if r["status"] != "verified"), key=lambda r: WORST.index(r["status"])),
            "text": line("", rows)["detail"], "clear": clear, "clean": clear and all(r["status"] == "verified" for r in required)}


def digest(answers: dict[str, str], documents: dict[str, str], pages: dict[str, str], kept: dict[str, str]) -> str:
    """Identifies exactly what would be sent: answers, document contents, every page as it stands and the warnings the
    applicant went against. An approval is for one digest, so any change ends it."""
    return hashlib.sha256(json.dumps([answers, documents, pages, kept], sort_keys=True).encode()).hexdigest()
