"""Matinee as its own Postgres role (#1284): every query store.py makes, run
as a role holding only what the platform grants Matinee.

    python -m matinee.check_role

Throwaway Postgres only. It needs ADMIN_DSN (a superuser on a database it may
fill and empty, which must be named matinee_ck*) and makes a LOGIN role
matinee_ck_<random> there, drops it at the end. The platform's real grant step
is proved on a copy of production by devondoes' check-migration; this proves
the grant list is enough for the app, by running the app's own functions.
It also runs title_kind.sql (#1399) and own_services.sql (#275) and their
rollbacks over the old shapes first.

The recipe on the mini, from a folder holding matinee/, db.py, ai.py and tmdb.py:
    docker run -d --rm --name pgmt --network none -e POSTGRES_PASSWORD=x \\
      -e POSTGRES_DB=matinee_ck postgres:16-alpine
    docker run --rm --network container:pgmt -v "$PWD:/work" -w /work \\
      -v ~/platform/src/approles.ts:/approles.ts:ro -e APPROLES_TS=/approles.ts \\
      -e ADMIN_DSN='host=localhost user=postgres password=x dbname=matinee_ck' \\
      movie-tracker-movie python -m matinee.check_role
    docker stop pgmt
"""
import os
import re
import secrets
import sys

import psycopg2

ADMIN_DSN = os.environ.get("ADMIN_DSN", "")
if not re.search(r"\bdbname=matinee_ck\w*\b", ADMIN_DSN):
    sys.exit("refusing: ADMIN_DSN must name a throwaway database called matinee_ck*")

HERE = os.path.dirname(__file__)

# The platform tables Matinee reads, reduced to the columns it reads. The
# platform owns them in production; here the superuser does, as there.
PLATFORM_STUBS = """
CREATE TABLE "user" (id text PRIMARY KEY, email text NOT NULL, name text, username text,
  image text, "emailVerified" boolean NOT NULL DEFAULT false);
CREATE TABLE session (id text PRIMARY KEY, token text NOT NULL, "userId" text REFERENCES "user"(id));
CREATE TABLE account (id text PRIMARY KEY, "userId" text, password text);
CREATE TABLE verification (id text PRIMARY KEY, identifier text, value text);
CREATE TABLE "twoFactor" (id text PRIMARY KEY, secret text, "userId" text);
CREATE TABLE access_grant (id text PRIMARY KEY, subject_id text, app_id text);
CREATE TABLE friendship (a_id text, b_id text, PRIMARY KEY (a_id, b_id), CHECK (a_id < b_id));
CREATE TABLE party (id text PRIMARY KEY, name text NOT NULL, icon text, kind text NOT NULL DEFAULT 'party');
CREATE TABLE party_member (party_id text REFERENCES party(id) ON DELETE CASCADE, user_id text,
  role text NOT NULL DEFAULT 'member', PRIMARY KEY (party_id, user_id));
CREATE TABLE profile (user_id text PRIMARY KEY, icon text, accent text);
"""

# What the platform's boot grants Matinee (devondoes platform/src/approles.ts,
# MATINEE). A copy: change both together.
GRANTS = """
GRANT CONNECT ON DATABASE {db} TO {role};
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
  public.title, public.review, public.taste_share, public.taste_rule,
  public.title_dismissed, public.watch_platform, public.suggestion, public.matinee_setting
  TO {role};
GRANT SELECT (id, email, name, username) ON TABLE public."user" TO {role};
GRANT SELECT ON TABLE public.friendship, public.party, public.party_member, public.profile TO {role};
REVOKE CONNECT, TEMP ON DATABASE {db} FROM PUBLIC;
"""

failed = 0


def check(label, ok, detail=""):
    global failed
    print(("  PASS  " if ok else "  FAIL  ") + label + ("" if ok or not detail else "  (" + str(detail) + ")"))
    if not ok:
        failed += 1


