"""A title is shared, so nobody's form gets to say what it is called (#1375).
No database, no network.

    python -m unittest matinee.test_add

The finding: a member posted /add with the tmdb_id of a film already in the
library and their own name, year, genres and overview in the hidden fields,
and the owner's library then listed "Knives Out" as "Renamed By Another
Member", 1901. Three things stop it, and each has tests here: /add asks TMDB
by id and reads no title field from the form, an import row is filed only
with the preview's signature on it, and store.upsert_title never rewrites a
row that exists.
"""
import json
import os
import re
import unittest
from unittest import mock

os.environ.setdefault("GATEWAY_TOKEN", "")  # no gateway in tests
os.environ.setdefault("MATINEE_ALLOW_NO_GATEWAY", "1")

from fastapi.testclient import TestClient  # noqa: E402

from matinee import app as appmod, store as realstore  # noqa: E402

KNIVES_OUT = 546554
THE_REPRO = {"tmdb_id": str(KNIVES_OUT), "name": "Renamed By Another Member",
             "year": "1901", "overview": "Replaced text", "genres": "Nonsense",
             "poster": "/planted.jpg", "runtime": "1", "kind": "movie"}
FROM_TMDB = {"tmdb_id": KNIVES_OUT, "title": "Knives Out", "type": "movie",
             "genre": "Comedy/Crime", "year": 2019, "overview": "A detective investigates."}


