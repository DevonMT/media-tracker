"""Fix what the old shape let in: duplicates, one title TMDB never matched, and
rows filed as the wrong kind.

    python -m matinee.repair            # dry run
    python -m matinee.repair --write    # do it

Four problems, and only two of them are duplicates. Lumping them together is
how the third gets destroyed:

  1. "Pirates of the Caribbean: Curse of the Black Pearl" is NOT a duplicate.
     There is no second row for that film -- TMDB simply missed it, because the
     stored name drops the "The". It needs a MATCH, not a merge, and merging it
     into another Pirates film would lose it.

  2. "Only Murders in the Building: Season 2" is the same show as "Only Murders
     in the Building". A season is not a separate title: `title` is one row per
     film or show, ever. Both rated 5, so nothing is in conflict.

  3. "Knives Out: Wake Up Dead" (2024) and "Wake Up Dead Man: A Knives Out
     Mystery" (2025) are one film entered twice under a wrong name and year.
     THE RATINGS DISAGREE -- 5 against 4 -- and the plain merge deliberately
     refuses to overwrite an existing verdict, so it would silently keep the 4.
     The 5 was entered later (old id 16 against 14), so by the same rule the
     migration used -- the latest entry is the current opinion -- the 5 wins,
     and it is set explicitly rather than left to the merge.

  4. A row can say 'show' and hold a film's number, or the reverse: the kind
     used to come from a form, or from the old library when TMDB only knew the
     other kind. A title is found by number AND kind (#1399), so the next
     person to add that film would get a second row. TMDB is asked what the
     number is as each kind, and the kind changes only when the row's name is
     the other kind's and not its own.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from matinee import store  # noqa: E402
import tmdb  # noqa: E402

# (local title name, the name TMDB knows it by, year) -- matched, not merged.
MATCH = [
    ("Pirates of the Caribbean: Curse of the Black Pearl",
     "Pirates of the Caribbean: The Curse of the Black Pearl", 2003, "movie"),
]

# (duplicate to fold away, the title it should have been, rating to keep or None)
MERGE = [
    ("Only Murders in the Building: Season 2", "Only Murders in the Building", None),
    ("Knives Out: Wake Up Dead", "Wake Up Dead Man: A Knives Out Mystery", 5),
]


def by_name(name):
    return store.q("SELECT * FROM title WHERE lower(name)=lower(%s)", (name,), one=True)


def named(tmdb_id, kind, name):
    """Whether TMDB's title with this number and kind has this name.

    Never for a name the comparison can't read: it keeps only a-z and 0-9, so
    any two titles in Japanese would be the same empty string."""
    want = tmdb._norm_for_match(name)
    d = tmdb.fetch_details(tmdb_id, kind) if want else None
    return bool(d) and tmdb._norm_for_match(d["title"]) == want


def fix_kinds(write):
    """Problem 4. Returns (rows it changed or would, twins left for a person)."""
    did = unsure = twins = 0
    for t in store.q("SELECT id, tmdb_id, kind, name FROM title WHERE tmdb_id IS NOT NULL ORDER BY name"):
        other = "movie" if t["kind"] == "show" else "show"
        try:
            if named(t["tmdb_id"], t["kind"], t["name"]):
                continue
            wrong = named(t["tmdb_id"], other, t["name"])
        except Exception as exc:  # noqa: BLE001 - TMDB down: say so, change nothing
            print("    ! tmdb lookup failed for %r: %s" % (t["name"], exc))
            wrong = False
        if not wrong:
            unsure += 1
            print("  NOT CHECKED  %s: TMDB %s %s has another name, or didn't answer"
                  % (t["name"][:44], t["kind"], t["tmdb_id"]))
            continue
        twin = store.title_by_tmdb(t["tmdb_id"], other)
        if twin:
            # This row is the older one and has the ratings. An import can leave
            # an empty review on the twin, and a merge keeps the survivor's
            # review, so the twin must be the one that goes.
            twins += 1
            print("  TWIN   %s is also here as a %s. Merge with keep=%s drop=%s, then run this again."
                  % (t["name"][:44], other, t["id"], twin))
            continue
        print("  KIND   %-46s %s -> %s" % (t["name"][:44], t["kind"], other))
        did += 1
        if write:
            store.x("UPDATE title SET kind=%s WHERE id=%s", (other, t["id"]))
    if unsure:
        print("  %d title(s) not checked, and left alone" % unsure)
    return did, twins


def main():
    write = "--write" in sys.argv
    # First, so the lookups below find a title under its right kind.
    did, twins = fix_kinds(write)

    for stored, real, year, kind in MATCH:
        t = by_name(stored)
        if not t:
            print("  already matched or gone: %s" % stored)
            continue
        if t["tmdb_id"]:
            print("  already has a tmdb id: %s" % stored)
            continue
        hit = tmdb.find_match(real, year, kind)
        if not hit:
            print("  STILL no TMDB match for %r -- left as a local title" % real)
            continue
        if store.title_by_tmdb(hit["tmdb_id"], hit["type"]):
            print("  %s is already here as %s -- merge them instead" % (stored, hit["title"]))
            continue
        print("  MATCH  %-46s -> tmdb %s (%s)" % (stored[:44], hit["tmdb_id"], hit["title"]))
        did += 1
        if write:
            store.x(
                "UPDATE title SET tmdb_id=%s, kind=%s, name=%s, year=COALESCE(%s, year),"
                " runtime=COALESCE(%s, runtime), overview=COALESCE(%s, overview),"
                " poster=COALESCE(%s, poster) WHERE id=%s",
                (hit["tmdb_id"], hit["type"], hit["title"], hit.get("year"), hit.get("runtime"),
                 hit.get("overview"), hit.get("poster"), t["id"]))

    for dup_name, keep_name, keep_rating in MERGE:
        dup, keep = by_name(dup_name), by_name(keep_name)
        if not dup:
            print("  already merged or gone: %s" % dup_name)
            continue
        if not keep:
            print("  NO SURVIVOR for %r -- left alone rather than guessed at" % dup_name)
            continue
        print("  MERGE  %-46s -> %s" % (dup_name[:44], keep_name))
        if keep_rating is not None:
            print("         keeping rating %s: it was entered later, so it is the"
                  " current opinion" % keep_rating)
        did += 1
        if write:
            if keep_rating is not None:
                # Set BEFORE the merge. merge_titles refuses to overwrite an
                # existing verdict, which is right in general and wrong here:
                # this is one person's two entries for one film, not two people
                # disagreeing.
                for r in store.q("SELECT user_id FROM review WHERE title_id=%s", (dup["id"],)):
                    store.x("UPDATE review SET rating=%s, updated_at=now()"
                            " WHERE user_id=%s AND title_id=%s",
                            (keep_rating, r["user_id"], keep["id"]))
            store.merge_titles(keep["id"], dup["id"])

    print("")
    if twins:
        print("  %d twin(s) to merge by hand." % twins)
    if not did and not twins:
        print("  nothing to do -- already repaired.")
    elif did and write:
        print("  %d change(s) written." % did)
    elif did:
        print("  %d change(s) pending. Re-run with --write." % did)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