def code_of(fn):
    try:
        fn()
        return "ok"
    except psycopg2.Error as e:
        return e.pgcode or "?"


def quoted(s):
    return re.findall(r"'([^']+)'", s or "")


def platform_matinee(path):
    """The platform's MATINEE list (approles.ts) as {(table, privilege, column or None)}."""
    with open(path) as fh:
        src = fh.read()
    m = re.search(r"export const MATINEE: Grant\[\] = \[(.*?)\n\];", src, re.S)
    if not m:
        raise ValueError("no MATINEE list in " + path)
    body, want, seen = m.group(1), set(), 0
    for tables, privs in re.findall(
            r"\.\.\.\[([^\]]*)\]\s*\.map\(\(table\): Grant => \(\{ table, privileges: \[([^\]]*)\] \}\)\)", body):
        seen += 1
        want |= {(t, p, None) for t in quoted(tables) for p in quoted(privs)}
    entries = re.findall(r"\{ table: '([^']+)', privileges: \[([^\]]*)\](?:, columns: \[([^\]]*)\])? \}", body)
    seen += len(entries)
    for t, privs, cols in entries:
        want |= {(t, p, c) for p in quoted(privs) for c in (quoted(cols) or [None])}
    if seen != body.count("{ table"):   # an entry in a shape this parser doesn't know
        raise ValueError("couldn't read every MATINEE entry in " + path)
    return want


def held(a, role):
    """What the role holds on public's tables, from the catalog: {(table, privilege, column or None)}."""
    a.execute("""SELECT c.relname, x.privilege_type, NULL FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
                        aclexplode(c.relacl) x WHERE n.nspname = 'public' AND x.grantee = %s::regrole
                 UNION SELECT c.relname, x.privilege_type, t.attname FROM pg_attribute t JOIN pg_class c ON c.oid = t.attrelid
                        JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(t.attacl) x
                  WHERE n.nspname = 'public' AND x.grantee = %s::regrole""", (role, role))
    return set(a.fetchall())


def compare_with_platform(a, role):
    """GRANTS is a copy of the platform's MATINEE: with APPROLES_TS naming approles.ts, they must match exactly."""
    path = os.environ.get("APPROLES_TS", "")
    if not path:
        print("  SKIP  compare with the platform's grants (set APPROLES_TS to approles.ts)")
        return
    want, got = platform_matinee(path), held(a, role)
    check("GRANTS matches the platform's MATINEE list", want == got,
          "only here: %s, only the platform's: %s" % (sorted(got - want, key=str), sorted(want - got, key=str)))


def run_file(a, name):
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        a.execute(fh.read())


def title_uniques(a):
    a.execute("""SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
                  WHERE conrelid = 'public.title'::regclass AND contype = 'u' ORDER BY 1""")
    return a.fetchall()