class Add(unittest.TestCase):
    def setUp(self):
        self.store = mock.patch.object(appmod, "store").start()
        self.store.person_by_email.return_value = {"id": "member", "email": "m@x", "name": "Member"}
        self.store.title_by_tmdb.return_value = None
        self.store.upsert_title.return_value = "new-id"
        self.details = mock.patch.object(appmod.tmdb, "fetch_details", return_value=dict(FROM_TMDB)).start()
        self.addCleanup(mock.patch.stopall)
        self.client = TestClient(appmod.app)
        self.h = {"x-platform-user": "m@x", "host": "testserver"}

    def add(self, **form):
        return self.client.post("/add", headers=self.h, data=form, follow_redirects=False)

    def test_the_repro_an_existing_title_is_returned_and_nothing_is_written(self):
        self.store.title_by_tmdb.return_value = "knives-out-id"
        r = self.add(**THE_REPRO)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/title/knives-out-id")
        self.store.upsert_title.assert_not_called()
        self.details.assert_not_called()
        # Their own (empty) review on it is all that is theirs to add.
        self.store.ensure_review.assert_called_once_with("member", "knives-out-id")

    def test_a_new_title_is_what_tmdb_says_not_what_the_form_says(self):
        r = self.add(**THE_REPRO)
        self.assertEqual(r.headers["location"], "/title/new-id")
        self.details.assert_called_once_with(KNIVES_OUT, "movie")
        self.store.upsert_title.assert_called_once_with(
            KNIVES_OUT, "movie", "Knives Out", 2019, ["Comedy", "Crime"],
            None, "A detective investigates.", None)
        sent = repr(self.store.upsert_title.call_args)
        for planted in ("Renamed", "1901", "Replaced", "Nonsense", "planted"):
            self.assertNotIn(planted, sent)

    def test_a_show_is_asked_for_as_a_show(self):
        self.details.return_value = dict(FROM_TMDB, tmdb_id=66732, title="Stranger Things", type="show")
        self.add(tmdb_id="66732", kind="show")
        self.details.assert_called_once_with(66732, "show")
        self.assertEqual(self.store.upsert_title.call_args.args[:3], (66732, "show", "Stranger Things"))

    def test_tmdb_down_or_no_such_id_writes_nothing_and_says_so(self):
        for outcome in (ConnectionError("no route"), None):
            with self.subTest(outcome=outcome):
                self.details.reset_mock(side_effect=True)
                self.details.side_effect = [outcome]
                r = self.add(**THE_REPRO)
                self.assertEqual(r.status_code, 200)
                self.assertIn("get that title from TMDB", r.text)
                self.assertNotIn("Renamed By Another Member", r.text)
                self.store.upsert_title.assert_not_called()
                self.store.ensure_review.assert_not_called()
                self.store.set_review.assert_not_called()

    def test_an_id_that_is_not_one_is_refused(self):
        for bad in ("abc", "0", "-5", "99999999999", "1.5"):
            with self.subTest(tmdb_id=bad):
                self.assertEqual(self.add(tmdb_id=bad, name="X").status_code, 400)
        self.store.upsert_title.assert_not_called()
        self.details.assert_not_called()

    def test_a_bad_id_never_falls_through_to_a_local_title_of_that_name(self):
        self.add(tmdb_id="abc", name="Knives Out", year="2019")
        self.store.upsert_title.assert_not_called()

    def test_by_hand_makes_a_local_title_from_the_name_and_year_only(self):
        r = self.add(name="  Home Video  ", year="1998", kind="show",
                     overview="Planted", genres="Nonsense", poster="/p.jpg", runtime="9")
        self.assertEqual(r.status_code, 303)
        self.store.upsert_title.assert_called_once_with(None, "show", "Home Video", 1998)
        self.details.assert_not_called()

    def test_by_hand_needs_a_name(self):
        self.assertEqual(self.add(name="   ", year="1998").status_code, 400)
        self.assertEqual(self.add(year="1998").status_code, 400)
        self.store.upsert_title.assert_not_called()

    def test_a_file_part_where_text_belongs_is_not_a_500(self):
        for field in ("tmdb_id", "name", "year", "kind", "rating"):
            with self.subTest(field=field):
                r = self.client.post("/add", headers=self.h, follow_redirects=False,
                                     data={"name": "Home Video"} if field != "name" else {},
                                     files={field: ("x.txt", b"planted", "text/plain")})
                self.assertIn(r.status_code, (303, 400))

    def test_a_year_no_column_could_hold_is_dropped(self):
        for year in ("99999999999", "-4", "0"):
            self.add(name="Home Video", year=year)
            self.assertIsNone(self.store.upsert_title.call_args.args[3])

    def test_a_kind_that_is_not_one_is_a_movie(self):
        self.add(name="Home Video", kind="planted")
        self.assertEqual(self.store.upsert_title.call_args.args[1], "movie")

    def test_the_rating_is_still_yours(self):
        self.store.title_by_tmdb.return_value = "knives-out-id"
        self.add(tmdb_id=str(KNIVES_OUT), rating="2")
        self.store.set_review.assert_called_once_with("member", "knives-out-id", 2, False, None)

    def test_the_lookup_is_for_the_kind_asked_for(self):
        """#1399: the film with this number is here, the show isn't. Adding the
        show must not come back with the film."""
        self.store.title_by_tmdb.side_effect = lambda i, k: "the-film" if (i, k) == (KNIVES_OUT, "movie") else None
        self.details.return_value = dict(FROM_TMDB, title="Show 546554", type="show")
        self.store.upsert_title.return_value = "the-show"
        r = self.add(tmdb_id=str(KNIVES_OUT), kind="show")
        self.assertTrue(r.headers["location"].endswith("/title/the-show"))
        self.assertEqual(self.store.upsert_title.call_args.args[:3], (KNIVES_OUT, "show", "Show 546554"))
        r = self.add(tmdb_id=str(KNIVES_OUT), kind="movie")
        self.assertTrue(r.headers["location"].endswith("/title/the-film"))

    def test_the_search_results_post_only_which_title(self):
        hit = {"tmdb_id": 66732, "title": "Stranger Things", "type": "show",
               "genre": "Drama", "year": 2016, "overview": "A town."}
        with mock.patch.object(appmod.tmdb, "search", return_value=[hit]):
            page = self.client.get("/add?q=stranger", headers=self.h).text
        row = page.split('class="rowitem"')[1].split("</form>")[0]
        self.assertEqual(sorted(re.findall(r'name="(\w+)"', row)), ["kind", "rating", "tmdb_id"])
        # It used to post kind=movie for everything: the hits carry `type`.
        self.assertIn('name="kind" value="show"', row)


