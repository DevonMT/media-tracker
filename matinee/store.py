"""Every query Matinee makes, in one place.

Server-authoritative and plain: two people's reviews have to be consistent for
a blend to mean anything, so there is no local cache and no merge to reason
about. Mise is local-first because it is one person's data needed offline in a
shop; this is other people's data used on a sofa with wifi, which is the
opposite on every count.
"""
import os
import uuid

import psycopg2
from psycopg2.extras import RealDictCursor, Json

from .names import own_name, shown_name


def _dsn():
    return dict(
        host=os.environ.get("PGHOST", "postgres"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("MATINEE_DB", "platform"),
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
    )


_pool = None


def conn():
    """One long-lived connection, checked before every use and reopened if dead.

    `.closed` alone is not enough: psycopg2 only sets it AFTER an operation has
    failed on a dropped connection, so the first request after Postgres
    restarted used to be a 500 (found 2026-09-13, when the database was
    recreated onto its new networks). A `SELECT 1` first costs one local round
    trip and finds a dead connection before a real statement is sent on it,
    which is also why this pings instead of retrying: retrying a write that
    may have reached the server could apply it twice.
    """
    global _pool
    if _pool is not None and not _pool.closed:
        try:
            with _pool.cursor() as cur:
                cur.execute("SELECT 1")
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            try:
                _pool.close()
            except psycopg2.Error:
                pass
            _pool = None
    if _pool is None or _pool.closed:
        _pool = psycopg2.connect(**_dsn())
        _pool.autocommit = True
    return _pool


def q(sql, args=(), one=False):
    with conn().cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, args)
        if cur.description is None:
            return None
        rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def x(sql, args=()):
    with conn().cursor() as cur:
        cur.execute(sql, args)
        return cur.rowcount


def new_id():
    return str(uuid.uuid4())


# ── who you are, and who is in your circle ──────────────────────────────────

def profile_of(user_id):
    """The emoji and colour somebody chose on the platform, if any."""
    return q("SELECT icon, accent FROM profile WHERE user_id=%s", (user_id,), one=True)


# ── saying who somebody is (#1207) ──────────────────────────────────────────
#
# The rule is in names.py. No query below that reads ANOTHER person selects
# u.email at all, and test_names.py fails if one does. The address is read only
# for the person asking (`_asker`, `person_by_email`), who already knows it.

def _named(rows, key=None):
    """Each row with its shown name, ordered by it. `key` puts rows first.
    The id breaks ties, so two people called "somebody" keep their places
    from one page load to the next."""
    out = [{**r, "shown": shown_name(r)} for r in rows]
    out.sort(key=lambda r: ((key(r) if key else 0), r["shown"].lower(), str(r["id"])))
    return out


def _asker(user_id):
    """The person asking, by their id. Their own address is fine to hold: it is
    theirs. Never call this for anybody else: test_names.py fails if anything
    but `circle` does."""
    return q('SELECT id, email, name, username FROM "user" WHERE id=%s', (user_id,), one=True)


def person_by_email(email):
    """Who the identity header names. Only ever the person asking."""
    return q('SELECT id, email, name, username FROM "user" WHERE lower(email)=lower(%s)',
             (email,), one=True)


def user_id_by_email(email):
    """The account behind an address somebody typed, as an id and nothing more,
    so sharing by address never puts that person's details in a row."""
    row = q('SELECT id FROM "user" WHERE lower(email)=lower(%s)', (email,), one=True)
    return row["id"] if row else None


def circle(viewer_id):
    """Whose taste you may count, and how much of it you may see.

    Always includes you, first and unconditionally: "just me" is the same
    feature with one person selected, not a separate mode.

    Everyone else is here because THEY shared with you. A platform grant says
    "this person may reach the app", which is not "I want her opinion counted",
    so the grant is a prerequisite and this is the feature.
    """
    rows = q(
        """
        SELECT u.id, u.name, u.username, s.visibility, p.icon, p.accent,
               (SELECT count(*) FROM review r WHERE r.user_id = u.id) AS reviews
          FROM taste_share s
          JOIN "user" u ON u.id = s.owner_id
          LEFT JOIN profile p ON p.user_id = u.id
         WHERE s.viewer_id = %s
        """, (viewer_id,))
    who = _asker(viewer_id) or {"id": viewer_id}
    # Your own row carries no address either: `shown` already says who you are
    # to you, and blend.py labels people for the model by `shown_name`.
    me = {"id": viewer_id, "name": who.get("name"), "username": who.get("username"),
          "shown": own_name(who), **(profile_of(viewer_id) or {})}
    mine = q("SELECT count(*) AS n FROM review WHERE user_id=%s", (viewer_id,), one=True)
    return [{**me, "visibility": "own", "reviews": mine["n"], "is_me": True}] + [
        {**r, "is_me": False} for r in _named(rows)]


