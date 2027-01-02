"""Stand-in for the CareerOps API (prototype, fictional data only). Owns the queue and every decision; the extension only
reads pages, fills what it is told and reports back. Two separate surfaces:
- /api/*  the web page: same-origin requests only, no token, unreachable for extensions and other sites;
- /ext/*  the paired extension: its exact origin and token, and only the attempt it holds.
State is one JSON file, written after every change, so a restart loses nothing."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import fixtures
import planner

PROTOCOL = int(os.environ.get("PROTOCOL", 2))  # a test changes it
ACTIVE = ("working", "needs_you", "ready", "submit_clicked")
LEASE = 20.0
MAX_FILLS = 3  # per field and page load: a site that keeps changing a value is left to the applicant
LABEL = {"queued": "Queued", "working": "Working", "submit_clicked": "Submitting", "submitted": "Submitted", "unknown": "Submission uncertain",
         "not_submitted": "Not submitted (your answer)", "skipped": "Skipped", "blocked": "Blocked", "stopped": "Stopped"}
HERE = Path(__file__).parent
PAGE_FILES = {"/run.js": "dist/run.js", "/view.css": "src/view.css"}


class Refused(Exception):
    def __init__(self, status: int, detail: str, **extra: Any) -> None:
        super().__init__(detail)
        self.status, self.extra = status, extra


class Service:
    def __init__(self, path: Path, forms_port: int) -> None:
        self.path, self.forms_port, self.lock = path, forms_port, threading.RLock()
        self.apps = fixtures.load(forms_port)
        self.codes: dict[str, float] = {}
        self.s: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {
            "run": {"status": "idle", "reason": "", "n": 0}, "attempts": [], "clients": {}, "carried": {}, "opened": [], "manual": {},
            "secret": secrets.token_hex(16)}

    def save(self) -> None:
        for a in self.s["attempts"]:  # what a test scenario is judged by
            if (status := self.status(a)) not in a["reached"]:
                a["reached"].append(status)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s))
        os.replace(tmp, self.path)

    # --- the web page ---

    def view(self) -> dict[str, Any]:
        apps = [{k: a[k] for k in ("id", "source", "employer", "position", "platform", "scenario")} for a in self.apps.values()]
        attempts = [self.show(a) | {"approved": bool(a["approval"]) and a["approval"] == self._digest(a)} for a in self.s["attempts"]]
        return {"run": self.s["run"], "summary": self.summary(), "attempts": attempts, "applications": apps, "paired": bool(self.s["clients"]),
                "manual": [{"id": k, "what": what, "expect": expect, "todo": todo, "verdict": self.s["manual"].get(k)}
                           for k, (what, expect, todo) in fixtures.MANUAL.items()], "automated": automated()}

    def status(self, a: dict[str, Any]) -> str:
        """The one name the applicant sees for where an application stands."""
        if a["state"] == "needs_you":
            return "Blocked" if a["reopen"] else "Review required"
        if a["state"] == "ready":
            return "Ready to submit" if self._checks(a)["clear"] else "Review required"
        return LABEL[a["state"]]

    def _checks(self, a: dict[str, Any]) -> dict[str, Any]:
        return planner.checklist([r | {"step": step} for step, rows in a["rows"].items() for r in rows], a["errors"],
                                 self.apps[a["app"]]["documents"], a["complete"])

    def show(self, a: dict[str, Any]) -> dict[str, Any]:
        """Everything the run page and the side panel display about one application."""
        app, state = self.apps[a["app"]], a["state"]
        todo = {"needs_you": "Open it again, or skip it." if a["reopen"] else "Answer on the CareerOps page or on the form. It continues by itself.",
                "ready": "Review the form, then click Submit on it yourself.", "submit_clicked": "Waiting for the site's answer. Don't submit again.",
                "unknown": "Set aside and never sent again. Check the site or your email, then say how it ended."}.get(state, "")
        checks = self._checks(a) if a["rows"] and not a["reopen"] else None
        if checks:
            asked = {n["key"] for n in a["needs"]}
            checks["details"] = [r for r in checks["details"] if r["key"] not in asked]  # those are shown as questions already
            if state == "ready" and not checks["clear"]:
                todo = "CareerOps couldn't check everything. Look at the lines marked below on the form, then click Submit on it yourself."
            elif state == "ready" and not checks["clean"]:
                todo = "Nothing is open. Some required answers rest on your word, not on a check. Review the form, then click Submit on it yourself."
            elif state == "needs_you" and a["needs"] and all(n["choices"] for n in a["needs"]):
                todo = "Decide on the CareerOps page, or change the answer on the form. This is advice: the form and its Submit button are yours at any time."
        actions = [] if state not in ACTIVE else ["show"] if state == "submit_clicked" else \
            (["reopen"] if a["reopen"] else ["show"]) + (["retry"] if a["failed"] else []) + ["skip"]
        return {"id": a["id"], "app": a["app"], "state": state, "status": self.status(a), "reached": a["reached"], "todo": todo, "run": a["run"],
                "employer": app["employer"], "position": app["position"], "needs": a["needs"], "events": a["events"], "evidence": a["evidence"],
                "checks": checks, "sent": a["sent"], "actions": actions + (["show"] if state in ("unknown", "blocked") and a["claim"] else []),
                "documents": [{"kind": k, "name": d["name"], "opened": d["sha256"] in self.s["opened"]} for k, d in app["documents"].items()]}

    def summary(self) -> str:
        """How this run's applications stand, e.g. "2 submitted, 1 submission uncertain"."""
        found = [self.status(a).lower() for a in self.s["attempts"] if a["run"] == self.s["run"]["n"]]
        return ", ".join(f"{found.count(s)} {s}" for s in dict.fromkeys(found))

    def pair_code(self) -> str:
        code = f"{secrets.randbelow(10**8):08}"
        self.codes = {code: time.time() + 300}  # one at a time, five minutes, single use
        return code

    def start(self, ids: list[str], confirmed: list[str]) -> None:
        if self.s["run"]["status"] in ("running", "paused"):
            raise Refused(409, "A run is already active.")
        if not ids or len(set(ids)) != len(ids) or any(i not in self.apps for i in ids):
            raise Refused(422, "Choose each application once.")
        again = []
        for i in ids:
            mine = [a for a in self.s["attempts"] if a["app"] == i]
            name = f"{self.apps[i]['employer']}: {self.apps[i]['position']}"
            if any(a["state"] in (*ACTIVE, "queued", "submitted") for a in mine):
                raise Refused(409, f"{name} was already submitted or is in progress.")
            if any(a["state"] == "unknown" for a in mine):
                raise Refused(409, f"{name} may already have been submitted. Say how it ended first.")
            if any(a["state"] == "not_submitted" for a in mine) and i not in confirmed:
                again.append((i, name))
        if again:
            raise Refused(409, "Possible duplicate submission. You clicked Submit before, the site never confirmed it, and you said it didn't go "
                          f"through: {'; '.join(n for _, n in again)}. If it did, the employer gets it twice. Apply again anyway?", confirm=[i for i, _ in again])
        n = self.s["run"]["n"] + 1
        for i in ids:
            app = self.apps[i]
            reason = "This site isn't supported: apply by hand with the prepared documents" if not app["platform"] else \
                "" if "resume" in app["documents"] else "No résumé is prepared for it"  # never another document
            self.s["attempts"].append({
                "id": uuid.uuid4().hex, "app": i, "run": n, "state": "blocked" if reason else "queued", "claim": None, "holder": None, "seen": 0.0,
                "needs": [need(reason)] if reason else [], "edits": {}, "failed": {}, "ack": [], "rows": {}, "hashes": {}, "errors": {}, "fills": {},
                "approval": None, "evidence": None, "reopen": False, "advances": {}, "at": None, "events": [], "reached": [],
                "told": [], "told_ready": False, "notice": None, "documents": {k: d["sha256"] for k, d in app["documents"].items()},
                "kept": {}, "files": {}, "restore": [], "planned": {}, "refused": [], "complete": False, "sent": None})
        self.s["run"], self.s["carried"] = {"status": "running", "reason": "", "n": n}, {}

    def control(self, action: str) -> None:
        run, current = self.s["run"], self._current()
        if action == "pause" and run["status"] == "running":
            run.update(status="paused", reason="Paused by you")  # only the applicant pauses, and only they resume
        elif action == "resume" and run["status"] == "paused":
            run.update(status="running", reason="")
        elif action == "retry" and current and current["state"] == "needs_you" and current["failed"]:
            current["failed"], current["fills"] = {}, {}
            self._recheck(current)
        elif action == "reopen" and current and current["reopen"]:
            current.update(claim=None, reopen=False, needs=[])  # the next claim opens it, once
            self._to(current, "working")
        elif action == "skip" and current:
            if current["state"] == "submit_clicked":
                raise Refused(409, "Submit was already clicked: wait for the site's answer.")
            self._to(current, "skipped")
        elif action == "stop" and run["status"] in ("running", "paused"):
            for a in self.s["attempts"]:
                if a["state"] == "submit_clicked":
                    self._unknown(a, "You stopped the run right after Submit was clicked")
                elif a["state"] in ("queued", *ACTIVE):
                    self._to(a, "stopped")
            run.update(status="stopped", reason="Stopped by you")
        else:
            raise Refused(409, "Nothing to do.")

    def answer(self, attempt_id: str, answers: dict[str, Any]) -> None:
        """The applicant answers here instead of on the form, or says they completed it there (None). An answer counts as their
        own entry: typed into the form for them, and never replaced. All or nothing."""
        a, given = self._attempt(attempt_id), {}
        for key, value in answers.items():
            n = next((n for n in a["needs"] if n["key"] == key and key), None)
            if a["state"] not in ("needs_you", "working") or n is None:  # working: answered while an earlier one is entered
                raise Refused(409, "This question isn't open any more.")
            if value is not None:
                if not n["answerable"]:
                    raise Refused(422, "Only you can answer this, on the form.")
                value = str(value).strip()
                if not value or len(value) > (n["maxLength"] or 5000) or n["options"] and not set(value.split("|")) <= set(n["options"]):
                    raise Refused(422, f"That answer doesn't fit: {n['label']}")
            given[key] = (n, value)
        for key, (n, value) in given.items():
            if value is None:
                a["ack"] = sorted({*a["ack"], key})
            else:
                a["edits"][key] = value
                self._carry(a, n["label"], n["kind"], value)
            a["failed"].pop(key, None)
            a["fills"].pop(key, None)
            a["told"] = [t for t in a["told"] if not t.startswith(f"{key}|")]
        a["needs"] = [n for n in a["needs"] if n["key"] not in given]
        self._recheck(a)

    def decide(self, attempt_id: str, key: str, mark: str, choice: str) -> None:
        """The applicant settles a warning, for exactly the answer they were shown. Only here, never through the extension."""
        a = self._attempt(attempt_id)
        n = next((n for n in a["needs"] if n["key"] == key and n["mark"] and hmac.compare_digest(n["mark"], mark)), None)
        if a["state"] not in ("needs_you", "working") or n is None:
            raise Refused(409, "This has changed since. Look at it again.")
        if choice not in n["choices"]:
            raise Refused(422, "Not possible here.")
        if choice != "prepared":
            a["kept"][key] = n["mark"]
        elif n["kind"] == "file":
            a["restore"] = sorted({*a["restore"], key})
        else:
            a["edits"][key] = n["expected"]
        if choice == "keep_run":
            self._reuse(a, n["label"], n["shown"], "confirmed")
        a["failed"].pop(key, None)
        a["fills"].pop(key, None)
        a["told"] = [t for t in a["told"] if not t.startswith(f"{key}|")]
        a["needs"] = [x for x in a["needs"] if x["key"] != key]
        self._recheck(a)

    def _carry(self, a: dict[str, Any], label: str, kind: str, value: str) -> None:
        """An answer to something CareerOps didn't know is used again in this run. One that differs from My Profile only when
        the applicant says so (decide)."""
        topic = planner.topic_of(label)
        if self.s["carried"].get(topic, {}).get("attempt") == a["id"]:
            del self.s["carried"][topic]
        if topic in planner.CARRIED and topic not in self.apps[a["app"]]["answers"] and value and kind in ("text", "email", "tel"):
            self._reuse(a, label, value, "provided")

    def _reuse(self, a: dict[str, Any], label: str, value: str, status: str) -> None:
        self.s["carried"][planner.topic_of(label)] = {"value": value, "from": self.apps[a["app"]]["employer"], "attempt": a["id"], "status": status}

    def preview(self, attempt_id: str, kind: str) -> bytes:
        document = self.apps[self._attempt(attempt_id)["app"]]["documents"].get(kind)
        if document is None:
            raise Refused(404, "No such document.")
        self.s["opened"] = sorted({*self.s["opened"], document["sha256"]})
        return document["data"]

    def approve(self, attempt_id: str) -> None:
        a = self._attempt(attempt_id)
        if a["state"] != "ready":
            raise Refused(409, "Not ready.")
        a["approval"] = self._digest(a)

    def change(self, app_id: str, body: dict[str, Any]) -> None:
        """The applicant changes an answer or a document: whatever was approved before no longer counts."""
        app = self.apps[app_id]
        if "topic" in body:
            app["answers"][str(body["topic"])] = str(body["value"])
        if "document" in body:
            old = app["documents"][body["document"]]
            data = fixtures.pdf(f"FICTIONAL revised {body['document']} {time.time()}")
            app["documents"][body["document"]] = {**old, "sha256": hashlib.sha256(data).hexdigest(), "data": data}
        for a in self.s["attempts"]:
            if a["app"] == app_id and a["state"] in ("needs_you", "ready"):
                self._recheck(a)

    def settle_unknown(self, attempt_id: str, submitted: bool) -> None:
        a = self._attempt(attempt_id)
        if a["state"] != "unknown":
            raise Refused(409, "Its outcome is known.")
        self._to(a, "submitted" if submitted else "not_submitted")

    # --- the paired extension ---

    def pair(self, code: str, instance: str) -> str:
        if self.codes.pop(code, 0) < time.time():
            self.codes.clear()  # one guess per code
            raise Refused(403, "Wrong or expired code.")
        token = secrets.token_urlsafe(32)
        self.s["clients"] = {hashlib.sha256(token.encode()).hexdigest(): instance}  # pairing again replaces the old token
        return token

    def authenticate(self, token: str) -> str:
        digest = hashlib.sha256(token.encode()).hexdigest()
        for known, instance in self.s["clients"].items():
            if hmac.compare_digest(known, digest):
                return instance
        raise Refused(401, "Not paired.")

    def claim(self, instance: str) -> dict[str, Any]:
        if self.s["run"]["status"] != "running":
            return {"run": self.s["run"]["status"], "attempt": None}
        a = self._current()
        if a and a["claim"] and a["holder"] != instance and time.time() - a["seen"] < LEASE:
            raise Refused(409, "Another browser is working on this.")
        if a and a["state"] == "submit_clicked":  # the browser was lost after Submit: nobody knows, so never again
            self._unknown(a, "The browser closed right after Submit was clicked")
            a = None
        if a and a["reopen"]:
            return {"run": "running", "attempt": None}  # only the applicant opens it again
        a = a or next((x for x in self.s["attempts"] if x["state"] == "queued"), None)
        if a is None:
            self.s["run"].update(status="done", reason="")
            return {"run": "done", "attempt": None, "notice": {"id": f"run:{self.s['run']['n']}", "title": "Application run finished", "message": self.summary()}}
        a.update(state="working", claim=secrets.token_hex(16), holder=instance, seen=time.time(), needs=[])
        app = self.apps[a["app"]]
        return {"run": "running", "attempt": {"id": a["id"], "claim": a["claim"], "url": app["url"],
                                              "employer": app["employer"], "position": app["position"]}}

    def attempt_op(self, op: str, body: dict[str, Any], instance: str) -> Any:
        a = next((x for x in self.s["attempts"] if x["id"] == body.get("attempt")), None)
        if a is None or not a["claim"] or not hmac.compare_digest(a["claim"], str(body.get("claim"))) or a["holder"] != instance:
            raise Refused(410, "This attempt is no longer yours.")
        a["seen"] = time.time()
        if op == "tick":
            return {"run": self.s["run"]["status"], "state": a["state"], "status": self.status(a), "notice": a["notice"]}
        if op == "outcome":
            return self._outcome(a, body)
        if a["state"] not in ACTIVE:
            raise Refused(409, "This attempt is finished.")
        return getattr(self, f"_op_{op}")(a, body)

    def _op_page(self, a: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        """Judges the page as it is now. Sent after every step and whenever anything on the page changes, until Submit."""
        stop = {"items": [], "needsYou": [], "next": "stop"}
        if a["state"] == "submit_clicked":
            return stop
        app, read, step = self.apps[a["app"]], body["read"], body["read"]["step"]
        if problem := self._wrong_page(app, str(body["address"]), read["posting"]):
            self._lost(a, problem)
            return stop
        if body["fresh"]:  # a new or reloaded page: what couldn't be read back has to be looked at again
            a["fills"], a["ack"] = {}, []
        for text in a["errors"].keys() - set(read["errors"]):
            del a["errors"][text]
        for text in read["errors"]:
            a["errors"].setdefault(text, True)  # open until the applicant has done something about it
        carried = {t: c for t, c in self.s["carried"].items() if c["attempt"] != a["id"]}

        prep = app | {"secret": self.s["secret"], "others": sorted({x["employer"] for x in self.apps.values()} - {app["employer"]}),
                      "known": {d["sha256"]: {"kind": k, "employer": x["employer"]} for x in self.apps.values() for k, d in x["documents"].items()}}
        a["complete"] = a["complete"] or not read["canAdvance"]

        def plan() -> dict[str, Any]:
            return planner.plan(read, prep, a["edits"], a["failed"], set(a["ack"]), carried, a["kept"], a["files"], set(a["restore"]), set(a["refused"]))

        result, going = plan(), self.s["run"]["status"] == "running"
        if going and (stuck := [i["key"] for i in result["items"] if a["fills"].get(i["key"], 0) >= MAX_FILLS]):
            a["failed"] |= {key: "The site keeps changing this" for key in stuck}
            result = plan()
        a["reopen"] = False
        a["rows"][step] = result.pop("rows")
        fields = json.dumps([[f["key"], f["value"]] for f in read["fields"]])
        a["hashes"][step] = hmac.new(self.s["secret"].encode(), fields.encode(), "sha256").hexdigest()
        back = step in a["advances"] and a["at"] not in (step, None)  # the applicant went back to an earlier page
        if not back:
            a["at"] = step
        needs = result["needsYou"] + [need(f"The site says: {e}") for e, still_open in a["errors"].items() if still_open]
        if result["next"] == "fill":
            a["needs"] = needs  # stay visible, and can be answered, meanwhile
            self._to(a, "working")
            if going:
                a["planned"] = {i["key"]: i["document"]["sha256"] for i in result["items"] if "document" in i}
                for i in result["items"]:
                    a["fills"][i["key"]] = a["fills"].get(i["key"], 0) + 1
        elif needs:
            self._ask(a, needs)
            result["next"] = "needs_you"
        elif result["next"] == "advance":
            if back:
                a["told"].append("|" + BACK)
                self._ask(a, [need(BACK)])
                return stop
            self._to(a, "working")
            if going:
                count = a["advances"][step] = a["advances"].get(step, 0) + 1
                if count > 2:  # never click Continue over and over
                    a["advances"][step] = 0
                    self._ask(a, [need("The form didn't continue. Click Continue on it yourself")])
                    return stop
        else:
            a["needs"] = []
            self._to(a, "ready")
            self._tell(a)
        return result if going else stop

    def _wrong_page(self, app: dict[str, Any], address: str, posting: dict[str, str]) -> str | None:
        """The address comes from the browser, not from the page's own words."""
        url = urlsplit(address)
        if url.hostname != f"{app['platform']}.localhost" or url.port != self.forms_port:
            return "The page isn't on the expected application site"
        if app["posting"] not in url.path.split("/"):
            return "The page is for another posting"
        if planner.norm(posting["employer"]) != planner.norm(app["employer"]) or planner.norm(posting["position"]) != planner.norm(app["position"]):
            return "The page shows a different employer or position"
        return None

    def _op_results(self, a: dict[str, Any], body: dict[str, Any]) -> dict[str, bool]:
        for r in body["results"]:
            key = r["key"]
            if r.get("skipped"):  # the applicant was faster
                a["fills"].pop(key, None)
                continue
            if r["ok"]:
                a["failed"].pop(key, None)
                if key in a["planned"]:
                    a["files"][key] = a["planned"][key]
                    if key in a["restore"]:
                        a["restore"].remove(key)
                        a["edits"].pop(key, None)
            else:
                a["refused"] = sorted({*a["refused"], key})
                a["failed"][key] = str(r.get("reason") or "Couldn't be filled")[:200]
        return {"ok": True}

    def _op_document(self, a: dict[str, Any], body: dict[str, Any]) -> bytes:
        """Only this attempt's own documents, by kind, and only while it is being filled."""
        document = self.apps[a["app"]]["documents"].get(body.get("kind"))
        if document is None or a["state"] != "working":
            raise Refused(404, "No such document for this application.")
        return document["data"]

    def _op_edit(self, a: dict[str, Any], body: dict[str, Any]) -> dict[str, bool]:
        """The applicant changed something on the page. The page is read again right after, which decides what it means."""
        key, label, value = str(body["key"]), str(body["label"]), str(body["value"])[:5000]
        a["edits"][key] = None if value and planner.sensitive(label) else value
        if body["kind"] == "file":
            a["files"][key] = str(body.get("sha256") or "")[:64]
            a["restore"] = [k for k in a["restore"] if k != key]
        a["failed"].pop(key, None)
        a["errors"] = dict.fromkeys(a["errors"], False)
        a["needs"] = [n for n in a["needs"] if n["key"] != key]
        a["approval"] = None
        self._carry(a, label, str(body["kind"]), value)
        return {"ok": True}

    def _op_submit_clicked(self, a: dict[str, Any], body: dict[str, Any]) -> dict[str, bool]:
        rows = [r for page in a["rows"].values() for r in page]
        a["sent"] = {"documents": [r["document"] for r in rows if "document" in r], "open": [n["label"] or n["reason"] for n in a["needs"]],
                     "confirmed": [r["label"] for r in rows if r["status"] == "confirmed"]}
        a.update(told=[], told_ready=False, needs=[], notice=None)
        self._to(a, "submit_clicked")
        return {"ok": True}

    def _op_lost(self, a: dict[str, Any], body: dict[str, Any]) -> dict[str, bool]:
        self._lost(a, str(body["reason"])[:200])
        return {"ok": True}

    def _lost(self, a: dict[str, Any], reason: str) -> None:
        if a["state"] == "submit_clicked":
            self._unknown(a, reason)
        elif not a["rows"]:  # its form was never seen: opening it again would show the same, so set it aside
            a["needs"] = [need(reason)]
            self._to(a, "blocked")
            self._notify(a, "Blocked and set aside", reason)
        else:  # it was being completed: only the applicant opens it again
            a["reopen"] = True
            self._ask(a, [need(reason)])

    def _outcome(self, a: dict[str, Any], body: dict[str, Any]) -> dict[str, bool]:
        if body["outcome"] == "confirmed" and a["state"] in (*ACTIVE, "unknown", "not_submitted"):
            late = a["state"] not in ACTIVE
            a["evidence"] = {"address": str(body["address"])[:300], "heading": str(body["evidence"]["heading"])[:120],
                             "reference": str(body["evidence"]["reference"])[:60], "at": time.time(), "submitted_by": "applicant"}
            a["needs"] = []
            self._to(a, "submitted")
            if late:
                self._notify(a, "Submission confirmed after all", a["evidence"]["reference"])
                for other in self.s["attempts"]:  # a second try, begun because the first seemed to have failed
                    if other["app"] == a["app"] and other["state"] in ("queued", "working", "needs_you", "ready"):
                        other["needs"] = [need("The earlier submission was confirmed. Don't submit this one")]
                        self._to(other, "blocked")
                        self._notify(other, "Don't submit this again", "The earlier submission was confirmed")
        elif a["state"] == "submit_clicked" and body["outcome"] == "rejected":
            a["errors"] = {str(e)[:200]: True for e in body["errors"][:10]}
            self._ask(a, [need(f"The site says: {e}") for e in a["errors"]])
        elif a["state"] == "submit_clicked":
            self._unknown(a, "The site didn't confirm the submission")
        return {"ok": True}

    # --- shared ---

    def _current(self) -> dict[str, Any] | None:
        return next((a for a in self.s["attempts"] if a["state"] in ACTIVE), None)

    def _attempt(self, attempt_id: str) -> dict[str, Any]:
        found = next((a for a in self.s["attempts"] if a["id"] == attempt_id), None)
        if found is None:
            raise Refused(404, "No such attempt.")
        return found

    def _to(self, a: dict[str, Any], state: str) -> None:
        if a["state"] != state:
            a["state"] = state
            a["events"].append(state)
            if state in ("submitted", "not_submitted", "skipped", "blocked", "stopped"):
                a["edits"], a["kept"] = {}, {}  # what the applicant typed isn't kept longer than needed

    def _ask(self, a: dict[str, Any], needs: list[dict[str, Any]]) -> None:
        a["needs"] = needs
        self._to(a, "needs_you")
        self._tell(a)

    def _recheck(self, a: dict[str, Any]) -> None:
        """The applicant did something here: the form is read and completed again by itself."""
        a["errors"] = dict.fromkeys(a["errors"], False)
        self._to(a, "working")

    def _tell(self, a: dict[str, Any]) -> None:
        """One notification per thing that needs the applicant, and one when it is ready after that."""
        new = {f"{n['key']}|{n['reason']}" for n in a["needs"]} - set(a["told"])
        if a["state"] == "needs_you" and new:
            a["told"] += sorted(new)
            a["told_ready"] = False
            self._notify(a, self.status(a), "; ".join(n["label"] or n["reason"] for n in a["needs"])[:150])
        elif a["state"] == "ready" and not a["told_ready"]:
            a["told_ready"] = True
            self._notify(a, self.status(a), f"{self._checks(a)['text']}. Review it, then submit it yourself")

    def _notify(self, a: dict[str, Any], title: str, text: str) -> None:
        """What the extension shows, once per id. Names of questions at most, never answers."""
        app = self.apps[a["app"]]
        a["notice"] = {"id": f"{a['id']}:{uuid.uuid4().hex[:8]}", "title": title, "message": f"{app['employer']}: {app['position']}. {text}"}

    def _unknown(self, a: dict[str, Any], reason: str) -> None:
        """Set aside: the run goes on, and the page is still watched for a late confirmation."""
        a["needs"] = [need(f"{reason}. It may have been sent")]
        self._to(a, "unknown")
        self._notify(a, "Submission uncertain", "Set aside; it isn't sent again")

    def _digest(self, a: dict[str, Any]) -> str:
        app = self.apps[a["app"]]
        return planner.digest(app["answers"], {k: d["sha256"] for k, d in app["documents"].items()} | a["files"], a["hashes"], a["kept"])


BACK = "You went back to an earlier page. Click Continue on it when you're done"


def need(reason: str) -> dict[str, Any]:
    """Something about the page as a whole; planner.plan makes those about one question."""
    return {"key": "", "label": "", "reason": reason, "kind": "", "options": None, "maxLength": None, "unreadable": False, "answerable": False,
            "choices": [], "mark": "", "shown": "", "expected": ""}


def automated() -> dict[str, Any]:
    """The last automated test run (tests/test.sh), only if nothing was changed after it."""
    root = HERE.parent
    try:
        result = json.loads((root / "dist/tested.json").read_text())
    except (OSError, ValueError):
        return {"passed": False, "text": "No automated test result: run tests/test.sh"}
    changed = max(f.stat().st_mtime for d in ("server", "src", "forms", "tests") for f in (root / d).rglob("*") if f.is_file())
    if changed > result["at"]:
        return {"passed": False, "text": "Changed since the last automated tests: run tests/test.sh"}
    return {"passed": result["passed"], "text": f"Automated tests {'passed' if result['passed'] else 'FAILED'} on {time.strftime('%Y-%m-%d %H:%M', time.localtime(result['at']))}"}


def handler(service: Service, port: int, extension: str) -> type[BaseHTTPRequestHandler]:
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.route("GET")

        def do_POST(self) -> None:
            self.route("POST")

        def route(self, method: str) -> None:
            try:
                body = self.body() if method == "POST" else {}
                with service.lock:
                    result = self.dispatch(method, urlsplit(self.path).path, body)
                    if method == "POST":
                        service.save()
            except Refused as exc:
                return self.reply(exc.status, {"detail": str(exc)} | exc.extra)
            except (KeyError, TypeError, ValueError, AttributeError):
                return self.reply(422, {"detail": "Malformed request."})
            self.reply(200, result)

        def body(self) -> dict[str, Any]:
            size = int(self.headers.get("Content-Length") or 0)
            if size > 500_000:
                raise Refused(413, "Too large.")
            data = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
            return data

        def dispatch(self, method: str, path: str, body: dict[str, Any]) -> Any:
            if self.headers.get("Host") not in hosts:
                raise Refused(400, "Invalid host header.")
            if path.startswith("/ext/") and method == "POST":
                return self.extension(path[5:], body)
            self.same_origin(method, path)
            if method == "GET":
                if path == "/":
                    return (HERE / "run.html").read_text()
                if path in PAGE_FILES:
                    return (HERE.parent / PAGE_FILES[path]).read_bytes()
                if path == "/api/run":
                    return service.view()
            elif path == "/api/pair":
                return {"code": service.pair_code()}
            elif path == "/api/runs":
                service.start(body["applications"], body.get("confirmed", []))
                return service.view()
            elif m := re.fullmatch(r"/api/run/(pause|resume|skip|stop|retry|reopen)", path):
                service.control(m[1])
                return service.view()
            elif m := re.fullmatch(r"/api/attempts/(\w+)/approve", path):
                service.approve(m[1])
                return service.view()
            elif m := re.fullmatch(r"/api/attempts/(\w+)/outcome", path):
                service.settle_unknown(m[1], body["submitted"] is True)
                return service.view()
            elif m := re.fullmatch(r"/api/attempts/(\w+)/answer", path):
                service.answer(m[1], dict(body["answers"]))
                return service.view()
            elif m := re.fullmatch(r"/api/attempts/(\w+)/decide", path):
                service.decide(m[1], str(body["key"]), str(body["mark"]), str(body["choice"]))
                return service.view()
            elif m := re.fullmatch(r"/api/attempts/(\w+)/preview/(\w+)", path):
                return service.preview(m[1], m[2])
            elif path == "/api/manual" and body["id"] in fixtures.MANUAL and body["verdict"] in ("Pass", "Fail"):
                service.s["manual"][body["id"]] = body["verdict"]
                return service.view()
            elif m := re.fullmatch(r"/api/applications/(\w+)", path):
                service.change(m[1], body)
                return service.view()
            raise Refused(404, "Not found.")

        def same_origin(self, method: str, path: str) -> None:
            """CareerOps' existing cross-site check, extended to reads. Opening the page itself is a navigation."""
            origin, site = self.headers.get("Origin"), self.headers.get("Sec-Fetch-Site")
            if path in ("/", *PAGE_FILES) and method == "GET":  # no data in either
                return
            if origin and origin != f"http://{self.headers['Host']}" or site not in (None, "same-origin"):
                raise Refused(403, "Cross-site requests are not allowed.")
            if self.headers.get("X-CareerOps-Request") != "1":
                raise Refused(403, "Missing X-CareerOps-Request header.")

        def extension(self, op: str, body: dict[str, Any]) -> Any:
            if self.headers.get("Origin") != f"chrome-extension://{extension}":
                raise Refused(403, "Only the CareerOps extension.")
            if self.headers.get("X-Protocol") != str(PROTOCOL):
                raise Refused(426, "The extension and CareerOps are different versions. Reload the extension.")
            if op == "pair":
                return {"token": service.pair(str(body["code"]), str(body["instance"]))}
            instance = service.authenticate((self.headers.get("Authorization") or "").removeprefix("Bearer "))
            if op == "claim":
                return service.claim(instance)
            if m := re.fullmatch(r"run/(pause|resume|skip|stop|retry|reopen)", op):
                service.control(m[1])
                return {"ok": True}
            if op == "status":
                current = service._current()
                return {"run": service.s["run"], "summary": service.summary(), "attempt": current and service.show(current)}
            if op == "preview":
                if not (current := service._current()):
                    raise Refused(404, "No application is open.")
                return service.preview(current["id"], str(body["kind"]))
            if op in ("tick", "page", "results", "document", "edit", "submit_clicked", "outcome", "lost"):
                return service.attempt_op(op, body, instance)
            raise Refused(404, "Not found.")

        def reply(self, status: int, result: Any) -> None:
            kind, data = ("text/html; charset=utf-8", result.encode()) if isinstance(result, str) else \
                ("application/pdf" if result[:4] == b"%PDF" else "text/css" if result[:4] == b"body" else "text/javascript", result) if isinstance(result, bytes) else ("application/json", json.dumps(result).encode())
            self.send_response(status)
            for name, value in (("Content-Type", kind), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                                ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            if "/ext/tick" not in self.path:
                print(self.command, urlsplit(self.path).path, args[1] if len(args) > 1 else "", flush=True)  # never bodies or queries

    return Handler


if __name__ == "__main__":
    api_port, forms_port, extension_id, state = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
    bind = sys.argv[5] if len(sys.argv) > 5 else "127.0.0.1"
    ThreadingHTTPServer((bind, api_port), handler(Service(state, forms_port), api_port, extension_id)).serve_forever()