class ImportRows(unittest.TestCase):
    """A matched row rides through the browser, so it is signed on the way out
    and checked on the way back."""

    ROW = {"tmdb_id": KNIVES_OUT, "name": "Knives Out", "kind": "movie", "year": 2019,
           "genres": ["Comedy", "Crime"], "overview": "A detective investigates.",
           "last": "2026-09-30"}

    def setUp(self):
        self.store = mock.patch.object(appmod, "store").start()
        self.store.person_by_email.return_value = {"id": "member", "email": "m@x", "name": "Member"}
        self.store.title_by_tmdb.return_value = None
        self.store.upsert_title.return_value = "new-id"
        self.addCleanup(mock.patch.stopall)
        self.client = TestClient(appmod.app)
        self.h = {"x-platform-user": "m@x", "host": "testserver"}

    def signed(self, **changed_after_signing):
        row = dict(self.ROW, sig=appmod._sign_row(appmod._import_fields(self.ROW)))
        row.update(changed_after_signing)
        return json.dumps(row)

    def confirm(self, *picks):
        return self.client.post("/import/confirm", headers=self.h, data={"pick": list(picks)})

    def test_a_row_as_the_preview_signed_it_is_filed(self):
        r = self.confirm(self.signed())
        self.assertIn("Filed 1 as seen", r.text)
        self.assertNotIn("left out", r.text)
        self.store.upsert_title.assert_called_once_with(
            KNIVES_OUT, "movie", "Knives Out", 2019, ["Comedy", "Crime"],
            None, "A detective investigates.", None)

    def test_the_watched_day_is_yours_to_change(self):
        self.confirm(self.signed(last="2026-01-02"))
        self.store.upsert_title.assert_called_once()
        self.assertEqual(str(self.store.ensure_review.call_args.args[2]), "2026-01-02")

    def test_any_title_field_changed_after_signing_is_left_out(self):
        for field, value in (("name", "Renamed By Another Member"), ("year", 1901),
                             ("genres", ["Nonsense"]), ("overview", "Replaced text"),
                             ("kind", "show"), ("tmdb_id", 550)):
            with self.subTest(field=field):
                self.store.reset_mock()
                r = self.confirm(self.signed(**{field: value}))
                self.assertIn("Filed 0 as seen", r.text)
                self.assertIn("1 didn't match what the preview showed", r.text)
                self.store.upsert_title.assert_not_called()
                self.store.ensure_review.assert_not_called()

    def test_no_signature_or_somebody_elses_is_left_out(self):
        unsigned = json.dumps(self.ROW)
        r = self.confirm(unsigned, self.signed(sig="0" * 64), self.signed(sig=None),
                         self.signed(sig=["x"]))
        self.assertIn("4 didn't match", r.text)
        self.store.upsert_title.assert_not_called()

    def test_an_unsigned_row_for_a_title_in_the_library_only_marks_it_seen(self):
        self.store.title_by_tmdb.return_value = "knives-out-id"
        r = self.confirm(self.signed(name="Renamed By Another Member", year=1901))
        self.assertIn("Filed 1 as seen", r.text)
        self.store.upsert_title.assert_not_called()
        self.assertEqual(self.store.ensure_review.call_args.args[:2], ("member", "knives-out-id"))
        self.store.title_by_tmdb.assert_called_once_with(KNIVES_OUT, "movie")

    def test_numbers_and_nesting_json_allows_are_not_a_500(self):
        r = self.confirm('{"tmdb_id": 1e999, "name": "x"}', "[" * 100000 + "]" * 100000,
                         '{"tmdb_id": 5, "name": "x", "year": 1e999}')
        self.assertEqual(r.status_code, 200)
        self.store.upsert_title.assert_not_called()

    def test_a_row_survives_the_page_whatever_its_name_holds(self):
        """Signed, drawn by the real template, read back as a browser would."""
        import html
        odd = {"tmdb_id": 7, "name": "  L'Été & \"Us\" <3  ", "kind": "show", "year": None,
               "genres": [], "overview": "", "seconds": 999, "last": None}
        self.store.reviewed_tmdb_ids.return_value = set()
        with mock.patch.object(appmod.netflix, "parse", return_value=([], {})), \
                mock.patch.object(appmod.netflix, "match", return_value=([odd], [], 0)):
            page = self.client.post("/import", headers=self.h,
                                    files={"file": ("v.csv", b"Title\nx\n", "text/csv")}).text
        value = html.unescape(re.search(r"name=\"pick\"[^>]*?\svalue='([^']*)'", page).group(1))
        r = self.confirm(value)
        self.assertIn("Filed 1 as seen", r.text)
        self.store.upsert_title.assert_called_once_with(
            7, "show", "L'Été & \"Us\" <3", None, [], None, None, None)

    def test_the_key_is_not_the_gateway_token_itself(self):
        self.assertNotIn(appmod._ROW_KEY, (b"", appmod.GATEWAY_TOKEN.encode()))
        self.assertEqual(len(appmod._ROW_KEY), 32)


