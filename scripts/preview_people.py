"""Click through the pages that name other people, with no database (#1207).

    python scripts/preview_people.py        # then open http://localhost:8720/circle

Runs the real app over test_names.py's fake database, where every person row
carries an address and two people have no usable name. You are "Dev", signed
in on the Full tier. No page should show an address anywhere. Also try
/ (Recommend) and /title/t1.
"""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("GATEWAY_TOKEN", "")
os.environ.setdefault("MATINEE_ALLOW_NO_GATEWAY", "1")

import uvicorn  # noqa: E402

from matinee import app as matinee, store, test_names  # noqa: E402

mock.patch.object(store, "q", side_effect=test_names.fake_q).start()
mock.patch.object(store, "x").start()
mock.patch.object(matinee, "_kept", return_value=[]).start()


def signed_in(inner):
    """Stands in for the gateway: says who you are on every request."""
    async def wrapped(scope, receive, send):
        if scope["type"] == "http":
            scope = dict(scope, headers=[h for h in scope["headers"]
                                         if not h[0].startswith(b"x-platform-")] + [
                (b"x-platform-user", b"me@example.com"),
                (b"x-platform-variant", b"full")])
        await inner(scope, receive, send)
    return wrapped


if __name__ == "__main__":
    uvicorn.run(signed_in(matinee.app), host="127.0.0.1",
                port=int(os.environ.get("PORT", "8720")))
