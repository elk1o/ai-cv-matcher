"""Tests of the access key (app/auth.py, app/routers/auth.py and the middleware in main.py)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.main import app
from app.login_limiter import LoginLimiter
from app.routers import auth as auth_router
from app.services import document_store

ROOT = Path(__file__).resolve().parent.parent
KEY = "clave-de-prueba"
HTML = {"accept": "text/html"}  # what a browser sends when it navigates to a page


@pytest.fixture
def client():
    # A fresh client per test. conftest.py gives every TestClient a valid session by default,
    # so it is removed here: these tests start as a visitor who has not logged in.
    visitor = TestClient(app, follow_redirects=False)
    visitor.cookies.clear()
    return visitor


@pytest.fixture(autouse=True)
def no_login_delay(monkeypatch):
    monkeypatch.setattr(auth_router.time, "sleep", lambda _seconds: None)
    auth_router.limiter.clear()
    document_store._cv_texts.clear()
    document_store._offer_texts.clear()


@pytest.fixture
def protected(monkeypatch):
    monkeypatch.setenv("ACCESS_KEY", KEY)


def login(client, key=KEY, **kwargs):
    return client.post("/auth/login", json={"key": key}, **kwargs)


# ---------------------------------------------------------------------------
# Without ACCESS_KEY the application does not work
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value", [None, ""])
@pytest.mark.parametrize(
    "method, path",
    [("POST", "/match"), ("POST", "/cv"), ("DELETE", "/profile"), ("GET", "/"), ("GET", "/login.html"),
     ("GET", "/app.js"), ("POST", "/auth/login")],
)
def test_without_access_key_everything_answers_503(client, monkeypatch, value, method, path):
    if value is None:
        monkeypatch.delenv("ACCESS_KEY", raising=False)
    else:
        monkeypatch.setenv("ACCESS_KEY", value)
    response = client.request(method, path, json={"key": "x"} if path == "/auth/login" else None)
    assert response.status_code == 503


def test_without_access_key_a_valid_cookie_does_not_help(client, monkeypatch):
    client.cookies.set(auth.COOKIE_NAME, auth.make_token(auth.get_session_secret()))
    monkeypatch.delenv("ACCESS_KEY", raising=False)
    assert client.post("/match").status_code == 503


def test_health_check_works_even_without_access_key(client, monkeypatch):
    monkeypatch.delenv("ACCESS_KEY", raising=False)
    assert client.get("/health").status_code == 200


def _import_app_in_a_new_process(extra_env):
    env = {k: v for k, v in os.environ.items() if k not in ("ACCESS_KEY", "SESSION_SECRET")}
    env.update(extra_env)
    return subprocess.run(
        # load_dotenv is disabled: the developer's real .env must not leak into this test.
        [sys.executable, "-c", "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; import app.main"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
    )


def test_application_refuses_to_start_without_access_key():
    result = _import_app_in_a_new_process({})
    assert result.returncode != 0
    assert "ACCESS_KEY" in result.stderr


def test_application_refuses_to_start_with_an_empty_access_key():
    assert _import_app_in_a_new_process({"ACCESS_KEY": ""}).returncode != 0


def test_application_starts_with_access_key():
    result = _import_app_in_a_new_process({"ACCESS_KEY": "alguna-clave"})
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# With ACCESS_KEY: what is blocked and what is public
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "method, path",
    [("POST", "/cv"), ("POST", "/offer"), ("POST", "/match"), ("DELETE", "/profile"),
     ("GET", "/app.js"), ("GET", "/openapi.json")],
)
def test_protected_routes_answer_401_without_session(client, protected, method, path):
    response = client.request(method, path)
    assert response.status_code == 401
    assert response.json()["detail"]


@pytest.mark.parametrize("path", ["/", "/index.html", "/docs"])
def test_pages_redirect_to_login_in_a_browser(client, protected, path):
    response = client.get(path, headers=HTML)
    assert response.status_code == 303
    assert response.headers["location"] == "/login.html"


@pytest.mark.parametrize("path", ["/health", "/login.html", "/login.js", "/style.css", "/bg.js", "/favicon.svg"])
def test_public_paths_need_no_session(client, protected, path):
    assert client.get(path).status_code == 200


def test_protected_responses_are_not_cached(client, protected):
    login(client)
    assert client.get("/app.js").headers["cache-control"] == "no-store"
    assert client.get("/", headers=HTML).headers["cache-control"] == "no-store"


def test_unprotected_page_content_is_not_leaked_before_login(client, protected):
    # The app page itself must not be served to someone without a session.
    assert "Tu CV" not in client.get("/").text


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------
def test_login_with_wrong_key_is_rejected_and_sets_no_cookie(client, protected):
    response = login(client, "otra-clave")
    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert client.post("/match").status_code == 401


def test_wrong_key_is_not_echoed_in_the_response(client, protected):
    assert "otra-clave" not in login(client, "otra-clave").text


def test_failed_login_waits_before_answering(client, protected, monkeypatch):
    waited = []
    monkeypatch.setattr(auth_router.time, "sleep", lambda seconds: waited.append(seconds))
    login(client, "otra-clave")
    assert waited == [auth_router.FAILED_LOGIN_DELAY_SECONDS]


def test_login_with_right_key_opens_the_application(client, protected):
    response = login(client)
    assert response.status_code == 204
    assert client.post("/match").status_code == 409  # past the middleware: the router answers
    assert client.get("/app.js").status_code == 200
    assert client.get("/", headers=HTML).status_code == 200


def test_cookie_is_httponly_strict_and_does_not_contain_the_key(client, protected):
    cookie = login(client).headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert KEY not in cookie
    assert "secure" not in cookie  # plain http (local development)


def test_cookie_is_secure_behind_an_https_proxy(client, protected):
    cookie = login(client, headers={"x-forwarded-proto": "https"}).headers["set-cookie"].lower()
    assert "secure" in cookie


@pytest.mark.parametrize("body", [{}, {"key": ""}, {"key": "a" * 201}])
def test_login_validates_the_body(client, protected, body):
    assert client.post("/auth/login", json=body).status_code == 422


def test_login_when_the_server_has_no_key_returns_503(client, monkeypatch):
    monkeypatch.delenv("ACCESS_KEY", raising=False)
    assert login(client).status_code == 503


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------
def test_logout_closes_the_session(client, protected):
    login(client)
    assert client.post("/match").status_code == 409
    assert client.post("/auth/logout").status_code == 204
    assert client.post("/match").status_code == 401


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------
def test_forged_cookies_are_rejected(client, protected):
    for value in ["", "abc", "9999999999.firma-falsa", "x.y", "123"]:
        client.cookies.set(auth.COOKIE_NAME, value)
        assert client.post("/match").status_code == 401, value


def test_expired_token_is_rejected():
    token = auth.make_token(KEY, now=1_000)
    assert auth.is_valid_token(token, KEY, now=1_000 + auth.SESSION_SECONDS - 1)
    assert not auth.is_valid_token(token, KEY, now=1_000 + auth.SESSION_SECONDS + 1)


def test_token_made_with_another_secret_is_rejected():
    assert not auth.is_valid_token(auth.make_token("otro-secreto"), "secreto")


def test_changing_the_session_secret_closes_existing_sessions(client, monkeypatch):
    monkeypatch.setenv("ACCESS_KEY", KEY)
    monkeypatch.setenv("SESSION_SECRET", "secreto-1")
    login(client)
    assert client.post("/match").status_code == 409
    monkeypatch.setenv("SESSION_SECRET", "secreto-2")
    assert client.post("/match").status_code == 401


def test_cookie_does_not_depend_on_the_access_key(client, monkeypatch):
    # The signature is made with SESSION_SECRET, not with the key: a stolen cookie cannot be
    # used to guess the key offline.
    monkeypatch.setenv("SESSION_SECRET", "secreto-fijo")
    monkeypatch.setenv("ACCESS_KEY", "clave-uno")
    token_one = login(client, "clave-uno").cookies[auth.COOKIE_NAME]
    signature_one = token_one.partition(".")[2]
    assert not auth.is_valid_token(token_one, "clave-uno")  # the key is not the signing secret
    assert auth.is_valid_token(token_one, "secreto-fijo")
    assert signature_one  # sanity


def test_without_session_secret_a_random_one_is_used(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    assert len(auth.get_session_secret()) >= 32
    assert auth.get_session_secret() == auth.get_session_secret()  # stable inside the process


def test_session_secret_from_the_environment_is_used(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "mi-secreto")
    assert auth.get_session_secret() == "mi-secreto"


def test_altering_the_expiry_invalidates_the_signature():
    token = auth.make_token(KEY, now=1_000)
    _expiry, _, signature = token.partition(".")
    assert not auth.is_valid_token(f"99999999999.{signature}", KEY)


# ---------------------------------------------------------------------------
# Limit of failed attempts
# ---------------------------------------------------------------------------
def fail_n_times(client, n, **kwargs):
    return [login(client, "mala", **kwargs).status_code for _ in range(n)]


def test_client_is_blocked_after_too_many_failures(client, protected):
    statuses = fail_n_times(client, 5)
    assert statuses == [401] * 5
    blocked = login(client, "mala")
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


def test_blocked_client_is_refused_even_with_the_right_key(client, protected):
    fail_n_times(client, 5)
    assert login(client, KEY).status_code == 429
    assert client.post("/match").status_code == 401  # and no cookie was set


def test_block_message_does_not_reveal_anything_about_the_key(client, protected):
    fail_n_times(client, 5)
    assert KEY not in login(client, "mala").text


def test_failures_below_the_limit_do_not_block(client, protected):
    fail_n_times(client, 4)
    assert login(client, KEY).status_code == 204


def test_successful_login_resets_the_counter(client, protected):
    fail_n_times(client, 4)
    assert login(client, KEY).status_code == 204
    assert fail_n_times(client, 4) == [401] * 4  # would be blocked if the counter had not reset


def test_other_clients_are_not_blocked(client, protected):
    fail_n_times(client, 5, headers={"x-forwarded-for": "1.1.1.1"})
    assert login(client, KEY, headers={"x-forwarded-for": "2.2.2.2"}).status_code == 204


def test_faking_the_first_forwarded_address_does_not_bypass_the_limit(client, protected):
    # The proxy appends the real address at the end; what the client writes before is ignored.
    for i in range(5):
        login(client, "mala", headers={"x-forwarded-for": f"9.9.9.{i}, 5.5.5.5"})
    assert login(client, KEY, headers={"x-forwarded-for": "8.8.8.8, 5.5.5.5"}).status_code == 429


def test_block_ends_after_the_window():
    limiter = LoginLimiter(max_failures=2, window_seconds=60)
    limiter.record_failure("a", now=0)
    limiter.record_failure("a", now=1)
    assert limiter.blocked_for("a", now=2) > 0
    assert limiter.blocked_for("a", now=62) == 0


def test_limiter_forgets_old_failures():
    limiter = LoginLimiter(max_failures=2, window_seconds=60)
    limiter.record_failure("a", now=0)
    limiter.record_failure("a", now=61)  # the first one already expired
    assert limiter.blocked_for("a", now=62) == 0


def test_limiter_memory_is_bounded(monkeypatch):
    import app.login_limiter as module
    monkeypatch.setattr(module, "MAX_TRACKED_CLIENTS", 3)
    limiter = LoginLimiter()
    for i in range(10):
        limiter.record_failure(f"client-{i}", now=0)
    assert len(limiter._failures) <= 3