def check_title_kind(a):
    """title_kind.sql and its rollback, over rows that must come through unchanged."""
    new = [("title_tmdb_id_kind_key", "UNIQUE (tmdb_id, kind)")]
    old = [("title_tmdb_id_key", "UNIQUE (tmdb_id)")]
    add = "INSERT INTO title (id, tmdb_id, kind, name) VALUES (%s,%s,%s,%s)"

    def rows():
        a.execute("SELECT * FROM title ORDER BY id")
        return a.fetchall()

    def attempt(fn):
        got = code_of(fn)
        if got != "ok":
            a.execute("ROLLBACK")   # the file's own BEGIN is still open after an error
        return got

    check("schema.sql makes title unique on (tmdb_id, kind)", title_uniques(a) == new, title_uniques(a))
    a.execute("ALTER TABLE title DROP CONSTRAINT title_tmdb_id_kind_key, ADD CONSTRAINT title_tmdb_id_key UNIQUE (tmdb_id)")
    for row in (("a", 1, "movie", "One"), ("b", 2, "show", "Two"), ("c", None, "movie", "Tape"), ("d", None, "show", "Tape")):
        a.execute(add, row)
    before = rows()
    check("the old shape refuses the other kind", code_of(lambda: a.execute(add, ("e", 1, "show", "Show One"))) == "23505")
    for label in ("title_kind.sql", "title_kind.sql, again"):
        got = attempt(lambda: run_file(a, "title_kind.sql"))
        check(label, got == "ok" and title_uniques(a) == new and rows() == before, (got, title_uniques(a)))
    for label in ("title_kind_rollback.sql", "title_kind_rollback.sql, again"):
        got = attempt(lambda: run_file(a, "title_kind_rollback.sql"))
        check(label, got == "ok" and title_uniques(a) == old and rows() == before, (got, title_uniques(a)))
    a.execute("ALTER TABLE title RENAME CONSTRAINT title_tmdb_id_key TO odd_name")
    got = attempt(lambda: run_file(a, "title_kind.sql"))
    check("title_kind.sql refuses the old rule under another name, changing nothing",
          got == "P0001" and title_uniques(a) == [("odd_name", "UNIQUE (tmdb_id)")], (got, title_uniques(a)))
    a.execute("ALTER TABLE title RENAME CONSTRAINT odd_name TO title_tmdb_id_key")
    run_file(a, "title_kind.sql")
    a.execute(add, ("e", 1, "show", "Show One"))
    got = attempt(lambda: run_file(a, "title_kind_rollback.sql"))
    check("the rollback refuses while a film and a show share a number, changing nothing",
          got == "P0001" and title_uniques(a) == new and len(rows()) == 5, (got, title_uniques(a)))
    a.execute("DELETE FROM title")


def check_own_services(a):
    """own_services.sql and its rollback: the shared list becomes the owner's, and nobody else's ever does."""
    def rows(cols="user_id, name, active, monthly_cost::text, can_rent"):
        a.execute("SELECT id, %s FROM watch_platform ORDER BY id" % cols)
        return a.fetchall()

    def attempt(name, owner):
        a.execute("SELECT set_config('matinee.owner', %s, false)", (owner,))
        got = code_of(lambda: run_file(a, name))
        if got != "ok":
            a.execute("ROLLBACK")
        return got

    def uniques():
        a.execute("""SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
                      WHERE conrelid = 'public.watch_platform'::regclass AND contype = 'u'""")
        return a.fetchall()

    def shape():
        a.execute("""SELECT column_name, data_type, is_nullable FROM information_schema.columns
                      WHERE table_schema = 'public' AND table_name = 'watch_platform' ORDER BY 1""")
        cols = a.fetchall()
        a.execute("""SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
                      WHERE conrelid = 'public.watch_platform'::regclass ORDER BY 1""")
        return cols, a.fetchall()

    plain = "name, active, monthly_cost::text, can_rent"
    old_u = [("watch_platform_name_key", "UNIQUE (name)")]
    fresh = shape()
    a.execute("""DROP TABLE watch_platform;
        CREATE TABLE watch_platform (id text PRIMARY KEY, name text NOT NULL UNIQUE, active boolean NOT NULL DEFAULT true,
          monthly_cost numeric(8,2) NOT NULL DEFAULT 0, can_rent boolean NOT NULL DEFAULT false);
        INSERT INTO watch_platform VALUES ('w1','Netflix',true,15.49,false), ('w2','Digital Rental',true,0,true),
          ('w3','Peacock',false,7.99,false);
        INSERT INTO "user" (id, email, name) VALUES ('own','Own@x.test','Own'), ('gran','gran@x.test','Gran')""")
    before = rows(plain)
    for owner in ("", "nobody@x.test"):
        got = attempt("own_services.sql", owner)
        check("own_services.sql refuses owner %r, changing nothing" % owner,
              got == "P0001" and rows(plain) == before and uniques() == old_u, got)
    got = attempt("own_services.sql", "own@X.test")
    mine = [(r[0], "own") + r[1:] for r in before]
    check("own_services.sql gives every row to the owner, otherwise unchanged", got == "ok" and rows() == mine, (got, rows()))
    check("the migrated table has schema.sql's shape", shape() == fresh, (shape(), fresh))
    a.execute("INSERT INTO watch_platform (id, user_id, name) VALUES ('g1','gran','Netflix'), ('g2','gran','Hulu')")
    both = rows()
    for owner in ("own@x.test", "gran@x.test", ""):
        got = attempt("own_services.sql", owner)
        check("own_services.sql again with owner %r moves nobody's services" % owner, got == "ok" and rows() == both, got)
    got = attempt("own_services_rollback.sql", "")
    check("the rollback refuses with no owner, changing nothing", got == "P0001" and rows() == both, got)
    for label in ("own_services_rollback.sql", "own_services_rollback.sql, again"):
        got = attempt("own_services_rollback.sql", "own@x.test")
        a.execute("SELECT user_id, name FROM watch_platform_people ORDER BY 2")
        kept = a.fetchall()
        check(label + ": the owner's list is back and the others' are set aside", got == "ok" and rows(plain) == before
              and uniques() == old_u and kept == [("gran", "Hulu"), ("gran", "Netflix")], (got, rows(plain), kept))
    got = attempt("own_services.sql", "own@x.test")
    check("own_services.sql after a rollback", got == "ok" and rows() == mine and shape() == fresh, got)
    a.execute("""INSERT INTO watch_platform (id, user_id, name) VALUES ('g1','gran','Hulu');
                 DELETE FROM "user" WHERE id = 'gran'""")
    check("deleting a person takes their services and nobody else's", rows() == mine, rows())
    a.execute("""DROP TABLE watch_platform_people; DELETE FROM "user" """)
    a.execute("SELECT set_config('matinee.owner', '', false)")


