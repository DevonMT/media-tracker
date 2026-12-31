"""Nobody's address reaches another person (#1207). No database, no network.

    python -m unittest matinee.test_names

The estate rule (#763, the platform's names.ts): other people are shown by
their name, then their username, then "somebody", never their email address.
/circle used to print a friend's address under their name.

Three layers, because each one alone can be undone by one careless line:
  - the rule itself (names.py),
  - the source: no query that reads another person selects an address, and no
    template prints one,
  - the pages: render /circle, / and a title page through the real store
    functions over a fake database that hands back an address anyway, and
    look for it.
"""
import ast
import os
import re
import unittest
from unittest import mock

os.environ.setdefault("GATEWAY_TOKEN", "")  # no gateway in tests
os.environ.setdefault("MATINEE_ALLOW_NO_GATEWAY", "1")

from matinee import blend, names, store  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(HERE, "templates")

# The only functions that may read "user".email: each is about the person
# asking (the identity header), or turns an address somebody typed into an id.
READS_OWN_ADDRESS = {("store.py", "_asker"), ("store.py", "person_by_email"),
                     ("store.py", "user_id_by_email"), ("migrate.py", "owner_id")}
# check_role.py's GRANTS copies the platform's column grant on "user" (approles.ts MATINEE, #1284),
# which names email so the lookups above can run as Matinee's role. It grants; it reads nothing.
GRANTS_AN_ADDRESS = {("check_role.py", "<module>")}
# A whole user row carries the address whatever the caller meant to use.
WHOLE_USER_ROW = re.compile(r'\bu\.\*|"user"\.\*|SELECT\s+\*\s+FROM\s+"user"', re.I)
# Template lists whose rows are people: none may be printed whole.
PEOPLE_LISTS = {"shared", "friends", "counted", "circle", "others", "reviews"}
# The ones that read other people, and so must use the shown name.
READS_OTHERS = {"circle", "friends_not_yet_shared", "shared_by_me", "reviews_of"}


class TheRule(unittest.TestCase):
    def test_name_then_username_then_somebody(self):
        self.assertEqual(names.shown_name({"name": "Amy", "username": "amy1"}), "Amy")
        self.assertEqual(names.shown_name({"name": None, "username": "zed"}), "zed")
        self.assertEqual(names.shown_name({"name": "  ", "username": ""}), "somebody")
        self.assertEqual(names.shown_name({}), "somebody")
        self.assertEqual(names.shown_name(None), "somebody")

    def test_an_address_as_a_name_counts_as_missing(self):
        self.assertEqual(names.shown_name({"name": "pal@example.com", "username": "pal"}), "pal")
        self.assertEqual(names.shown_name({"name": "a@b", "username": "c@d"}), "somebody")

    def test_the_address_is_never_a_fallback_for_someone_else(self):
        self.assertEqual(names.shown_name({"email": "pal@example.com"}), "somebody")

    def test_trimmed(self):
        self.assertEqual(names.shown_name({"name": "  Amy "}), "Amy")

    def test_your_own_name_may_fall_back_to_your_address(self):
        self.assertEqual(names.own_name({"email": "me@example.com"}), "me@example.com")
        self.assertEqual(names.own_name({"name": "Dev", "email": "me@example.com"}), "Dev")


def _functions(path):
    src = open(path, encoding="utf-8").read()
    return {n.name: ast.get_source_segment(src, n)
            for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}


def _strings_by_function(path):
    """(top-level function name or "<module>", string) for every string in a file."""
    tree = ast.parse(open(path, encoding="utf-8").read())
    for node in tree.body:
        owner = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else "<module>"
        for c in ast.walk(node):
            if isinstance(c, ast.Constant) and isinstance(c.value, str):
                yield owner, c.value


def _app_sources():
    return sorted(f for f in os.listdir(HERE)
                  if f.endswith(".py") and not f.startswith("test_"))


class TheSource(unittest.TestCase):
    def test_only_the_askers_own_lookups_read_an_address(self):
        for fname in _app_sources():
            for owner, text in _strings_by_function(os.path.join(HERE, fname)):
                if WHOLE_USER_ROW.search(text):
                    self.fail("%s %s reads a whole user row, address and all: %r"
                              % (fname, owner, text[:80]))
                if (re.search(r"\bselect\b", text, re.I) and re.search(r"\bemail\b", text, re.I)
                        and (fname, owner) not in READS_OWN_ADDRESS | GRANTS_AN_ADDRESS):
                    self.fail("%s %s reads an address. Another person is shown by "
                              "name or username (names.py), never their email." % (fname, owner))

    def test_the_people_queries_read_name_and_username(self):
        fns = _functions(os.path.join(HERE, "store.py"))
        for name in READS_OTHERS:
            self.assertIn("u.username", fns[name], name)
            self.assertNotIn("u.email", fns[name], name)

    def test_only_circle_looks_up_the_asker(self):
        fns = _functions(os.path.join(HERE, "store.py"))
        users = [n for n, body in fns.items() if n != "_asker" and "_asker(" in body]
        self.assertEqual(users, ["circle"])
        for fname in _app_sources():
            if fname == "store.py":
                continue
            text = open(os.path.join(HERE, fname), encoding="utf-8").read()
            self.assertFalse("_asker" in text or "store.person(" in text,
                             "%s looks somebody up by id with their address" % fname)

    def test_no_template_prints_an_address(self):
        expr = re.compile(r"({{.*?}}|{%.*?%})", re.S)
        for fname in sorted(os.listdir(TEMPLATES)):
            text = open(os.path.join(TEMPLATES, fname), encoding="utf-8").read()
            for m in expr.finditer(text):
                if re.search(r"email", m.group(0), re.I):
                    self.fail("%s prints an address: %s. Show people by `shown` "
                              "(names.shown_name)." % (fname, m.group(0)))

    def test_no_template_prints_a_whole_person(self):
        """`{{ p }}` or `{{ p | tojson }}` prints every column a row has."""
        for fname in sorted(os.listdir(TEMPLATES)):
            text = open(os.path.join(TEMPLATES, fname), encoding="utf-8").read()
            rows = set(re.findall(r"{%-?\s*for\s+(\w+)\s+in\s+(\w+)", text))
            people = {var for var, lst in rows if lst in PEOPLE_LISTS}
            for m in re.finditer(r"{{-?\s*(\w+)\s*(\|[^}]*)?-?}}", text):
                if m.group(1) in people:
                    self.fail("%s prints a whole person: %s" % (fname, m.group(0)))
            for m in re.finditer(r"{{-?\s*(\w+)(\.\w+)*\s*\|\s*tojson", text):
                self.fail("%s prints a whole row as JSON: %s. Build the dict "
                          "with the fields it needs." % (fname, m.group(0)))


# ── a fake database that hands back addresses anyway ────────────────────────

ME = {"id": "me", "email": "me@example.com", "name": "Dev", "username": None}

# Every row carries an address, as if a query had selected one: whatever the
# SQL says, none of these may reach a page.
PEOPLE = [
    {"id": "pal", "name": None, "username": None, "email": "pal@example.com"},
    {"id": "goog", "name": "goog@example.com", "username": " ", "email": "goog@example.com"},
    {"id": "zed", "name": None, "username": "zed", "email": "zed@example.com"},
    {"id": "amy", "name": "Amy", "username": "amy1", "email": "amy@example.com"},
]
TITLE = {"id": "t1", "tmdb_id": 329865, "kind": "movie", "name": "Arrival", "year": 2016,
         "genres": ["Drama"], "runtime": 116, "overview": "Linguists meet visitors.",
         "poster": None}


def _people(**extra):
    return [{**p, "icon": None, "accent": None, **extra} for p in PEOPLE]


def fake_q(sql, args=(), one=False):
    s = " ".join(sql.split())
    if 'FROM "user" WHERE lower(email)' in s and s.startswith("SELECT id FROM"):
        out = None if args and args[0] == "nobody@example.com" else {"id": "pal"}
    elif 'FROM "user" WHERE' in s:
        out = dict(ME)
    elif "FROM profile WHERE user_id" in s:
        out = None
    elif "count(*) AS n FROM review" in s:
        out = {"n": 7}
    elif "u.id = s.owner_id" in s:
        out = _people(visibility="open", reviews=4)
    elif "FROM friendship f" in s:
        out = _people()
    elif "u.id = s.viewer_id" in s:
        out = _people(visibility="blend", created_at=None)
    elif 'FROM review r JOIN "user" u' in s:
        out = [{**p, "rating": 4, "liked": True, "notes": None, "source": None}
               for p in [ME] + PEOPLE]
    elif "FROM title WHERE id" in s:
        out = dict(TITLE)
    else:
        out = None if one else []
    if one and isinstance(out, list):
        return out[0] if out else None
    return out


def client():
    from fastapi.testclient import TestClient
    from matinee import app
    return TestClient(app.app)


HEADERS = {"x-platform-user": "me@example.com", "x-platform-variant": "full",
           "origin": "http://testserver"}