class FakeTitles:
    """store.q and store.x over a list of dicts, for the three statements
    upsert_title makes. The SQL itself runs for real in check_role.py."""

    def __init__(self, rows=()):
        self.rows, self.sql = [dict(r) for r in rows], []

    def q(self, sql, args=(), one=False):
        self.sql.append(sql)
        if "tmdb_id=%s" in sql:
            found = [r for r in self.rows if (r["tmdb_id"], r["kind"]) == tuple(args)]
        else:
            found = [r for r in self.rows if r["tmdb_id"] is None
                     and r["name"].lower() == args[0].lower() and r["year"] == args[1]]
        return ({"id": found[0]["id"]} if found else None) if one else found

    def x(self, sql, args=()):
        self.sql.append(sql)
        if sql.lstrip().startswith("INSERT"):
            cols = ("id", "tmdb_id", "kind", "name", "year", "genres", "runtime", "overview", "poster")
            self.rows.append(dict(zip(cols, args)))
            return 1
        return 1


class StoreNeverRewrites(unittest.TestCase):
    UP = {"id": "up-id", "tmdb_id": 14160, "kind": "movie", "name": "Up", "year": 2009,
          "genres": ["Animation"], "runtime": 96, "overview": "A house.", "poster": "/p.jpg"}

    def fake(self, rows=()):
        db = FakeTitles(rows)
        mock.patch.object(realstore, "q", db.q).start()
        mock.patch.object(realstore, "x", db.x).start()
        self.addCleanup(mock.patch.stopall)
        return db

    def test_an_existing_tmdb_row_keeps_its_id_and_gets_no_insert(self):
        db = self.fake([self.UP])
        tid = realstore.upsert_title(14160, "movie", "Renamed", 1901, ["Nonsense"], 1, "Replaced", "/x.jpg")
        self.assertEqual(tid, "up-id")
        self.assertFalse([s for s in db.sql if "INSERT" in s])

    def test_the_other_kind_with_the_same_number_is_another_title(self):
        """TMDB numbers films and shows separately (#1399)."""
        db = self.fake([self.UP])
        tid = realstore.upsert_title(14160, "show", "Show 14160", 2001)
        self.assertNotEqual(tid, "up-id")
        self.assertEqual([(r["kind"], r["name"]) for r in db.rows], [("movie", "Up"), ("show", "Show 14160")])
        self.assertFalse([s for s in db.sql if "UPDATE" in s])
        self.assertEqual(realstore.title_by_tmdb(14160, "show"), tid)
        self.assertEqual(realstore.title_by_tmdb(14160, "movie"), "up-id")

    def test_no_statement_can_set_a_name_or_a_kind_or_replace_a_value(self):
        """Read off the SQL: the only UPDATE fills a column from its own value
        first, and never names `name`, `kind` or `tmdb_id` on its left."""
        db = self.fake([self.UP])
        realstore.upsert_title(14160, "movie", "Renamed", 1901, ["Nonsense"], 1, "Replaced", "/x.jpg")
        realstore.upsert_title(None, "movie", "Fresh", 2020)
        updates = [s for s in db.sql if "UPDATE" in s]
        self.assertEqual(len(updates), 1)
        sets = re.findall(r"(\w+)\s*=\s*(COALESCE\(\s*(?:NULLIF\()?\s*(\w+)|CASE WHEN (\w+) = '\{\}')",
                          updates[0].split("WHERE")[0])
        self.assertEqual([s[0] for s in sets], ["year", "genres", "runtime", "overview", "poster"])
        for col, _, coalesced, cased in sets:
            self.assertEqual(col, coalesced or cased)      # its own value wins
        self.assertEqual(updates[0].split("WHERE")[0].count("="), len(sets) + 1)  # + genres = '{}'
        for s in db.sql:
            self.assertNotIn("DO UPDATE", s)
            self.assertNotIn("EXCLUDED", s)

    def test_a_local_title_that_exists_gets_no_write_at_all(self):
        """Somebody else's by-hand title: a second request with the same name
        and year used to be able to fill its empty overview."""
        home = {"id": "home-id", "tmdb_id": None, "kind": "movie", "name": "Home Video",
                "year": None, "genres": [], "runtime": None, "overview": None, "poster": None}
        db = self.fake([home])
        tid = realstore.upsert_title(None, "show", "HOME VIDEO", None, ["Planted"], 9, "Planted.", "/p.jpg")
        self.assertEqual(tid, "home-id")
        self.assertFalse([s for s in db.sql if "UPDATE" in s or "INSERT" in s])

    def test_the_fill_is_only_for_a_caller_naming_the_same_kind(self):
        db = self.fake([self.UP])
        seen = []
        mock.patch.object(realstore, "x", lambda sql, args=(): seen.append((sql, args)) or 1).start()
        realstore.upsert_title(14160, "movie", "Up", 2009)
        sql, args = seen[0]
        self.assertTrue(sql.rstrip().endswith("WHERE id=%s AND kind=%s"))
        self.assertEqual(args[-2:], ("up-id", "movie"))

    def test_a_new_title_is_inserted_once(self):
        db = self.fake()
        tid = realstore.upsert_title(14160, "movie", "Up", 2009, ["Animation", ""], 96, "", "")
        self.assertEqual(len(db.rows), 1)
        self.assertEqual(db.rows[0], {"id": tid, "tmdb_id": 14160, "kind": "movie", "name": "Up",
                                      "year": 2009, "genres": ["Animation"], "runtime": 96,
                                      "overview": None, "poster": None})
        self.assertFalse([s for s in db.sql if "UPDATE" in s])

    def test_losing_a_race_lands_on_the_winners_row(self):
        db = self.fake()
        winner = dict(self.UP)

        def x(sql, args=()):
            if sql.lstrip().startswith("INSERT"):
                db.rows.append(winner)     # somebody else's insert got there first
                return 0                   # ON CONFLICT DO NOTHING
            return 1
        mock.patch.object(realstore, "x", x).start()
        self.assertEqual(realstore.upsert_title(14160, "movie", "Up", 2009), "up-id")

    def test_title_by_tmdb(self):
        self.fake([self.UP])
        self.assertEqual(realstore.title_by_tmdb(14160, "movie"), "up-id")
        self.assertIsNone(realstore.title_by_tmdb(1, "movie"))
        self.assertIsNone(realstore.title_by_tmdb(None, "movie"))


if __name__ == "__main__":
    unittest.main()