def main():
    admin = psycopg2.connect(ADMIN_DSN)
    admin.autocommit = True
    a = admin.cursor()
    db = admin.get_dsn_parameters()["dbname"]
    role = "matinee_ck_" + secrets.token_hex(4)
    password = secrets.token_urlsafe(24)
    a.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'")
    if a.fetchone()[0]:
        sys.exit("refusing: the database is not empty")
    a.execute(PLATFORM_STUBS)
    with open(os.path.join(HERE, "schema.sql")) as fh:
        a.execute(fh.read())
    check_title_kind(a)
    check_own_services(a)
    a.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    a.execute("CREATE ROLE %s LOGIN PASSWORD %%s NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT" % role, (password,))
    a.execute(GRANTS.format(db=db, role=role))
    compare_with_platform(a, role)
    a.execute("""INSERT INTO "user" (id, email, name, username) VALUES
                   ('me','me@x.test','Me',NULL), ('pal','pal@x.test','Pal','pal'), ('far','far@x.test',NULL,'far')""")
    a.execute("INSERT INTO friendship VALUES ('me','pal')")
    a.execute("INSERT INTO party (id, name, kind) VALUES ('p1','Sofa','party')")
    a.execute("INSERT INTO party_member VALUES ('p1','me','steward'), ('p1','pal','member')")
    a.execute("INSERT INTO profile VALUES ('me','🎬','#123456')")

    # From here on, store.py connects as the role and nothing else.
    params = admin.get_dsn_parameters()
    os.environ.update(PGHOST=params.get("host", "localhost"), PGPORT=params.get("port", "5432"),
                      MATINEE_DB=db, PGUSER=role, PGPASSWORD=password)
    from matinee import store, repair  # noqa: F401  (repair's queries are store.q/x)

    who = store.q("SELECT current_user AS u, (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS s", one=True)
    check("store.py connects as the check's role, no superuser", who == {"u": role, "s": False}, who)

    calls = [
        ("profile_of", lambda: store.profile_of("me")),
        ("person_by_email", lambda: store.person_by_email("ME@x.test")),
        ("user_id_by_email", lambda: store.user_id_by_email("pal@x.test")),
        ("share", lambda: store.share("pal", "me", "open")),
        ("share (update)", lambda: store.share("pal", "me", "open")),
        ("circle", lambda: store.circle("me")),
        ("friends_not_yet_shared", lambda: store.friends_not_yet_shared("me")),
        ("parties", lambda: store.parties("me")),
        ("shared_by_me", lambda: store.shared_by_me("pal")),
        ("may_read", lambda: store.may_read("me", "pal")),
        ("upsert_title (tmdb)", lambda: store.upsert_title(14160, "movie", "Up", 2009, ["Animation"], 96, "A house.", "/p.jpg")),
        ("upsert_title (again)", lambda: store.upsert_title(14160, "movie", "Up", 2009)),
        ("title_by_tmdb", lambda: store.title_by_tmdb(14160, "movie")),
        ("upsert_title (local)", lambda: store.upsert_title(None, "show", "Home Video", 1998)),
        ("title_by_name", lambda: store.title_by_name("Up", 2009)),
        ("ensure_review", lambda: store.ensure_review("me", store.title_by_name("Up"))),
        ("set_review", lambda: store.set_review("me", store.title_by_name("Up"), 5, True, "Balloons.")),
        ("set_review (pal)", lambda: store.set_review("pal", store.title_by_name("Up"), 4)),
        ("reviewed_tmdb_ids", lambda: store.reviewed_tmdb_ids("me", [14160, 1])),
        ("library", lambda: store.library("me")),
        ("library (search)", lambda: store.library("me", "Up")),
        ("title", lambda: store.title(store.title_by_name("Up"))),
        ("reviews_of", lambda: store.reviews_of(store.title_by_name("Up"), "me")),
        ("add_rule", lambda: store.add_rule("me", "never_genre", "Horror")),
        ("rules", lambda: store.rules("me")),
        ("rules_for", lambda: store.rules_for(["me", "pal"])),
        ("drop_rule", lambda: store.drop_rule("me", "never_genre", "Horror")),
        ("dismiss", lambda: store.dismiss("me", store.title_by_name("Home Video"), "seen it")),
        ("seen_by", lambda: store.seen_by(["me"])),
        ("seen_tmdb_ids", lambda: store.seen_tmdb_ids("me")),
        ("undismiss", lambda: store.undismiss("me", store.title_by_name("Home Video"))),
        ("set_platform", lambda: store.set_platform("me", "Netflix", True, 15.49, False)),
        ("set_platform (update)", lambda: store.set_platform("me", "netflix", False, 15.49, True)),
        ("drop_platform", lambda: store.drop_platform("me", "Nothing")),
        ("platforms", lambda: store.platforms("me")),
        ("platforms (active)", lambda: store.platforms("me", True)),
        ("services_for", lambda: store.services_for("me", ["me", "pal"])),
        ("save_suggestion", lambda: store.save_suggestion(
            {"name": "Coco", "year": 2017, "kind": "movie", "floor": 4.0, "scores": {"me": 4.5}},
            ["me", "pal"], "pal", "me")),
        ("saved", lambda: store.saved("me")),
        ("suggestion", lambda: store.suggestion(store.saved("me")[0]["id"], "me")),
        ("mark_watched", lambda: store.mark_watched(store.saved("me")[0]["id"], "me", store.title_by_name("Up"))),
        ("drop_suggestion", lambda: store.drop_suggestion("none", "me")),
        ("seed_titles", lambda: store.seed_titles("me")),
        ("taste_profile", lambda: store.taste_profile("me")),
        ("count in app.py", lambda: store.q("SELECT count(*) AS n FROM review WHERE title_id=%s", (store.title_by_name("Up"),), one=True)),
        ("merge_titles", lambda: store.merge_titles(store.title_by_name("Up"), store.upsert_title(None, "movie", "Up (dup)", 2009))),
        ("clear_review", lambda: store.clear_review("pal", store.title_by_name("Up"))),
        ("unshare", lambda: store.unshare("pal", "me")),
        ("matinee_setting", lambda: store.x(
            "INSERT INTO matinee_setting (user_id, key, value) VALUES ('me','k','v') "
            "ON CONFLICT (user_id, key) DO UPDATE SET value = EXCLUDED.value")),
    ]
    for label, fn in calls:
        got = code_of(fn)
        check("as the role: " + label, got == "ok", got)

    # #1375: a title that exists is never rewritten, whoever asks. Only its
    # empty fields are filled, and never its name or kind.
    def title_row(tid):
        return store.q("SELECT kind, name, year, genres, runtime, overview, poster FROM title WHERE id=%s",
                       (tid,), one=True)
    full = store.upsert_title(546554, "movie", "Knives Out", 2019, ["Comedy", "Crime"], 131, "A detective.", "/k.jpg")
    before = title_row(full)
    again = store.upsert_title(546554, "movie", "Renamed By Another Member", 1901, ["Nonsense"], 1, "Replaced text", "/x.jpg")
    check("upsert_title: an existing title keeps its id", again == full, (full, again))
    check("upsert_title: an existing title is not rewritten", title_row(full) == before, title_row(full))
    bare = store.upsert_title(66732, "show", "Stranger Things", None)
    film = store.upsert_title(66732, "movie", "Film 66732", 1901, ["Crime"], 1, "A film with that number.", "/m.jpg")
    check("#1399: a film and a show with one number are two rows", film != bare, (film, bare))
    check("#1399: each kind finds its own row, by lookup and by a second add",
          (store.title_by_tmdb(66732, "movie"), store.title_by_tmdb(66732, "show"),
           store.upsert_title(66732, "movie", "Again", 1901), store.upsert_title(66732, "show", "Again", None))
          == (film, bare, film, bare))
    check("#1399: the film says what it was added with", title_row(film) == {
        "kind": "movie", "name": "Film 66732", "year": 1901, "genres": ["Crime"], "runtime": 1,
        "overview": "A film with that number.", "poster": "/m.jpg"}, title_row(film))
    store.set_review("me", film, 3)
    store.dismiss("pal", bare)
    check("#1399: an opinion on one kind doesn't count for the other",
          (store.reviewed_tmdb_ids("me", [66732]), store.seen_tmdb_ids("pal") & {(66732, "movie"), (66732, "show")})
          == ({(66732, "movie")}, {(66732, "show")}))
    check("upsert_title: the other kind's details fill nothing",
          title_row(bare) == {"kind": "show", "name": "Stranger Things", "year": None, "genres": [],
                              "runtime": None, "overview": None, "poster": None}, title_row(bare))
    store.upsert_title(66732, "show", "Renamed", 2016, ["Drama"], 50, "A town.", "/s.jpg")
    want = {"kind": "show", "name": "Stranger Things", "year": 2016, "genres": ["Drama"],
            "runtime": 50, "overview": "A town.", "poster": "/s.jpg"}
    check("upsert_title: only the empty fields of an existing title are filled", title_row(bare) == want, title_row(bare))
    local = store.upsert_title(None, "movie", "Holiday Tape", 2001)
    check("upsert_title: a local title is found by name and year, any case, and nothing is added to it",
          store.upsert_title(None, "show", "HOLIDAY TAPE", 2001, ["Planted"], 9, "Planted.", "/p.jpg") == local
          and title_row(local) == {"kind": "movie", "name": "Holiday Tape", "year": 2001, "genres": [],
                                   "runtime": None, "overview": None, "poster": None}, title_row(local))
    n = store.q("SELECT count(*) AS n FROM title WHERE tmdb_id IN (546554, 66732) OR lower(name) = 'holiday tape'", one=True)["n"]
    check("upsert_title: no twins were made", n == 4, n)

    # #275: everyone has their own services, and only a taste share lets them be counted.
    store.set_platform("pal", "Peacock", True, 7.99, False)
    store.set_platform("pal", "Hulu", False, 9, False)
    store.set_platform("far", "Max", True, 1, True)
    names = lambda who: [(r["name"], r["active"]) for r in store.platforms(who)]
    check("#275: a second save in another case updates the one row", names("me") == [("Netflix", False)], names("me"))
    store.set_platform("me", "Netflix", True, 15.49, False)
    counted = lambda viewer, ids: [(r["user_id"], r["name"]) for r in store.services_for(viewer, ids)]
    check("#275: no share, so only your own are counted", counted("me", ["me", "pal", "far"]) == [("me", "Netflix")],
          counted("me", ["me", "pal", "far"]))
    store.share("pal", "me", "blend")
    check("#275: a share counts their active ones, and one-way only",
          (counted("me", ["me", "pal", "far"]), counted("pal", ["me", "pal"]))
          == ([("me", "Netflix"), ("pal", "Peacock")], [("pal", "Peacock")]), counted("me", ["me", "pal", "far"]))
    check("#275: what somebody pays is not in the row", set(store.services_for("me", ["pal"])[0]) == {"user_id", "name", "can_rent"})
    store.set_platform("me", "Peacock", False, 0, True)
    store.drop_platform("me", "Hulu")
    check("#275: changing or removing yours leaves theirs alone",
          names("pal") == [("Hulu", False), ("Peacock", True)] and names("me") == [("Netflix", True), ("Peacock", False)],
          (names("me"), names("pal")))

    # Every store function was called above, so a new one shows up here.
    called = {label.split(" ")[0] for label, _ in calls}
    public = {n for n in dir(store) if callable(getattr(store, n)) and not n.startswith("_")
              and getattr(getattr(store, n), "__module__", "") == "matinee.store"}
    missing = sorted(public - called - {"conn", "q", "x", "new_id"})
    check("every store.py function is called", not missing, missing)

    # And what it must not reach.
    denied = {
        "read session": lambda: store.q("SELECT token FROM session"),
        "read account": lambda: store.q("SELECT password FROM account"),
        "read verification": lambda: store.q("SELECT value FROM verification"),
        "read twoFactor": lambda: store.q('SELECT secret FROM "twoFactor"'),
        "read access_grant": lambda: store.q("SELECT * FROM access_grant"),
        "read a user's other columns": lambda: store.q('SELECT image, "emailVerified" FROM "user"'),
        "make a temp table": lambda: store.x("CREATE TEMP TABLE planted (x int)"),
        "write user": lambda: store.x("UPDATE \"user\" SET name = 'x' WHERE id = 'me'"),
        "write party_member": lambda: store.x("DELETE FROM party_member"),
        "make a table in public": lambda: store.x("CREATE TABLE public.planted (x int)"),
        "make a function in public": lambda: store.x(
            "CREATE FUNCTION public.lower(varchar) RETURNS text LANGUAGE sql AS 'SELECT 1::text'"),
        "make a schema": lambda: store.x("CREATE SCHEMA planted"),
        "change its own tables' shape": lambda: store.x("ALTER TABLE title ADD COLUMN planted int"),
        "add a trigger to its tables": lambda: store.x(
            "CREATE TRIGGER t AFTER INSERT ON review FOR EACH ROW EXECUTE FUNCTION suppress_redundant_updates_trigger()"),
    }
    for label, fn in denied.items():
        got = code_of(fn)
        check("as the role, refused: " + label, got == "42501", got)

    store.conn().close()
    a.execute("DROP OWNED BY %s; DROP ROLE %s" % (role, role))
    print("\n  %d FAILED" % failed if failed else "\n  all passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
