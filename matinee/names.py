"""Saying who somebody is, to somebody else (#1207, the estate rule from #763).

Other people are shown by their name, then their username, then "somebody".
Never their address: that is how the platform reaches a person, and on a hub
anybody can join it is the one fact about them a stranger could misuse. A name
or username with an @ in it counts as missing, because a Google account can
arrive with its address as its name. This mirrors `nameOf` in the platform's
names.ts.

Its own module, with no database, so blend.py can use it while its tests stand
in a fake for store.
"""

UNNAMED = "somebody"


def _usable(s):
    t = (s or "").strip()
    return t if t and "@" not in t else ""


def shown_name(p):
    """What another person is called on a page, in a prompt, anywhere."""
    p = p or {}
    return _usable(p.get("name")) or _usable(p.get("username")) or UNNAMED


def own_name(p):
    """Your own name, for showing to YOU: falls back to your address, which you
    already know. Never put it on a row another person could read, or in a
    prompt."""
    p = p or {}
    return (_usable(p.get("name")) or _usable(p.get("username"))
            or (p.get("email") or "").strip() or UNNAMED)
