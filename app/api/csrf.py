"""Blocks cross-site POST/PUT/PATCH/DELETE requests (CSRF) without tokens.

Browsers send Sec-Fetch-Site and/or Origin with every form POST. If either says the
request came from another site, it gets a plain 403. Requests with neither header
(curl, the Nylas webhook, tests) pass: they cannot carry the user's browser cookies
from a foreign page. Logged: method, path and a reason code; never header values.
"""

import logging
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

from app.config import Settings

logger = logging.getLogger(__name__)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
ALLOWED_FETCH_SITES = {"same-origin", "none"}  # "none": typed URL, bookmark


def allowed_origins(settings: Settings) -> set[str]:
    origins = {f"http://localhost:{settings.port}", f"http://127.0.0.1:{settings.port}"}
    base = urlsplit(settings.app_base_url)
    if base.scheme and base.netloc:
        origins.add(f"{base.scheme}://{base.netloc}".lower())
    return origins


def rejection_reason(method: str, fetch_site: str | None, origin: str | None, origins: set[str]) -> str | None:
    """None if the request may pass, else a short reason code."""
    if method not in UNSAFE_METHODS:
        return None
    if fetch_site is not None:
        return None if fetch_site.strip().lower() in ALLOWED_FETCH_SITES else "sec_fetch_site"
    if origin is not None:
        return None if origin.strip().lower() in origins else "origin"  # "null" is never in the set
    return None


class CSRFMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings: Settings) -> None:
        super().__init__(app)
        self.origins = allowed_origins(settings)

    async def dispatch(self, request: Request, call_next) -> Response:
        reason = rejection_reason(
            request.method, request.headers.get("sec-fetch-site"), request.headers.get("origin"), self.origins
        )
        if reason:
            logger.warning("csrf: blocked method=%s path=%s reason=%s", request.method, request.url.path, reason)
            return PlainTextResponse("Forbidden", status_code=403)
        return await call_next(request)
