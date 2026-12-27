"""repair.py's kind check (#1399): a row filed as the wrong kind is put right
only when TMDB's other title with that number has the row's name.

    python -m unittest matinee.test_repair

No network and no database: tmdb and store are fakes.
"""
import contextlib
import io
import unittest
from unittest import mock

from matinee import repair

# What TMDB calls number 7 and number 8, as each kind.
TMDB = {(7, "movie"): "Alpha", (7, "show"): "Beta", (8, "movie"): "Gamma",
        (9, "show"): "\u5225\u306e\u756a\u7d44"}


class FixKinds(unittest.TestCase):
    def run_it(self, *rows, write=True, twin=None, down=False):
        self.store = mock.patch.object(repair, "store").start()
        self.store.q.return_value = [dict(zip(("id", "tmdb_id", "kind", "name"), r)) for r in rows]
        self.store.title_by_tmdb.return_value = twin

        def details(tmdb_id, kind):
            if down:
                raise ConnectionError("down")
            name = TMDB.get((tmdb_id, kind))
            return {"title": name} if name else None
        mock.patch.object(repair.tmdb, "fetch_details", side_effect=details).start()
        self.addCleanup(mock.patch.stopall)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            did, self.twins = repair.fix_kinds(write)
        return did, out.getvalue(), [c.args[1] for c in self.store.x.call_args_list]

    def test_a_right_row_is_left_alone(self):
        self.assertEqual(self.run_it(("a", 7, "movie", "ALPHA"), ("b", 7, "show", "Beta")), (0, "", []))

    def test_a_row_with_the_other_kinds_name_is_moved_to_it(self):
        did, out, writes = self.run_it(("a", 7, "show", "Alpha"), ("c", 8, "show", "Gamma"))
        self.assertEqual((did, writes), (2, [("movie", "a"), ("movie", "c")]))

    def test_a_dry_run_writes_nothing(self):
        did, out, writes = self.run_it(("a", 7, "show", "Alpha"), write=False)
        self.assertEqual((did, writes), (1, []))
        self.assertIn("show -> movie", out)

    def test_a_name_that_is_neither_kinds_is_reported_not_guessed(self):
        did, out, writes = self.run_it(("a", 7, "show", "Renamed Since"))
        self.assertEqual((did, writes), (0, []))
        self.assertIn("NOT CHECKED", out)

    def test_a_twin_is_reported_and_no_unique_rule_is_hit(self):
        did, out, writes = self.run_it(("a", 7, "show", "Alpha"), twin="real-alpha")
        self.assertEqual((did, writes), (0, []))
        self.assertEqual(self.twins, 1)
        # The old row holds the ratings, so it is the one to keep.
        self.assertIn("keep=a drop=real-alpha", out)

    def test_a_name_with_no_latin_letters_never_matches(self):
        """Two Japanese titles both compare as "", which is not the same name."""
        did, out, writes = self.run_it(("a", 9, "movie", "\u6620\u753b"))
        self.assertEqual((did, writes), (0, []))
        self.assertIn("NOT CHECKED", out)

    def test_tmdb_down_changes_nothing(self):
        did, out, writes = self.run_it(("a", 7, "show", "Alpha"), down=True)
        self.assertEqual((did, writes), (0, []))


if __name__ == "__main__":
    unittest.main()
