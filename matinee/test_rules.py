"""Hard rules with a number in them (#1376).

"Nothing longer than" and "Nothing made before" took any text, and the blend
ran int() on it, so one person's "2 hours" turned /recommend into a 500 for
everyone who picked with them. Now the value is checked on save, and a row
saved before the check is skipped instead of read.
"""
import datetime
import os
import unittest
from unittest import mock

os.environ.setdefault("GATEWAY_TOKEN", "")  # no gateway in tests
os.environ.setdefault("MATINEE_ALLOW_NO_GATEWAY", "1")

from matinee import blend  # noqa: E402

THIS_YEAR = datetime.date.today().year


class CheckOnSave(unittest.TestCase):
    def test_whole_numbers_in_range_are_kept(self):
        self.assertEqual(blend.check_rule("max_runtime", " 120 "), ("120", None))
        self.assertEqual(blend.check_rule("max_runtime", "1"), ("1", None))
        self.assertEqual(blend.check_rule("max_runtime", "600"), ("600", None))
        self.assertEqual(blend.check_rule("min_year", "1880"), ("1880", None))
        self.assertEqual(blend.check_rule("min_year", str(THIS_YEAR)), (str(THIS_YEAR), None))

    def test_anything_else_is_refused_with_the_range(self):
        for kind, bad in [("max_runtime", "abc"), ("max_runtime", "-5"),
                          ("max_runtime", "0"), ("max_runtime", "601"),
                          ("max_runtime", "2 hours"), ("max_runtime", "90.5"),
                          ("max_runtime", ""), ("min_year", "1879"),
                          ("min_year", str(THIS_YEAR + 1)), ("min_year", "nineties")]:
            value, problem = blend.check_rule(kind, bad)
            self.assertIsNone(value, (kind, bad))
            self.assertIn("whole number", problem)
        self.assertIn("1 to 600", blend.check_rule("max_runtime", "abc")[1])
        self.assertIn("1880 to %d" % THIS_YEAR, blend.check_rule("min_year", "abc")[1])

    def test_text_rules_need_text_and_unknown_kinds_are_refused(self):
        self.assertEqual(blend.check_rule("never_genre", " Horror "), ("Horror", None))
        self.assertIsNone(blend.check_rule("never_keyword", "  ")[0])
        self.assertIsNone(blend.check_rule("max_rating", "5")[0])


class OldRowsCantBreakPicks(unittest.TestCase):
    PICKS = [{"name": "Long", "runtime": 180, "year": 1950, "scores": {}},
             {"name": "Short", "runtime": 90, "year": 2020, "scores": {}}]

    def test_unreadable_values_are_skipped(self):
        kept = blend.filter_vetoes(self.PICKS, [
            {"kind": "max_runtime", "value": "abc"},
            {"kind": "max_runtime", "value": "-5"},
            {"kind": "min_year", "value": "2 hours"}])
        self.assertEqual([p["name"] for p in kept], ["Long", "Short"])

    def test_a_good_rule_still_applies_next_to_a_bad_one(self):
        kept = blend.filter_vetoes(self.PICKS, [
            {"kind": "max_runtime", "value": "2 hours"},
            {"kind": "max_runtime", "value": "120"},
            {"kind": "min_year", "value": "abc"}])
        self.assertEqual([p["name"] for p in kept], ["Short"])

    def test_the_model_is_not_told_an_unreadable_rule(self):
        prompt = blend.build_prompt(
            [{"id": "d", "label": "D", "profile": []}],
            [{"kind": "max_runtime", "value": "abc"}, {"kind": "min_year", "value": "1990"}],
            [], [], 5, False)
        self.assertNotIn("abc", prompt)
        self.assertIn("nothing made before 1990", prompt)


class SettingsRoute(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from matinee import app
        self.addCleanup(mock.patch.stopall)
        self.st = mock.patch.object(app, "store").start()
        self.st.person_by_email.return_value = {"id": "u1", "email": "d@x", "name": "D"}
        self.st.rules.return_value = []
        self.st.platforms.return_value = []
        self.c = TestClient(app.app)
        self.h = {"x-platform-user": "d@x", "origin": "http://testserver"}

    def post(self, kind, value):
        return self.c.post("/settings/rule", headers=self.h,
                           data={"kind": kind, "value": value}, follow_redirects=False)

    def test_a_good_number_is_saved(self):
        r = self.post("max_runtime", "120")
        self.assertEqual(r.status_code, 303)
        self.st.add_rule.assert_called_once_with("u1", "max_runtime", "120")

    def test_a_bad_number_is_refused_and_the_page_says_so(self):
        r = self.post("max_runtime", "abc")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Enter minutes as a whole number from 1 to 600.", r.text)
        self.st.add_rule.assert_not_called()
        r = self.post("min_year", "1700")
        self.assertIn("from 1880 to %d" % THIS_YEAR, r.text)
        self.st.add_rule.assert_not_called()

    def test_number_kinds_use_number_fields(self):
        r = self.c.get("/settings", headers=self.h)
        self.assertEqual(r.status_code, 200)
        self.assertIn('value="max_runtime"', r.text)
        self.assertIn('min="1" max="600"', r.text)
        self.assertIn('min="1880" max="%d"' % THIS_YEAR, r.text)
        self.assertEqual(r.text.count('type="number"'), 2)

    def test_an_old_bad_row_is_marked_as_skipped(self):
        self.st.rules.return_value = [{"kind": "max_runtime", "value": "2 hours"},
                                      {"kind": "min_year", "value": "1990"}]
        r = self.c.get("/settings", headers=self.h)
        self.assertEqual(r.text.count("Not a whole number in range, so it's skipped"), 1)


if __name__ == "__main__":
    unittest.main()
