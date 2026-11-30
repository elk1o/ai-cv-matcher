"""Shared test setup.

The application refuses to run without ACCESS_KEY, so the tests set one BEFORE the app is
imported, and every TestClient starts with a valid session cookie (as if the user had already
logged in). Tests that check the access control remove that cookie (see tests/test_auth.py).
"""
import os

# Forced (not setdefault): the tests must not depend on the developer's .env file.
os.environ["ACCESS_KEY"] = "test-access-key"
os.environ["SESSION_SECRET"] = "test-session-secret"

from starlette.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402

_original_init = TestClient.__init__


def _init_with_session(self, *args, **kwargs):
    _original_init(self, *args, **kwargs)
    self.cookies.set(auth.COOKIE_NAME, auth.make_token(os.environ["SESSION_SECRET"]))


TestClient.__init__ = _init_with_session