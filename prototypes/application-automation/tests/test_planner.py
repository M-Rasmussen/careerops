import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "server"))
import fixtures  # noqa: E402
import planner  # noqa: E402

APP = fixtures.load(1)["a1"]


def field(label, kind="text", value="", required=False, by_user=False, **extra):
    return {"key": planner.norm(label).replace(" ", "-"), "label": label, "kind": kind, "value": value, "required": required, "byUser": by_user, **extra}


def plan(*fields, edits=None, failed=None, ack=(), advance=False, app=None, **more):
    return planner.plan({"fields": list(fields), "canAdvance": advance}, app or APP, edits or {}, failed or {}, set(ack), **more)


def judged(f, **given):
    """(status, reason or detail, choices) of one field."""
    p = plan(f, **given)
    return p["rows"][0]["status"], p["rows"][0]["detail"], p["needsYou"][0]["choices"] if p["needsYou"] else None


class Planner(unittest.TestCase):
    def test_documents_go_first_and_alone(self):
        p = plan(field("First name"), field("Résumé", "file"))
        self.assertEqual([i["key"] for i in p["items"]], ["resume"])

    def test_a_value_the_site_overwrote_is_corrected(self):
        self.assertEqual(plan(field("First name", value="ROBIN E."))["items"], [{"key": "first-name", "value": "Robin"}])

    def test_the_applicants_own_entry_and_clearing_win(self):
        self.assertEqual(plan(field("First name", value="Rob", by_user=True))["items"], [])
        p = plan(field("Email", by_user=True, required=True))
        self.assertEqual((p["items"], p["next"]), ([], "needs_you"))

    def test_an_edit_survives_a_reload(self):
        self.assertEqual(plan(field("First name"), edits={"first-name": "Rob"})["items"][0]["value"], "Rob")
        self.assertEqual(plan(field("First name"), edits={"first-name": ""})["next"], "ready")

    def test_an_edit_the_site_overwrote_is_put_back(self):
        self.assertEqual(plan(field("Phone", value="5550000", by_user=True), edits={"phone": "123"})["items"], [{"key": "phone", "value": "123", "own": True}])

    def test_the_applicants_own_file_is_never_replaced(self):
        self.assertEqual(plan(field("Resume", "file", value="mine.pdf"), edits={"resume": "mine.pdf"})["items"], [])
        self.assertEqual(plan(field("Resume", "file", value="other.pdf", by_user=True))["items"], [])
        p = plan(field("Resume", "file"), edits={"resume": "mine.pdf"})
        self.assertEqual((p["items"], p["next"]), ([], "needs_you"))

    def test_declarations_and_secrets_are_never_filled(self):
        for label in ("I certify this is true", "Social security number", "Signature", "I agree to the terms"):
            f = field(label, "checkbox", required=True)
            for edits in ({}, {f["key"]: None}):
                self.assertEqual((plan(f, edits=edits)["items"], plan(f, edits=edits)["next"]), ([], "needs_you"), label)
            self.assertTrue(planner.sensitive(label))

    def test_unfamiliar_questions_are_never_guessed(self):
        self.assertEqual(plan(field("What is your favourite colour?", required=True))["needsYou"][0]["reason"], "No approved answer")
        self.assertEqual(plan(field("What is your favourite colour?"))["next"], "ready")

    def test_options_match_exactly_or_by_an_approved_equivalent(self):
        self.assertEqual(plan(field("Gender", "select", options=["Male", "Female"]))["items"][0]["value"], "Female")
        self.assertEqual(plan(field("School", "select", options=["Fictional State University, Online"], required=True))["next"], "needs_you")

    def test_an_answer_that_is_too_long_is_not_cut(self):
        self.assertEqual(plan(field("City", maxLength=5, required=True))["next"], "needs_you")

    def test_failed_and_unsupported_fields_go_to_the_applicant(self):
        self.assertEqual(plan(field("City"), failed={"city": "x"})["next"], "needs_you")
        stars = field("Rate your SQL", "unsupported", required=True)
        self.assertEqual(plan(stars)["next"], "needs_you")
        self.assertEqual(plan(stars, ack=["rate-your-sql"], advance=True)["next"], "advance")

    def checks(self, *fields, errors=None, documents=(), complete=True, **given):
        return planner.checklist(plan(*fields, **given)["rows"], errors or {}, documents, complete)

    def line(self, checks, name):
        return next(x["status"] for x in checks["lines"] if x["name"] == name)

    def test_only_what_the_page_shows_is_verified(self):
        right, empty = field("Email", value="robin@example.com", required=True), field("Phone")
        self.assertTrue(self.checks(right)["clean"])
        checks = self.checks(right, empty)  # not entered yet
        self.assertEqual((self.line(checks, "Personal information"), checks["text"]), ("unverified", "1 unverified, 1 verified"))
        self.assertEqual(self.line(self.checks(field("Phone"), failed={"phone": "x"}), "Personal information"), "failed")

    def test_an_answer_resting_on_the_applicants_word_is_never_shown_as_verified(self):
        stars, heard = field("Rate your SQL", "unsupported", required=True, by_user=True), field("How did you hear about us?", value="fun", required=True, by_user=True)
        for f in (stars, heard):
            checks = self.checks(f)
            self.assertEqual((plan(f)["next"], checks["clear"], checks["clean"], self.line(checks, "Required fields")), ("ready", True, False, "provided"))

    def test_what_the_site_filled_in_needs_a_decision_only_when_required(self):
        self.assertEqual(judged(field("Notice period", value="Two weeks", required=True))[::2], ("unverified", ["keep"]))
        self.assertEqual(judged(field("Notice period", value="Two weeks"))[::2], ("unverified", None))

    def test_facts_are_compared_with_my_profile(self):
        for label, right, wrong in (("Current employer", "fictional company a", "Example Company"), ("Years of Python experience", "6 years", "8"),
                                    ("Phone", "(555) 010-0199", "555 010 0100"), ("School", "Fictional State University", "Example College"),
                                    ("Email", "robin@example.com", "robin@example.org")):
            self.assertEqual(judged(field(label, value=right, by_user=True)), ("verified", "Agrees with My Profile", None), label)
            self.assertEqual(judged(field(label, value=wrong, by_user=True))[:2], ("conflict", "Differs from My Profile"), label)
        self.assertEqual(judged(field("Earliest start date", "date", value="2028-01-01", by_user=True)), ("conflict", "Differs from your saved answer", ["prepared", "keep"]))
        self.assertEqual(judged(field("Preferred office", value="Springfield South", by_user=True), refused={"preferred-office"})[0], "provided")  # asked already
        self.assertEqual(judged(field("School", value="Example College", by_user=True), refused={"school"})[0], "conflict")
        self.assertEqual(judged(field("Gender", "select", value="Male", by_user=True, options=["Male", "Female"])), ("provided", "Completed by you", None))

    def test_a_decision_holds_for_exactly_one_answer_question_and_fact(self):
        f = field("Current employer", value="Example Company", required=True, by_user=True)
        need = plan(f)["needsYou"][0]
        self.assertEqual((need["shown"], need["expected"]), ("Example Company", "Fictional Company A"))
        kept = {f["key"]: need["mark"]}
        self.assertEqual(judged(f, kept=kept), ("confirmed", "You kept this. Differs from My Profile", None))
        checks = self.checks(f, kept=kept)
        self.assertEqual((checks["clear"], checks["clean"]), (True, False))
        self.assertEqual(judged(f | {"value": "Another Company"}, kept=kept)[0], "conflict")
        self.assertEqual(judged(f | {"label": "Current company"}, kept=kept)[0], "conflict")
        self.assertEqual(judged(f, kept=kept, app=APP | {"answers": APP["answers"] | {"current_employer": "Fictional Company B"}})[0], "conflict")
        self.assertEqual(judged(f, kept=kept, app=APP | {"answers": APP["answers"] | {"current_employer": "Example Company"}})[0], "verified")

    def test_format_and_doubtful_answers(self):
        self.assertEqual(judged(field("Email", value="robin@", by_user=True)), ("attention", "This isn't an email address", []))  # nothing to keep: the site refuses it
        self.assertEqual(judged(field("How did you hear about us?", value="asdf", by_user=True))[::2], ("attention", ["keep"]))
        app = APP | {"others": ["Birchwood Labs"]}
        why = field("Why do you want to work here?", "textarea", value="I have always admired Birchwood Labs.", by_user=True)
        self.assertEqual(judged(why, app=app)[:2], ("attention", "This names another employer: Birchwood Labs"))
        self.assertEqual(judged(why | {"value": "I admire what you do."}, app=app)[0], "provided")
        self.assertEqual(judged(why | {"value": why["value"], "byUser": False}, app=app | {"custom": {planner.norm(why["label"]): why["value"]}})[0], "attention")  # prepared ones too

    def test_attached_documents_are_recognized_by_their_contents(self):
        letter, resume = APP["documents"]["cover_letter"], APP["documents"]["resume"]
        app = APP | {"known": {letter["sha256"]: {"kind": "cover_letter", "employer": "Acorn Analytics"}, resume["sha256"]: {"kind": "resume", "employer": "Acorn Analytics"},
                               "b" * 64: {"kind": "cover_letter", "employer": "Birchwood Labs"}}}
        f = field("Cover letter", "file", value=letter["name"], by_user=True)
        self.assertEqual(judged(f, app=app, files={f["key"]: letter["sha256"]})[0], "verified")
        self.assertEqual(judged(f, app=app, files={f["key"]: "c" * 64}), ("attention", "CareerOps doesn't know this file", ["prepared", "keep"]))  # the right name proves nothing
        self.assertEqual(judged(f, app=app, files={f["key"]: "b" * 64})[:2], ("conflict", "This is the cover letter prepared for Birchwood Labs"))
        self.assertEqual(judged(f, app=app, files={f["key"]: resume["sha256"]})[:2], ("conflict", "This is the résumé prepared for Acorn Analytics"))
        p = plan(f, app=app, files={f["key"]: "c" * 64}, restore={f["key"]})
        self.assertEqual(p["items"], [{"key": f["key"], "document": {"kind": "cover_letter", "name": letter["name"], "sha256": letter["sha256"]}, "own": True}])
        old = field("Cover letter", "file", value=letter["name"])  # we attached an earlier version of it
        self.assertEqual(plan(old, files={old["key"]: "d" * 64})["next"], "fill")

    def test_cover_letters_optional_required_not_taken_and_unknown(self):
        app = APP | {"documents": {"resume": APP["documents"]["resume"]}}
        optional = field("Cover letter", "file")
        self.assertEqual((judged(optional, app=app)[0], plan(optional, app=app)["next"], self.checks(optional, app=app)["clear"]), ("skipped", "ready", True))
        self.assertEqual(judged(optional | {"required": True}, app=app)[0], "missing")
        def letter(**given):
            return next(x for x in self.checks(field("Email", value="robin@example.com"), documents={"cover_letter"}, **given)["lines"] if x["name"] == "Cover letter")
        self.assertIn("isn't sent", letter()["detail"])
        self.assertIn("Not known", letter(complete=False)["detail"])

    def test_optional_extras_stay_empty_without_a_warning(self):
        for label in ("Desired salary", "References"):
            self.assertEqual(judged(field(label))[::2], ("skipped", None))
        self.assertEqual(plan(field("Desired salary", required=True))["items"][0]["value"], "100000")
        ticked = field("Join our talent community", "checkbox", value="yes")
        self.assertEqual(plan(ticked)["items"], [{"key": ticked["key"], "value": ""}])
        self.assertEqual(judged(ticked | {"byUser": True})[0], "provided")

    def test_optional_blanks_are_shown_and_do_not_block(self):
        f = field("Are you a veteran?", "select", options=["Yes", "No"])
        checks = self.checks(f)
        self.assertEqual((plan(f)["next"], checks["clean"], checks["details"][0]["status"]), ("ready", True, "skipped"))
        self.assertIn("left blank", checks["details"][0]["detail"])

    def test_a_declaration_the_site_ticked_itself_needs_the_applicant(self):
        self.assertEqual(plan(field("I agree to the terms", "checkbox", value="yes"))["next"], "needs_you")

    def test_a_site_message_is_never_green(self):
        ok = field("Email", value="robin@example.com")
        self.assertEqual(self.line(self.checks(ok, errors={"Bad": True}), "Messages from the site"), "failed")
        self.assertFalse(self.checks(ok, errors={"Bad": False})["clean"])

    def test_corrections_are_carried_by_meaning_and_sensitive_values_are_not_shown(self):
        carried = {"phone": {"value": "123", "from": "Acorn", "attempt": "x", "status": "confirmed"}}
        p = planner.plan({"fields": [field("Mobile phone"), field("City")], "canAdvance": False}, APP, {}, {}, set(), carried)
        self.assertEqual({i["key"]: i["value"] for i in p["items"]}, {"mobile-phone": "123", "city": "Springfield"})
        for topic in ("work_authorized", "needs_sponsorship", "start_date", "work_modes", "office", "gender", "veteran"):
            self.assertNotIn(topic, planner.CARRIED)
        self.assertNotIn("Yes", str(plan(field("Are you a veteran?", value="Yes"))["rows"]))


if __name__ == "__main__":
    unittest.main()
