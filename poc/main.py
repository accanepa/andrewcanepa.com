"""A local proof of concept for a CAPTCHA protected FastAPI page."""

import logging
import math
import os
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from threading import Lock

from fastapi import FastAPI, Request
from fastapi.responses import (
    FileResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)

from captcha import CHALLENGE_TTL, LENGTH, create_captcha
from web import PAGES, page_response, read_answer, request_error, secure_response

COOKIE = "captcha_session"
ACCESS_TTL = 30
MAX_SESSIONS = 1000
MAX_RENDERERS = 2
CHALLENGES_PER_MINUTE = 30
SECURE_COOKIE = os.getenv("COOKIE_SECURE", "0") == "1"
logger = logging.getLogger(__name__)

app = FastAPI(
    title="CAPTCHA Proof of Concept",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
)


@dataclass(frozen=True, slots=True)
class Session:
    expires_at: float
    answer: str | None = None
    image: bytes | None = None
    verified: bool = False


# The opaque session ID is the only state sent to the browser as a cookie.
# Sessions, render reservations and per peer limits belong to one server process.
sessions: dict[str, Session] = {}
session_lock = Lock()
rendering = 0
last_cleanup = 0.0
recent: OrderedDict[str, deque[float]] = OrderedDict()


def current_session(token: str) -> Session | None:
    """Read one session under session_lock. Always enforce its individual deadline."""
    session = sessions.get(token)
    if session and session.expires_at <= time.monotonic():
        del sessions[token]
        return None
    return session


def reserve_render(peer: str, old_token: str) -> Response | None:
    """Called under session_lock. Reject excess work before allocating image buffers."""
    global last_cleanup, rendering
    old = current_session(old_token)
    if old and old.verified:
        return RedirectResponse("/content", status_code=303)

    now = time.monotonic()
    if now - last_cleanup >= 1:
        for token, session in list(sessions.items()):
            if session.expires_at <= now:
                del sessions[token]
        last_cleanup = now

    # Refreshing an existing challenge can reuse its slot at the session cap.
    at_capacity = old is None and len(sessions) + rendering >= MAX_SESSIONS
    if rendering >= MAX_RENDERERS or at_capacity:
        return PlainTextResponse("Server busy. Try again shortly.", 503, {"Retry-After": "1"})

    # Keep only the last minute and bound the number of tracked peers too.
    while recent and next(iter(recent.values()))[-1] <= now - 60:
        recent.popitem(last=False)
    if peer not in recent and len(recent) >= MAX_SESSIONS:
        return PlainTextResponse("Server busy. Try again shortly.", 503, {"Retry-After": "1"})
    times = recent.setdefault(peer, deque())
    while times and times[0] <= now - 60:
        times.popleft()
    if len(times) >= CHALLENGES_PER_MINUTE:
        wait = max(1, math.ceil(times[0] + 60 - now))
        return PlainTextResponse(
            f"Please retry in {wait} seconds.", 429, {"Retry-After": str(wait)}
        )
    times.append(now)
    recent.move_to_end(peer)

    sessions.pop(old_token, None)
    rendering += 1
    return None


def set_session_cookie(request: Request, response: Response, token: str, ttl: int) -> None:
    secure = SECURE_COOKIE or request.scope["scheme"] == "https"
    if ttl:
        response.set_cookie(
            COOKIE, token, max_age=ttl, httponly=True, secure=secure, samesite="strict", path="/"
        )
    else:
        response.delete_cookie(COOKIE, httponly=True, secure=secure, samesite="strict", path="/")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = request_error(request)
    if response is None:
        response = await call_next(request)
    return secure_response(request, response)


@app.exception_handler(Exception)
async def server_error(request: Request, error: Exception):
    return secure_response(request, PlainTextResponse("Service unavailable.", 500))


@app.get("/favicon.svg")
def favicon():
    return FileResponse(PAGES / "favicon.svg", media_type="image/svg+xml")


@app.get("/")
def index(request: Request, error: str = ""):
    """Generate in a worker thread without blocking verification or image downloads."""
    global rendering
    old_token = request.cookies.get(COOKIE, "")
    peer = request.client.host if request.client else "local"
    with session_lock:
        rejection = reserve_render(peer, old_token)
    if rejection is not None:
        return rejection

    try:
        response = page_response(
            request, "challenge.html", length=LENGTH, ttl=CHALLENGE_TTL, error=error == "captcha"
        )
        answer, image = create_captcha()
        token = secrets.token_urlsafe(32)
        set_session_cookie(request, response, token, CHALLENGE_TTL)
        with session_lock:
            sessions[token] = Session(time.monotonic() + CHALLENGE_TTL, answer, image)
    except (OSError, RuntimeError, ValueError):
        logger.exception("Unable to generate a challenge")
        return PlainTextResponse("Unable to generate a code. Try again shortly.", 503)
    finally:
        with session_lock:
            rendering -= 1
    return response


@app.get("/captcha.png")
def captcha_image(request: Request):
    """Return only the image belonging to this browser's current challenge."""
    with session_lock:
        session = current_session(request.cookies.get(COOKIE, ""))
    if not session or session.verified or session.image is None:
        return Response(status_code=404)
    return Response(session.image, media_type="image/png")


@app.post("/verify")
async def verify(request: Request):
    """Consume an attempt once, then replace the challenge cookie on success."""
    answer = await read_answer(request)
    token = request.cookies.get(COOKIE, "")
    with session_lock:
        session = current_session(token)
        if session and session.verified:
            return RedirectResponse("/content", status_code=303)

        sessions.pop(token, None)
        correct = (
            session is not None
            and session.answer is not None
            and len(answer) == LENGTH
            and answer.isascii()
            and secrets.compare_digest(session.answer, answer.upper())
        )
        if correct:
            verified_token = secrets.token_urlsafe(32)
            sessions[verified_token] = Session(time.monotonic() + ACCESS_TTL, verified=True)

    if correct:
        response = RedirectResponse("/content", status_code=303)
        set_session_cookie(request, response, verified_token, ACCESS_TTL)
        return response

    response = RedirectResponse("/?error=captcha", status_code=303)
    set_session_cookie(request, response, "", 0)
    return response


@app.get("/content")
def content(request: Request):
    """Check the access deadline before retrieving cached portfolio markup."""
    with session_lock:
        session = current_session(request.cookies.get(COOKIE, ""))
    if not session or not session.verified:
        return RedirectResponse("/", status_code=303)
    return page_response(request, "content.html")


@app.post("/reset")
async def reset(request: Request):
    """End verified access and return to a fresh challenge."""
    await read_answer(request)
    with session_lock:
        sessions.pop(request.cookies.get(COOKIE, ""), None)
    response = RedirectResponse("/", status_code=303)
    set_session_cookie(request, response, "", 0)
    return response
