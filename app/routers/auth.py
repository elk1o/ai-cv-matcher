import time

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.auth import (
    COOKIE_NAME,
    SESSION_SECONDS,
    get_access_key,
    get_session_secret,
    key_matches,
    make_token,
)
from app.login_limiter import LoginLimiter

router = APIRouter(prefix="/auth")

FAILED_LOGIN_DELAY_SECONDS = 1  # slows down each guess
limiter = LoginLimiter()        # and this blocks a client after too many failures


class LoginRequest(BaseModel):
    key: str = Field(min_length=1, max_length=200)


def _client_address(request: Request) -> str:
    """Address used to count failures.

    Behind Render's proxy request.client is the proxy, not the user. The proxy adds the real
    address at the END of X-Forwarded-For; the entries before it are written by the client and
    can be faked, so only the last one is used.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def _is_https(request: Request) -> bool:
    # Behind Render's proxy the scheme is http; the original one comes in this header.
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


@router.post("/login", status_code=204)
def login(body: LoginRequest, request: Request, response: Response):
    key = get_access_key()
    if key is None:
        raise HTTPException(status_code=503, detail="El acceso no está configurado en el servidor.")
    client = _client_address(request)
    # Checked BEFORE the key: while blocked, not even the right key is accepted.
    wait = limiter.blocked_for(client)
    if wait:
        raise HTTPException(
            status_code=429,
            detail="Demasiados intentos fallidos. Inténtalo de nuevo más tarde.",
            headers={"Retry-After": str(wait)},
        )
    if not key_matches(body.key, key):
        limiter.record_failure(client)
        time.sleep(FAILED_LOGIN_DELAY_SECONDS)
        raise HTTPException(status_code=401, detail="Clave incorrecta.")
    limiter.reset(client)
    response.set_cookie(
        COOKIE_NAME,
        make_token(get_session_secret()),
        max_age=SESSION_SECONDS,
        httponly=True,       # JavaScript cannot read it
        samesite="strict",   # not sent on requests started from other sites
        secure=_is_https(request),
    )


@router.post("/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME)