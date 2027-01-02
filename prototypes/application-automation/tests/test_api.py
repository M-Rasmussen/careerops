import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "server"))
import api  # noqa: E402


class Decisions(unittest.TestCase):
    """The run's rules about the applicant's decisions, without a browser."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.service = api.Service(Path(folder.name) / "state.json", 1)
        self.service.start(["a1", "a2"], [])
        self.service.claim("browser")
        self.fields = [{"key": "current-employer", "label": "Current employer", "kind": "text", "required": True, "value": "Fictional Company A", "byUser": False}]

    def page(self, i=0):
        app = self.service.apps[self.service.s["attempts"][i]["app"]]
        read = {"fields": self.fields, "errors": [], "step": "", "canAdvance": False, "posting": {"employer": app["employer"], "position": app["position"]}}
        result = self.service._op_page(self.a(i), {"read": read, "fresh": False, "address": f"http://acorn.localhost:1/jobs/{app['posting']}"})
        self.service.save()  # everything must survive as JSON
        return result

    def a(self, i=0):
        return self.service.s["attempts"][i]

    def edit(self, value):
        self.fields[0] |= {"value": value, "byUser": True}
        self.service._op_edit(self.a(), {"key": "current-employer", "label": "Current employer", "kind": "text", "value": value})
        self.page()

    def decide(self, choice, mark=None):
        self.service.decide(self.a()["id"], "current-employer", mark or self.a()["needs"][0]["mark"], choice)
        return self.page()

    def shown(self, i=0):
        shown = self.service.show(self.a(i))
        return shown["status"], shown["checks"]["clean"]

    def test_a_warning_is_settled_once_and_again_after_a_change(self):
        self.page()
        self.assertEqual(self.shown(), ("Ready to submit", True))
        self.edit("Example Company")
        old = self.a()["needs"][0]["mark"]
        self.assertEqual(self.shown(), ("Review required", False))
        self.decide("keep")
        self.assertEqual(self.shown(), ("Ready to submit", False))  # never the fully verified one
        self.page()
        self.assertEqual(self.a()["needs"], [])  # not asked again
        self.assertEqual(self.service.apps["a1"]["answers"]["current_employer"], "Fictional Company A")
        self.edit("Third Company")
        self.assertEqual(self.shown()[0], "Review required")
        with self.assertRaises(api.Refused):  # a decision about the earlier answer doesn't count for this one
            self.decide("keep", old)
        self.assertEqual(self.decide("prepared")["items"], [{"key": "current-employer", "value": "Fictional Company A", "own": True}])
        self.fields[0]["value"] = "Fictional Company A"
        self.page()
        self.assertEqual(self.shown(), ("Ready to submit", True))

    def test_a_changed_profile_asks_again_and_ends_an_approval(self):
        self.edit("Example Company")
        self.decide("keep")
        self.service.approve(self.a()["id"])
        self.service.change("a1", {"topic": "current_employer", "value": "Fictional Company B"})
        self.page()
        self.assertEqual(self.shown()[0], "Review required")
        self.assertNotEqual(self.a()["approval"], self.service._digest(self.a()))

    def second(self):
        self.service._to(self.a(), "submitted")
        self.service.claim("browser")
        self.fields[0] |= {"value": "", "byUser": False}
        return self.page(1)["items"][0]["value"]

    def test_a_decision_is_for_one_application(self):
        self.edit("Example Company")
        self.decide("keep")
        self.assertEqual(self.second(), "Fictional Company A")

    def test_unless_the_applicant_says_for_this_run(self):
        self.edit("Example Company")
        self.decide("keep_run")
        self.assertEqual(self.second(), "Example Company")
        self.fields[0]["value"] = "Example Company"
        self.page(1)
        self.assertEqual((self.shown(1), self.a(1)["needs"]), (("Ready to submit", False), []))  # not entered or decided twice

    def test_an_answer_to_something_unknown_is_used_again(self):
        for app in self.service.apps.values():
            del app["answers"]["current_employer"]
        self.edit("Example Company")
        self.assertEqual((self.shown(), self.second()), (("Ready to submit", False), "Example Company"))

    def test_submitting_against_a_warning_is_the_applicants_right_and_is_recorded(self):
        self.edit("Example Company")
        self.service._op_submit_clicked(self.a(), {})
        self.assertEqual((self.a()["state"], self.a()["sent"]["open"]), ("submit_clicked", ["Current employer"]))


if __name__ == "__main__":
    unittest.main()
