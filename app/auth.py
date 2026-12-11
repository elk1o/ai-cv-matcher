"""
Access control: one shared access key, read from the ACCESS_KEY environment variable.

Flow: the user types the key in /login.html -> POST /auth/login checks it and sets a signed
cookie -> a middleware lets a request through only if it carries a valid cookie.
The cookie never contains the key. It holds an expiry time and an HMAC signature made with a
separate SESSION_SECRET, so a stolen cookie gives no material to guess the access key offline.
"""
import hashlib
import hmac
import os
import secrets
import time

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse

COOKIE_NAME = "session"
SESSION_SECONDS = 8 * 3600

# Everything the login page itself needs, plus the health check (Render pings it).
PUBLIC_PATHS = {"/health", "/login.html", "/login.js", "/style.css", "/bg.js", "/favicon.svg", "/auth/login", "/auth/logout"}


def get_access_key() -> str | None:
    """Read on every call (not at import) so tests can change it. Empty means 'not set'."""
    return os.environ.get("ACCESS_KEY") or None


# Used when SESSION_SECRET is not set: random on every start, so the app is still safe
# without configuration, but all sessions end when the server restarts.
_PROCESS_SECRET = secrets.token_hex(32)


def get_session_secret() -> str:
    """Read on every call so tests can change it."""
    return os.environ.get("SESSION_SECRET") or _PROCESS_SECRET


def _sign(expires_at: int, secret: str) -> str:
    return hmac.new(secret.encode(), f"v1.{expires_at}".encode(), hashlib.sha256).hexdigest()


def make_token(secret: str, now: float | None = None) -> str:
    expires_at = int((time.time() if now is None else now) + SESSION_SECONDS)
    return f"{expires_at}.{_sign(expires_at, secret)}"


def is_valid_token(token: str | None, secret: str, now: float | None = None) -> bool:
    if not token or "." not in token:
        return False
    expires_text, _, signature = token.partition(".")
    if not expires_text.isdigit():
        return False
    expires_at = int(expires_text)
    if expires_at <= (time.time() if now is None else now):
        return False
    return hmac.compare_digest(signature, _sign(expires_at, secret))  # constant-time comparison


def key_matches(candidate: str, key: str) -> bool:
    return hmac.compare_digest(candidate.encode(), key.encode())


def _wants_html(request: Request) -> bool:
    # A browser navigating to a page asks for text/html; our fetch() calls do not.
    return request.method == "GET" and "text/html" in request.headers.get("accept", "")


async def auth_middleware(request: Request, call_next):
    if request.url.path == "/health":  # Render pings it; it shows nothing and spends nothing
        return await call_next(request)
    key = get_access_key()
    if key is None:
        return JSONResponse({"detail": "El acceso no está configurado en el servidor."}, status_code=503)
    if request.url.path in PUBLIC_PATHS:
        return await call_next(request)
    if is_valid_token(request.cookies.get(COOKIE_NAME), get_session_secret()):
        response = await call_next(request)
        # Without this the browser may keep the page and show it again after logout,
        # without asking the server (which would redirect to the login).
        response.headers["Cache-Control"] = "no-store"
        return response
    if _wants_html(request):
        return RedirectResponse("/login.html", status_code=303)
    return JSONResponse({"detail": "Acceso no autorizado. Inicia sesión."}, status_code=401)