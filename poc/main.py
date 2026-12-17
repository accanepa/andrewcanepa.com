"""A local proof of concept for a CAPTCHA protected FastAPI page."""
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from string import Template
from threading import Lock
from typing import Annotated

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from captcha import LENGTH, create_captcha

PAGES = Path(__file__).resolve().parent / "pages"
COOKIE = "captcha_session"
CHALLENGE_TTL = 10
ACCESS_TTL = 30
MAX_SESSIONS = 1000
SECURE_COOKIE = os.getenv("COOKIE_SECURE", "0") == "1"

app = FastAPI(title="CAPTCHA Proof of Concept", docs_url=None, redoc_url=None,
              openapi_url=None)


@dataclass(frozen=True)
class Session:
    expires_at: float
    answer: str | None = None
    image: bytes | None = None
    verified: bool = False


# The opaque session ID is the only state sent to the browser as a cookie.
# For this PoC, session data lives in memory in a single server process.
sessions: dict[str, Session] = {}
session_lock = Lock()


def remove_expired() -> None:
    """Must be called while holding session_lock."""
    now = time.monotonic()
    for token in list(sessions):
        if sessions[token].expires_at <= now:
            del sessions[token]


def set_session_cookie(response: Response, token: str, ttl: int) -> None:
    response.set_cookie(COOKIE, token, max_age=ttl, httponly=True,
                        secure=SECURE_COOKIE, samesite="strict", path="/")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    return response


def render_captcha_page(show_error: bool = False) -> str:
    """Load the challenge HTML and substitute server controlled template values."""
    # The message is controlled by the application, not supplied by the visitor.
    status_message = (
        '<p class="error" role="alert">Incorrect or expired code. Try the new image.</p>'
        if show_error else ""
    )

    # The page is loaded from pages/challenge.html relative to this module.
    # The actual CAPTCHA answer remains outside the HTML in server memory.
    template = Template((PAGES / "challenge.html").read_text(encoding="utf-8"))
    return template.substitute(
        status_message=status_message,
        code_length=LENGTH,
        ttl_seconds=CHALLENGE_TTL,
    )


@app.get("/", response_class=HTMLResponse)
def index(request: Request, error: str = ""):
    """Create a fresh CAPTCHA and serve the first HTML page."""
    old_token = request.cookies.get(COOKIE, "")
    with session_lock:
        remove_expired()
        old = sessions.get(old_token)
        if old and old.verified:
            return RedirectResponse("/content", status_code=303)
        sessions.pop(old_token, None)
        if len(sessions) >= MAX_SESSIONS:
            return HTMLResponse("Server busy. Please try again shortly.", status_code=503)

        answer, image = create_captcha()
        token = secrets.token_urlsafe(32)
        sessions[token] = Session(time.monotonic() + CHALLENGE_TTL, answer, image)

    # Generate the HTML from the separate challenge template for this request.
    response = HTMLResponse(render_captcha_page(show_error=error == "captcha"))
    set_session_cookie(response, token, CHALLENGE_TTL)
    return response


@app.get("/captcha.png")
def captcha_image(request: Request):
    """Return the image for this browser's current challenge."""
    with session_lock:
        remove_expired()
        session = sessions.get(request.cookies.get(COOKIE, ""))
        if not session or session.verified or session.image is None:
            return Response(status_code=404)
        return Response(session.image, media_type="image/png")


@app.post("/verify")
def verify(request: Request, answer: Annotated[str, Form()] = ""):
    """Consume a challenge exactly once, then grant access if correct."""
    token = request.cookies.get(COOKIE, "")
    with session_lock:
        remove_expired()
        session = sessions.get(token)
        if session and session.verified:
            return RedirectResponse("/content", status_code=303)

        # A failed attempt consumes the challenge as well.
        session = sessions.pop(token, None)
        correct = (
            session is not None
            and session.answer is not None
            and secrets.compare_digest(
                session.answer.encode("ascii"), answer.strip().upper().encode("utf-8")
            )
        )
        if correct:
            # Rotate the opaque identifier after verification.
            verified_token = secrets.token_urlsafe(32)
            sessions[verified_token] = Session(
                expires_at=time.monotonic() + ACCESS_TTL, verified=True
            )

    if correct:
        response = RedirectResponse("/content", status_code=303)
        set_session_cookie(response, verified_token, ACCESS_TTL)
        return response

    response = RedirectResponse("/?error=captcha", status_code=303)
    response.delete_cookie(COOKIE, path="/", secure=SECURE_COOKIE,
                           httponly=True, samesite="strict")
    return response


@app.get("/content")
def content(request: Request):
    """Serve the separate HTML file only after server side verification."""
    with session_lock:
        remove_expired()
        session = sessions.get(request.cookies.get(COOKIE, ""))
        if not session or not session.verified:
            return RedirectResponse("/", status_code=303)
    return FileResponse(PAGES / "content.html", media_type="text/html")


@app.post("/reset")
def reset(request: Request):
    """End verified access and return to the CAPTCHA."""
    with session_lock:
        sessions.pop(request.cookies.get(COOKIE, ""), None)
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(COOKIE, path="/", secure=SECURE_COOKIE,
                           httponly=True, samesite="strict")
    return response