class ThePages(unittest.TestCase):
    def setUp(self):
        mock.patch.object(store, "q", side_effect=fake_q).start()
        mock.patch.object(store, "x").start()
        self.addCleanup(mock.patch.stopall)

    def assert_nobodys_address(self, body):
        found = re.findall(r"[\w.+-]+@example\.com", body)
        self.assertEqual(found, [], "an address reached the page")

    def test_circle(self):
        r = client().get("/circle", headers=HEADERS)
        self.assertEqual(r.status_code, 200)
        self.assert_nobodys_address(r.text)
        for shown in ("Amy", "zed", "somebody"):
            self.assertIn(shown, r.text)

    def test_recommend(self):
        r = client().get("/", headers=HEADERS)
        self.assertEqual(r.status_code, 200)
        self.assert_nobodys_address(r.text)
        self.assertIn("Dev (you)", r.text)
        self.assertIn("somebody", r.text)

    def test_title(self):
        r = client().get("/title/t1", headers=HEADERS)
        self.assertEqual(r.status_code, 200)
        self.assert_nobodys_address(r.text)
        self.assertIn("Amy", r.text)

    def test_the_people_lists_sort_by_shown_name(self):
        self.assertEqual([p["shown"] for p in store.shared_by_me("me")],
                         ["Amy", "somebody", "somebody", "zed"])
        self.assertEqual([p["id"] for p in store.reviews_of("t1", "me")][0], "me")

    def test_no_row_about_another_person_carries_an_address(self):
        # Your own row is built here, not read, so it can be held to no address.
        # Rows straight from SQL keep whatever columns the query chose; the
        # source test is what keeps u.email out of those. The shown name is
        # what every page reads.
        mine = [p for p in store.circle("me") if p["is_me"]]
        self.assertEqual(len(mine), 1)
        self.assertNotIn("email", mine[0])
        self.assertEqual(mine[0]["shown"], "Dev")
        self.assertEqual({p["shown"] for p in store.friends_not_yet_shared("me")},
                         {"Amy", "zed", "somebody"})

    def test_an_address_with_no_account_says_so_without_echoing_it(self):
        r = client().post("/circle", headers=HEADERS,
                          data={"email": "nobody@example.com", "visibility": "blend"})
        self.assertEqual(r.status_code, 200)
        self.assert_nobodys_address(r.text)
        self.assertIn("Nobody on devondoes.dev has that address", r.text)

    def test_recommend_results_name_people_and_call_you_you(self):
        from matinee import app
        out = {"note": None,
               "people": [{"id": "me", "label": "Dev"}, {"id": "pal", "label": "somebody"},
                          {"id": "zed", "label": "zed"}],
               "picks": [{"name": "Arrival", "year": 2016, "kind": "movie", "overview": "",
                          "reason": "Slow and strange.", "where": [], "floor": 60,
                          "floor_user": "pal", "scores": {"me": 80, "pal": 60, "zed": 70}}]}
        mock.patch.object(app.blend, "recommend", return_value=out).start()
        r = client().post("/recommend", headers=HEADERS, data={"who": ["me", "pal", "zed"]})
        self.assertEqual(r.status_code, 200)
        self.assert_nobodys_address(r.text)
        text = " ".join(r.text.split())
        self.assertIn("weakest fit: somebody · 60", text)
        self.assertIn("You 80", text)
        self.assertIn("zed 70", text)

    def test_sharing_by_address_reads_only_an_id(self):
        r = client().post("/circle", headers=HEADERS,
                          data={"email": "pal@example.com", "visibility": "blend"},
                          follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        store.x.assert_called()
        self.assertEqual(store.x.call_args.args[1][:2], ("me", "pal"))


class ThePrompt(unittest.TestCase):
    """The blend labels people for the model, and the labels come back on
    screen beside each score and in the thin-input note."""

    def test_labels_are_shown_names(self):
        self.addCleanup(mock.patch.stopall)
        st = mock.patch.object(blend, "store").start()
        st.circle.return_value = [{**ME, "is_me": True}] + [{**p, "is_me": False} for p in PEOPLE]
        st.taste_profile.return_value = []
        st.rules_for.return_value = []
        st.seen_by.return_value = set()
        st.services_for.return_value = []
        st.saved.return_value = []
        prompts = []

        def ask(prompt, schema):
            prompts.append(prompt)
            return {"picks": []}
        out = blend.recommend(ask, "me", ["me"] + [p["id"] for p in PEOPLE])
        self.assertNotIn("@example.com", prompts[0])
        self.assertNotIn("@example.com", out.get("note") or "")
        self.assertEqual([p["label"] for p in out["people"]],
                         ["Dev", "somebody", "somebody", "zed", "Amy"])
        # Everyone here has fewer than five ratings, so all are in the note.
        self.assertTrue(out["note"].startswith(
            "You and somebody and somebody and zed and Amy have only a few"), out["note"])

    def test_the_note_about_one_nameless_person(self):
        self.addCleanup(mock.patch.stopall)
        st = mock.patch.object(blend, "store").start()
        st.circle.return_value = [{**ME, "is_me": True}, {**PEOPLE[0], "is_me": False}]
        st.taste_profile.side_effect = lambda uid: [] if uid == "pal" else [{
            "name": "T%d" % i, "year": 2000, "kind": "movie", "genres": [], "rating": 4,
            "notes": None} for i in range(6)]
        st.rules_for.return_value = []
        st.seen_by.return_value = set()
        st.services_for.return_value = [{"user_id": "me", "name": "Netflix", "can_rent": False}]
        st.saved.return_value = []
        out = blend.recommend(lambda p, s: {"picks": []}, "me", ["me", "pal"])
        self.assertEqual(out["note"], "Somebody has only a few titles rated, so the "
                                      "score is a guess more than a read.")


if __name__ == "__main__":
    unittest.main(verbosity=1)