def friends_not_yet_shared(owner_id):
    """People you know here who are not yet counted in your picks.

    The platform's friends list is the estate's directory, and this is the whole
    reason it exists: choosing a person from a list beats typing an address and
    hoping it is the one they signed up with.

    It is a DIRECTORY, not a gate. Sharing with somebody who is not a friend
    still works below — being connected is a convenience for finding each other,
    not a precondition for consent, and making it one would quietly turn
    friendship into a permission.
    """
    return _named(q(
        """
        SELECT u.id, u.name, u.username, p.icon, p.accent
          FROM friendship f
          JOIN "user" u ON u.id = CASE WHEN f.a_id = %s THEN f.b_id ELSE f.a_id END
          LEFT JOIN profile p ON p.user_id = u.id
         WHERE (f.a_id = %s OR f.b_id = %s)
           AND NOT EXISTS (SELECT 1 FROM taste_share s
                            WHERE s.owner_id = %s AND s.viewer_id = u.id)
        """, (owner_id, owner_id, owner_id, owner_id)))


def parties(viewer_id):
    """Your groups, and which of their members you may actually count.

    Both kinds come back: a shared PARTY you belong to, and a private LIST you
    keep. Matinee does not care about the difference — either way it is a set
    of people to tick — so this asks for both and sorts parties first.

    Membership is intersected with your CIRCLE, not merely with your friends.
    A group is a shortcut for picking, never a way to count somebody who has
    not agreed to be counted, and `countable` is how the template says so.
    """
    return q("""
        SELECT p.id, p.name, p.icon, p.kind,
               COALESCE(array_agg(m.user_id)
                 FILTER (WHERE s.owner_id IS NOT NULL OR m.user_id = %s), '{}') AS countable,
               count(m.user_id) AS members
          FROM party p
          JOIN party_member me ON me.party_id = p.id AND me.user_id = %s
          LEFT JOIN party_member m ON m.party_id = p.id
          LEFT JOIN taste_share s ON s.owner_id = m.user_id AND s.viewer_id = %s
         WHERE p.kind = 'party' OR me.role = 'steward'
         GROUP BY p.id, p.name, p.icon, p.kind
         ORDER BY p.kind DESC, lower(p.name)""",
        (viewer_id, viewer_id, viewer_id))


def shared_by_me(owner_id):
    """Who you have let count your taste. One-way: this is not the same list as
    `circle`, and conflating them would mean you cannot plan a film for
    somebody without handing them your viewing history."""
    return _named(q(
        """
        SELECT u.id, u.name, u.username, s.visibility, s.created_at, p.icon, p.accent
          FROM taste_share s
          JOIN "user" u ON u.id = s.viewer_id
          LEFT JOIN profile p ON p.user_id = u.id
         WHERE s.owner_id = %s
        """, (owner_id,)))


def share(owner_id, viewer_id, visibility="blend"):
    return x("""INSERT INTO taste_share (owner_id, viewer_id, visibility)
                VALUES (%s,%s,%s)
                ON CONFLICT (owner_id, viewer_id)
                  DO UPDATE SET visibility = EXCLUDED.visibility""",
             (owner_id, viewer_id, visibility))


def unshare(owner_id, viewer_id):
    return x("DELETE FROM taste_share WHERE owner_id=%s AND viewer_id=%s",
             (owner_id, viewer_id))


