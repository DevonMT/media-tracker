"""Settings every test module needs, set once before any of them imports the app.

`matinee.app` reads GATEWAY_TOKEN when it is first imported, so whichever test
module loads first decides it for the whole run. Each module used to set its own
default, and test_watched.py's "test" beat the others' "" whenever it loaded
first, which made every route test answer 403 (#286).
"""
import os

os.environ["GATEWAY_TOKEN"] = ""  # no gateway in tests
os.environ["MATINEE_ALLOW_NO_GATEWAY"] = "1"
