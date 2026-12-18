"""HTTP safeguards and cached, script free templates for the local portfolio."""

import base64
import gzip
import hashlib
import os
import re
from functools import lru_cache
from pathlib import Path
from string import Template
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import PlainTextResponse, Response

PAGES = Path(__file__).resolve().parent / "pages"
MAX_FORM_BYTES = 4096
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"} | {
    host.strip().strip("[]").lower()
    for host in os.getenv("POC_ALLOWED_HOSTS", "").split(",")
    if host.strip()
}
BASE_POLICY = (
    "default-src 'none'; script-src 'none'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'; img-src 'self'"
)
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Permissions-Policy": (
        "camera=(), microphone=(), geolocation=(), payment=(), usb=(), display-capture=()"
    ),
}


def request_error(request: Request) -> Response | None:
    """Validate the authority before using it as the target origin for a form."""
    hosts = request.headers.getlist("host")
    host = hosts[0].lower() if len(hosts) == 1 else ""
    match = re.fullmatch(r"(\[::1\]|[a-z0-9.-]+)(?::([0-9]{1,5}))?", host)
    if not match or match[1].strip("[]") not in ALLOWED_HOSTS:
        return PlainTextResponse("Invalid host.", 400)
    if match[2] and not 1 <= int(match[2]) <= 65535:
        return PlainTextResponse("Invalid port.", 400)
    if request.method != "POST":
        return None

    # Never send referrers to other origins. Browsers with stricter local privacy
    # settings can send a null Origin, so require affirmative metadata in that case.
    # Local CLI clients may omit both browser headers.
    site = request.headers.get("sec-fetch-site")
    origins = request.headers.getlist("origin")
    origin = origins[0].lower() if origins else None
    target = f"{request.scope['scheme']}://{host}"
    if (
        site not in (None, "same-origin")
        or len(origins) > 1
        or (origin not in (None, target) and not (origin == "null" and site == "same-origin"))
    ):
        return PlainTextResponse("This form must be submitted from this site.", 403)
    return None


def secure_response(request: Request, response: Response) -> Response:
    for name, value in HEADERS.items():
        response.headers[name] = value
    response.headers.setdefault("Content-Security-Policy", BASE_POLICY)
    if request.scope["scheme"] == "https":
        response.headers["Strict-Transport-Security"] = "max-age=86400"
    if request.method == "POST":
        response.headers.add_vary_header("Origin, Sec-Fetch-Site")
    return response


async def read_answer(request: Request) -> str:
    """Accept the small browser form only. Bound bytes even for streamed uploads."""
    size = request.headers.get("content-length")
    if size is not None:
        if not size.isascii() or not size.isdecimal():
            raise HTTPException(400, "Invalid length.")
        if len(size) > 10 or int(size) > MAX_FORM_BYTES:
            raise HTTPException(413, "Form too large.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_FORM_BYTES:
            raise HTTPException(413, "Form too large.")
        body.extend(chunk)
    if not body:
        return ""
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Expected a URL encoded form.")
    try:
        fields = parse_qs(body.decode("ascii"), max_num_fields=1, errors="strict")
    except ValueError as error:
        raise HTTPException(400, "Invalid form.") from error
    return fields.get("answer", [""])[0].strip()


@lru_cache(maxsize=6)
def _page(
    path: Path, revision: int, length: int, ttl: int, error: bool
) -> tuple[bytes, bytes, str]:
    """Cache only public markup. File modification time invalidates local edits."""
    text = path.read_text(encoding="utf-8")
    if path.name == "challenge.html":
        message = '<p class="error" role="alert">Incorrect or expired code. Try the new image.</p>'
        text = Template(text).substitute(
            status_message=message if error else "", code_length=length, ttl_seconds=ttl
        )

    # read_text normalizes Windows line endings just as HTML parsing does.
    # Hash the exact stylesheet after substitution, with no inline style attributes.
    css = text.split("<style>", 1)[1].split("</style>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(css.encode()).digest()).decode("ascii")
    policy = f"{BASE_POLICY}; style-src 'sha256-{digest}'; style-src-attr 'none'"
    raw = text.encode()
    return raw, gzip.compress(raw, compresslevel=5, mtime=0), policy


def accepts_gzip(header: str) -> bool:
    for entry in header.lower().split(","):
        name, _, params = entry.partition(";")
        if name.strip() == "gzip":
            if not params:
                return True
            try:
                key, _, value = params.partition("=")
                return key.strip() == "q" and 0 < float(value) <= 1
            except ValueError:
                return False
    return False


def page_response(
    request: Request, name: str, *, length: int = 0, ttl: int = 0, error: bool = False
) -> Response:
    path = PAGES / name
    raw, compressed, policy = _page(path, path.stat().st_mtime_ns, length, ttl, error)
    headers = {"Content-Security-Policy": policy, "Vary": "Accept-Encoding"}
    if accepts_gzip(request.headers.get("accept-encoding", "")):
        headers["Content-Encoding"] = "gzip"
        raw = compressed
    return Response(raw, media_type="text/html", headers=headers)