def may_read(viewer_id, owner_id):
    """Whether individual ratings may be shown, as opposed to merely counted.

    The distinction the whole design turns on: 'blend' means include me and do
    not show anyone my ratings. A blend never needed to expose its inputs to
    produce an output, so this costs the feature nothing.
    """
    if viewer_id == owner_id:
        return True
    row = q("SELECT visibility FROM taste_share WHERE owner_id=%s AND viewer_id=%s",
            (owner_id, viewer_id), one=True)
    return bool(row and row["visibility"] == "open")


# ── the library ─────────────────────────────────────────────────────────────

def library(viewer_id, search=None):
    """The titles you are allowed to know about, with your own verdict and how
    many in your circle have one.

    `title` is one shared table, and this used to list all of it -- so in a
    circle of three, anyone could see what the others had added or turned down
    without either of them sharing a thing. A title shows here if:

      - you reviewed it or dismissed it, or
      - someone who shares with you OPENLY reviewed it.

    Not 'blend': blend means "use my taste, show nobody my ratings", and a
    title appearing only because a blend sharer rated it says what they
    watched. The opinions count covers you and anyone sharing with you either
    way -- a COUNT, which is what 'blend' was designed to allow.
    """
    where, args = "", [viewer_id] * 6
    if search:
        where = " AND t.name ILIKE %s"
        args.append("%%%s%%" % search)
    return q(
        """
        SELECT t.*, r.rating, r.liked, r.notes, r.source,
               (SELECT count(*) FROM review o
                 WHERE o.title_id = t.id
                   AND (o.user_id = %s OR EXISTS (
                          SELECT 1 FROM taste_share s
                           WHERE s.owner_id = o.user_id AND s.viewer_id = %s))) AS opinions,
               EXISTS (SELECT 1 FROM title_dismissed d
                        WHERE d.title_id = t.id AND d.user_id = %s) AS dismissed
          FROM title t
          LEFT JOIN review r ON r.title_id = t.id AND r.user_id = %s
         WHERE (r.user_id IS NOT NULL
                OR EXISTS (SELECT 1 FROM title_dismissed d
                            WHERE d.title_id = t.id AND d.user_id = %s)
                OR EXISTS (SELECT 1 FROM review o JOIN taste_share s
                                ON s.owner_id = o.user_id AND s.visibility = 'open'
                            WHERE o.title_id = t.id AND s.viewer_id = %s))""" + where + """
         ORDER BY (r.rating IS NULL), r.rating DESC, lower(t.name)
        """, tuple(args))


def title(title_id):
    return q("SELECT * FROM title WHERE id=%s", (title_id,), one=True)


def reviews_of(title_id, viewer_id):
    """Everyone's verdict on one title THAT YOU ARE ALLOWED TO SEE.

    Filtered in SQL rather than in the template, so a future caller cannot
    forget: only your own, and people who set their sharing to 'open'.
    """
    return _named(q(
        """
        SELECT u.id, u.name, u.username, r.rating, r.liked, r.notes, r.source
          FROM review r JOIN "user" u ON u.id = r.user_id
         WHERE r.title_id = %s
           AND (r.user_id = %s
                OR EXISTS (SELECT 1 FROM taste_share s
                            WHERE s.owner_id = r.user_id AND s.viewer_id = %s
                              AND s.visibility = 'open'))
        """, (title_id, viewer_id, viewer_id)), key=lambda r: r["id"] != viewer_id)


