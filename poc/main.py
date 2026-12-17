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
    """Generate the first page dynamically without reading an HTML file."""
    # The message is controlled by the application, not supplied by the visitor.
    status_message = (
        '<p class="error" role="alert">Incorrect or expired code. Try the new image.</p>'
        if show_error else ""
    )

    # Inline HTML and CSS. Template variables are substituted on the server.
    # The actual CAPTCHA answer remains outside the HTML in server memory.
    template = Template("""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Human verification</title>
  <style>
    * { box-sizing: border-box; }
    body { margin: 0; font: 16px/1.5 system-ui, sans-serif; background: #0c1421; color: #e8edf2; min-height: 100vh; display: grid; place-items: center; padding: 24px; }
    main { width: min(100%, 440px); background: #142234; border: 1px solid #304258; border-radius: 18px; padding: clamp(22px, 6vw, 36px); box-shadow: 0 18px 48px #0005; }
    h1 { font-size: 1.65rem; margin: 0 0 8px; letter-spacing: -.03em; }
    p { color: #afbdcc; margin: 0 0 24px; }
    img { display: block; width: 100%; height: auto; border-radius: 8px; }
    a { color: #9ac7ff; font-size: .9rem; display: inline-block; margin: 8px 0 20px; }
    label { display: block; font-weight: 600; margin-bottom: 7px; }
    input { display: block; width: 100%; font: inherit; letter-spacing: .14em; border: 1px solid #4a5e74; border-radius: 8px; background: #0b1522; color: #fff; padding: 13px; text-transform: uppercase; }
    button { display: block; width: 100%; border: 0; border-radius: 8px; padding: 13px; margin-top: 18px; font: inherit; font-weight: 700; background: #8ec5ff; color: #102134; cursor: pointer; }
    button:hover { background: #b1d8ff; }
    input:focus-visible, a:focus-visible, button:focus-visible { outline: 3px solid #f0be65; outline-offset: 3px; }
    .error { background: #3e2731; color: #ffd3d9; padding: 10px 12px; border-radius: 8px; margin-bottom: 16px; }
    .note { margin: 13px 0 0; font-size: .85rem; }
  </style>
</head>
<body>
  <main>
    <h1>Human verification</h1>
    <p>Enter the $code_length characters in the image to continue.</p>
    $status_message
    <form action="/verify" method="post">
      <img src="/captcha.png" alt="Visual CAPTCHA challenge" width="320" height="105">
      <a href="/">Request a New Code</a>
      <label for="answer">Verification code</label>
      <input id="answer" name="answer" placeholder="Enter Code" autocomplete="off" autocapitalize="characters" spellcheck="false" minlength="$code_length" maxlength="$code_length" required>
      <button type="submit">Verify and continue</button>
    </form>
    <p class="note">The code expires after $ttl_seconds seconds.</p>
  </main>
</body>
</html>
""")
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

    # Generate the HTML from the inline Python template for this request.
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
