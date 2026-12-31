"""Everyone's own streaming services (#275). No database, no network.

    python -m unittest matinee.test_services

The SQL (the migration, and who may read whose) is proved on a real Postgres
by check_role.py. This is what a pick does with the answer, and the routes.
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("GATEWAY_TOKEN", "")  # no gateway in tests
os.environ.setdefault("MATINEE_ALLOW_NO_GATEWAY", "1")

from matinee import blend  # noqa: E402

SERVICES = {"devon": ["Netflix"], "gran": ["Peacock"], "sam": []}
ON = {"Dark": ["Netflix", "Netflix Standard with Ads"],
      "Poker Face": ["Peacock Premium", "Peacock Premium Plus", "Fubo"],
      "Severance": ["Apple TV"], "Heat": []}


class FakeTmdb:
    def __init__(self):
        self.calls = 0

    def find_match(self, name, year, kind):
        return {"tmdb_id": name, "type": kind} if name in ON else None

    def get_watch_providers(self, tmdb_id, kind):
        self.calls += 1
        return {"flatrate": ON[tmdb_id], "rent": ["Apple TV"] if tmdb_id == "Heat" else []}


def row(uid, name, can_rent=False):
    return {"user_id": uid, "name": name, "can_rent": can_rent}


class Picks(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        st = self.st = mock.patch.object(blend, "store").start()
        st.circle.return_value = [{"id": u, "name": u.title()} for u in SERVICES]
        st.taste_profile.return_value = [{"name": "T", "year": 2000, "kind": "movie", "genres": [],
                                          "rating": 4, "notes": None}] * 6
        st.rules_for.return_value = []
        st.seen_by.return_value = set()
        st.saved.return_value = []
        self.services = {u: [row(u, n) for n in ns] for u, ns in SERVICES.items()}
        st.services_for.side_effect = lambda viewer, ids: [r for u in ids for r in self.services[u]]

    def picks(self, viewer, *ids):
        def ask(prompt, schema):
            self.prompt = prompt
            return {"picks": [{"name": n, "kind": "show", "reason": "r", "platform": "Peacock",
                               "scores": [{"id": i, "score": 80} for i in ids]} for n in ON]}
        self.out = blend.recommend(ask, viewer, list(ids), tmdb=FakeTmdb())
        return {p["name"]: p["where"] for p in self.out["picks"]}

    def test_two_people_alone_each_get_their_own(self):
        self.assertEqual(self.picks("devon", "devon"), {"Dark": ["Netflix"]})
        self.assertIn("They can watch on: Netflix.", self.prompt)
        self.assertEqual(self.picks("gran", "gran"), {"Poker Face": ["Peacock"]})
        self.assertIn("They can watch on: Peacock.", self.prompt)

    def test_in_a_group_anybodys_service_counts(self):
        got = self.picks("devon", "devon", "gran")
        self.assertEqual(set(got), {"Dark", "Poker Face"})
        self.assertIn("They can watch on: Netflix, Peacock.", self.prompt)

    def test_a_title_only_they_can_stream_lists_everywhere_not_their_service(self):
        got = self.picks("devon", "devon", "gran")
        self.assertEqual(got["Dark"], ["Netflix"])
        self.assertEqual(got["Poker Face"], ["Fubo", "Peacock Premium"])

    def test_the_models_guess_at_a_service_never_reaches_the_page(self):
        self.picks("devon", "devon", "gran")
        self.assertEqual({p["platform"] for p in self.out["picks"]}, {None})

    def test_no_services_filters_nothing_and_says_so(self):
        got = self.picks("sam", "sam")
        self.assertEqual(got, {"Dark": ["Netflix"], "Poker Face": ["Fubo", "Peacock Premium"],
                               "Severance": ["Apple TV"], "Heat": ["Rent: Apple TV"]})
        self.assertNotIn("They can watch on", self.prompt)
        self.assertEqual(self.out["note"], blend.NO_SERVICES)

    def test_somebody_else_without_services_changes_nothing_and_is_not_mentioned(self):
        self.assertEqual(self.picks("devon", "devon", "sam"), {"Dark": ["Netflix"]})
        self.assertIsNone(self.out["note"])

    def test_the_askers_note_is_the_same_whatever_the_others_have(self):
        self.picks("sam", "sam", "gran")
        with_services = self.out["note"]
        self.services["gran"] = []
        self.picks("sam", "sam", "gran")
        self.assertEqual((with_services, self.out["note"]), (blend.NO_SERVICES,) * 2)

    def test_anybody_who_rents_makes_renting_count(self):
        self.assertNotIn("Heat", self.picks("devon", "devon", "gran"))
        self.services["gran"].append(row("gran", "Digital Rental", True))
        self.assertEqual(self.picks("devon", "devon", "gran")["Heat"], ["Rent: Apple TV"])


class KeptForAGroup(unittest.TestCase):
    MINE = [{"name": "Netflix", "can_rent": False}]

    def setUp(self):
        blend._seen.clear()

    def kept(self, name, audience, mine=None, group=(row("gran", "Peacock"),)):
        r = {"name": name, "kind": "show", "requested_by": "devon", "audience": audience}
        out = blend.kept_availability([r], self.MINE if mine is None else mine, FakeTmdb(), now=0, group=group)[0]
        return out["where"], out["gone"]

    def test_kept_for_me_alone_ignores_what_others_have(self):
        self.assertEqual(self.kept("Poker Face", ["devon"]), ([], True))

    def test_kept_for_a_group_counts_the_groups_services(self):
        self.assertEqual(self.kept("Poker Face", ["devon", "gran"]), (["Fubo", "Peacock Premium"], False))
        self.assertEqual(self.kept("Dark", ["devon", "gran"]), (["Netflix"], False))
        self.assertEqual(self.kept("Severance", ["devon", "gran"]), ([], True))

    def test_no_services_is_never_gone(self):
        self.assertEqual(self.kept("Severance", ["devon"], []), (["Apple TV"], False))


class Matching(unittest.TestCase):
    def test_a_channel_sold_through_a_service_is_not_that_service(self):
        apple = [{"name": "Apple TV"}]
        self.assertEqual(blend._carried(["Starz Apple TV Channel"], apple), [])
        self.assertEqual(blend._carried(["Apple TV Plus"], apple), ["Apple TV"])
        self.assertEqual(blend._carried(["HBO Max Amazon Channel"], [{"name": "HBO Max"}]), ["HBO Max"])

    def test_a_reason_naming_somebody_elses_service_is_dropped(self):
        mine, theirs = [row("devon", "Netflix")], [row("gran", "Sam's Peacock login"), row("gran", "netflix")]
        self.assertEqual(blend._hide_services("It's on Sam's Peacock login.", theirs, mine), "")
        self.assertEqual(blend._hide_services("A Netflix hit.", theirs, mine), "A Netflix hit.")


class Routes(unittest.TestCase):
    """A friend on a lite grant, no admin group: their own list and no other."""

    def setUp(self):
        from fastapi.testclient import TestClient
        from matinee import app
        self.addCleanup(mock.patch.stopall)
        self.st = mock.patch.object(app, "store").start()
        self.st.person_by_email.return_value = {"id": "gran", "email": "g@x", "name": "Gran"}
        self.st.rules.return_value = []
        self.st.platforms.return_value = [{"name": "Peacock", "active": True, "monthly_cost": 7.99,
                                           "can_rent": False}]
        self.c = TestClient(app.app)
        self.h = {"x-platform-user": "g@x", "origin": "http://testserver"}

    def post(self, path="/settings/platform", **data):
        return self.c.post(path, headers=self.h, data=data, follow_redirects=False)

    def test_settings_shows_your_own_with_controls(self):
        r = self.c.get("/settings", headers=self.h)
        self.st.platforms.assert_called_once_with("gran")
        self.assertIn('name="name" value="Peacock"', r.text)
        self.assertIn("Remove Peacock", r.text)

    def test_an_empty_list_says_what_to_do(self):
        self.st.platforms.return_value = []
        self.assertIn("Open Add a Service", self.c.get("/settings", headers=self.h).text)

    def test_saving_and_removing_are_for_the_person_asking_whatever_the_form_says(self):
        r = self.post(name=" Hulu ", active="on", monthly_cost="9.99", user_id="devon")
        self.assertEqual(r.status_code, 303)
        self.st.set_platform.assert_called_once_with("gran", "Hulu", True, 9.99, False)
        r = self.post("/settings/platform/drop", name="Hulu", user_id="devon")
        self.assertEqual(r.status_code, 303)
        self.st.drop_platform.assert_called_once_with("gran", "Hulu")

    def test_bad_input_is_a_sentence_not_a_500(self):
        for data in ({"name": ""}, {"name": "!!!"}, {"name": "x" * 61}, {},
                     *({"name": "Hulu", "monthly_cost": c} for c in ("abc", "-1", "nan", "inf", "1e9"))):
            r = self.post(**data)
            self.assertEqual(r.status_code, 400, data)
            self.assertIn('role="alert">Enter the', r.text)
        self.st.set_platform.assert_not_called()

    def test_the_list_has_a_limit_but_editing_still_works(self):
        self.st.platforms.return_value = [{"name": "S%d" % i, "active": True, "monthly_cost": 0,
                                           "can_rent": False} for i in range(30)]
        self.assertEqual(self.post(name="Hulu").status_code, 400)
        self.st.set_platform.assert_not_called()
        self.assertEqual(self.post(name="s3").status_code, 303)

    def test_another_origin_is_refused(self):
        self.h["origin"] = "https://evil.example"
        self.assertEqual(self.post(name="Hulu").status_code, 403)
        self.assertEqual(self.post("/settings/platform/drop", name="Hulu").status_code, 403)
        self.st.set_platform.assert_not_called()
        self.st.drop_platform.assert_not_called()


if __name__ == "__main__":
    unittest.main()