def upsert_title(tmdb_id, kind, name, year, genres=None, runtime=None,
                 overview=None, poster=None):
    """One row per film or show, ever. Matched on the TMDB id and the kind
    where there is an id, because two people typing the same name must land on
    the same row, and TMDB numbers films and shows separately (#1399).

    A ROW THAT EXISTS IS NEVER REWRITTEN. A title is shared by everyone who
    has it, and this used to set the name and year (and any genres, overview
    or poster sent) on every call, so one member posting /add with an existing
    tmdb_id renamed the film in everybody's library (#1375). Now an existing
    TMDB row only has its EMPTY fields filled. Its name and kind are never
    touched. A local row that exists is returned as it is: what a local title
    says was typed by whoever made it, and nobody else's request adds to it.
    Callers still must not pass what a form sent for a TMDB title: see
    app._tmdb_title.
    """
    genres = [g for g in (genres or []) if g]
    found = _same_title(tmdb_id, kind, name, year)
    if not found:
        tid = new_id()
        # DO NOTHING on any conflict: two people adding the same film in the
        # same moment both pass the lookup, and the second lands on the first's
        # row instead of a 500 from the unique (tmdb_id, kind).
        if x("""INSERT INTO title (id,tmdb_id,kind,name,year,genres,runtime,overview,poster)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
             (tid, tmdb_id, kind, name, year, genres, runtime, overview or None,
              poster or None)):
            return tid
        found = _same_title(tmdb_id, kind, name, year)
        if not found:
            raise RuntimeError("title %r was neither added nor found" % (tmdb_id or name))
    if not tmdb_id:
        return found["id"]
    x("""UPDATE title SET
           year=COALESCE(year, %s),
           genres=CASE WHEN genres = '{}' THEN %s ELSE genres END,
           runtime=COALESCE(runtime, %s),
           overview=COALESCE(NULLIF(overview, ''), %s),
           poster=COALESCE(NULLIF(poster, ''), %s)
         WHERE id=%s AND kind=%s""",
      (year, genres, runtime, overview or None, poster or None, found["id"], kind))
    return found["id"]


def _same_title(tmdb_id, kind, name, year):
    if tmdb_id:
        return q("SELECT id FROM title WHERE tmdb_id=%s AND kind=%s", (tmdb_id, kind), one=True)
    return q("""SELECT id FROM title WHERE tmdb_id IS NULL
                 AND lower(name)=lower(%s) AND year IS NOT DISTINCT FROM %s""",
             (name, year), one=True)


def title_by_tmdb(tmdb_id, kind):
    """The row already holding this TMDB id for this kind, or None."""
    found = _same_title(tmdb_id, kind, None, None) if tmdb_id else None
    return found["id"] if found else None


def title_by_name(name, year=None):
    """The one existing title a name (and year) points at, or None.

    Only when it is unambiguous: two films called The Thing with no year to
    tell them apart is a question, not an answer, and guessing would put a
    review on the wrong one.
    """
    rows = q("SELECT id, year FROM title WHERE lower(name)=lower(%s)", (name,))
    if year:
        rows = [r for r in rows if r["year"] == year]
    return rows[0]["id"] if len(rows) == 1 else None


def ensure_review(user_id, title_id, watched_at=None):
    """An empty opinion, so a title you added without rating it is yours.

    The library shows what you have an opinion on (see library()), and adding a
    film to rate later is an opinion that you want to. DO NOTHING, never an
    update: adding a film you already rated must not wipe the rating."""
    return x("""INSERT INTO review (user_id, title_id, watched_at) VALUES (%s,%s,%s)
                ON CONFLICT (user_id, title_id) DO NOTHING""",
             (user_id, title_id, watched_at))


def reviewed_tmdb_ids(user_id, tmdb_ids):
    """Which of these TMDB ids you already have an opinion on, as (id, kind)
    pairs, so an import shows them as already in your library instead of
    offering them again. Pairs, because one number is a film and a show."""
    if not tmdb_ids:
        return set()
    rows = q("""SELECT t.tmdb_id, t.kind FROM title t JOIN review r ON r.title_id = t.id
                 WHERE r.user_id=%s AND t.tmdb_id = ANY(%s)""",
             (user_id, list(tmdb_ids)))
    return {(r["tmdb_id"], r["kind"]) for r in rows}


def set_review(user_id, title_id, rating=None, liked=None, notes=None,
               watched_at=None):
    """Your opinion. One per title: changing your mind updates the row.

    `watched_at` only ever fills in: editing a review later from the title page
    must not forget the day you watched it."""
    return x("""INSERT INTO review (user_id,title_id,rating,liked,notes,watched_at,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,now())
                ON CONFLICT (user_id,title_id) DO UPDATE SET
                  rating=EXCLUDED.rating, liked=EXCLUDED.liked,
                  notes=EXCLUDED.notes,
                  watched_at=COALESCE(EXCLUDED.watched_at, review.watched_at),
                  updated_at=now()""",
             (user_id, title_id, rating, liked, notes, watched_at))


def clear_review(user_id, title_id):
    return x("DELETE FROM review WHERE user_id=%s AND title_id=%s", (user_id, title_id))


def merge_titles(keep_id, drop_id):
    """Fold one title into another, keeping every opinion.

    Needed because the old shape let the same film in twice under different
    names, and TMDB cannot match what was typed wrong. Reviews move across
    unless the person already has one on the survivor, in which case theirs
    stands — a merge must never overwrite somebody's current verdict.
    """
    x("""UPDATE review r SET title_id=%s WHERE title_id=%s
          AND NOT EXISTS (SELECT 1 FROM review o
                           WHERE o.user_id=r.user_id AND o.title_id=%s)""",
      (keep_id, drop_id, keep_id))
    x("""UPDATE title_dismissed d SET title_id=%s WHERE title_id=%s
          AND NOT EXISTS (SELECT 1 FROM title_dismissed o
                           WHERE o.user_id=d.user_id AND o.title_id=%s)""",
      (keep_id, drop_id, keep_id))
    x("DELETE FROM title WHERE id=%s", (drop_id,))


# ── vetoes, dismissals, services ───────────────────────────────────────────

def rules(user_id):
    return q("SELECT kind, value FROM taste_rule WHERE user_id=%s ORDER BY kind, value",
             (user_id,))


def add_rule(user_id, kind, value):
    return x("""INSERT INTO taste_rule (user_id,kind,value) VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING""", (user_id, kind, value))


def drop_rule(user_id, kind, value):
    return x("DELETE FROM taste_rule WHERE user_id=%s AND kind=%s AND value=%s",
             (user_id, kind, value))


def rules_for(user_ids):
    """Everybody's vetoes, unioned. Anybody's veto removes the title, and it is
    never attributed: the recommendation simply does not contain horror and
    does not explain that somebody vetoed it."""
    if not user_ids:
        return []
    return q("SELECT DISTINCT kind, value FROM taste_rule WHERE user_id = ANY(%s)",
             (list(user_ids),))


def dismiss(user_id, title_id, reason=None):
    return x("""INSERT INTO title_dismissed (user_id,title_id,reason) VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING""", (user_id, title_id, reason))


def undismiss(user_id, title_id):
    return x("DELETE FROM title_dismissed WHERE user_id=%s AND title_id=%s",
             (user_id, title_id))


def seen_by(user_ids):
    """Titles anyone in the group has reviewed or dismissed, as a set of names.

    Names rather than ids because the model answers with titles, not rows.
    """
    if not user_ids:
        return set()
    rows = q("""SELECT DISTINCT lower(t.name) AS n FROM title t
                 WHERE EXISTS (SELECT 1 FROM review r
                                WHERE r.title_id=t.id AND r.user_id = ANY(%s))
                    OR EXISTS (SELECT 1 FROM title_dismissed d
                                WHERE d.title_id=t.id AND d.user_id = ANY(%s))""",
             (list(user_ids), list(user_ids)))
    return {r["n"] for r in rows}


def platforms(user_id, active_only=False):
    """One person's own streaming services (#275). Pass the person asking:
    anybody else's go through services_for, which checks they share with you."""
    return q("""SELECT name, active, monthly_cost, can_rent FROM watch_platform
                 WHERE user_id=%s""" + (" AND active" if active_only else "") +
             " ORDER BY lower(name)", (user_id,))


def services_for(viewer_id, user_ids):
    """The active services of the people in a pick, a row per person and service.

    Yours, and those of people who share their taste with you: the share is
    checked here in SQL, so an id a browser sent can't reach anybody else's.
    Only for working out a pick. Never show these as theirs, and what they pay
    is never read."""
    if not user_ids:
        return []
    return q("""SELECT w.user_id, w.name, w.can_rent FROM watch_platform w
                 WHERE w.active AND w.user_id = ANY(%s)
                   AND (w.user_id = %s OR EXISTS (
                          SELECT 1 FROM taste_share s
                           WHERE s.owner_id = w.user_id AND s.viewer_id = %s))
                 ORDER BY lower(w.name)""",
             (list(user_ids), viewer_id, viewer_id))


def set_platform(user_id, name, active, monthly_cost, can_rent):
    """Add or change one of your own. "netflix" lands on your "Netflix"."""
    had = q("""SELECT name FROM watch_platform WHERE user_id=%s AND lower(name)=lower(%s)
                ORDER BY (name=%s) DESC LIMIT 1""", (user_id, name, name), one=True)
    return x("""INSERT INTO watch_platform (id,user_id,name,active,monthly_cost,can_rent)
                VALUES (%s,%s,%s,%s,%s,%s)
                ON CONFLICT (user_id, name) DO UPDATE SET active=EXCLUDED.active,
                  monthly_cost=EXCLUDED.monthly_cost, can_rent=EXCLUDED.can_rent""",
             (new_id(), user_id, had["name"] if had else name, active, monthly_cost, can_rent))


def drop_platform(user_id, name):
    return x("DELETE FROM watch_platform WHERE user_id=%s AND name=%s", (user_id, name))


# ── suggestions ─────────────────────────────────────────────────────────────

def save_suggestion(s, audience, floor_user, requested_by):
    return x("""INSERT INTO suggestion
                  (id,name,year,kind,platform,overview,reason,floor_score,
                   floor_user,scores,audience,requested_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
             (new_id(), s["name"], s.get("year"), s.get("kind"), s.get("platform"),
              s.get("overview"), s.get("reason"), s.get("floor"), floor_user,
              Json(s.get("scores") or {}), list(audience), requested_by))


def saved(user_id):
    return q("""SELECT * FROM suggestion WHERE requested_by=%s AND status='pending'
                 ORDER BY at DESC""", (user_id,))


def suggestion(sid, user_id):
    """One of YOUR kept picks. Scoped to the requester in SQL, like drop."""
    return q("SELECT * FROM suggestion WHERE id=%s AND requested_by=%s",
             (sid, user_id), one=True)


def mark_watched(sid, user_id, title_id):
    """Off the to-watch list and pointed at the title it became. Kept rather
    than deleted: "we watched the one it suggested" is worth knowing later."""
    return x("""UPDATE suggestion SET status='watched', title_id=%s
                 WHERE id=%s AND requested_by=%s""", (title_id, sid, user_id))


def drop_suggestion(sid, user_id):
    return x("DELETE FROM suggestion WHERE id=%s AND requested_by=%s", (sid, user_id))


def seed_titles(user_id, limit=5):
    """The titles somebody rated highest that TMDB knows, to seed "more like
    this" from. A local title (no TMDB id) cannot be looked up, so it is skipped."""
    return q("""SELECT t.tmdb_id, t.kind, t.name, r.rating
                  FROM review r JOIN title t ON t.id = r.title_id
                 WHERE r.user_id=%s AND r.rating >= 4 AND t.tmdb_id IS NOT NULL
                 ORDER BY r.rating DESC, r.updated_at DESC LIMIT %s""",
             (user_id, limit))


def seen_tmdb_ids(user_id):
    """(TMDB id, kind) of what this person has reviewed or dismissed, which a
    name match can miss when TMDB spells a title differently from the library."""
    rows = q("""SELECT t.tmdb_id, t.kind FROM title t WHERE t.tmdb_id IS NOT NULL
                   AND (EXISTS (SELECT 1 FROM review r WHERE r.title_id=t.id AND r.user_id=%s)
                     OR EXISTS (SELECT 1 FROM title_dismissed d WHERE d.title_id=t.id AND d.user_id=%s))""",
             (user_id, user_id))
    return {(r["tmdb_id"], r["kind"]) for r in rows}


def taste_profile(user_id, limit=40):
    """What somebody likes, as the model needs to hear it.

    Only their OWN reviews — a blend asks the model per person, so mixing two
    people's histories into one profile is exactly the averaging the floor rule
    exists to avoid.
    """
    return q("""SELECT t.name, t.year, t.kind, t.genres, r.rating, r.notes
                  FROM review r JOIN title t ON t.id = r.title_id
                 WHERE r.user_id=%s AND r.rating IS NOT NULL
                 ORDER BY r.rating DESC, r.updated_at DESC LIMIT %s""",
             (user_id, limit))
