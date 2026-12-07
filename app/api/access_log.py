"""Keeps the Nylas OAuth code out of uvicorn's access log.

uvicorn 0.54 (protocols/http/h11_impl.py and httptools_impl.py) logs each request on
the logger "uvicorn.access" with
    access_logger.info('%s - "%s %s HTTP/%s" %d', client_addr, method, path_with_query,
                       http_version, status)
so record.args[2] is the path with the raw query string (protocols/utils.py,
get_path_with_query_string). For OAUTH_CALLBACK_PATH this filter replaces every
query value with "***"; the access log line itself stays. Other paths are unchanged.
"""

import logging

from app.services.nylas_service import OAUTH_CALLBACK_PATH

ACCESS_LOGGER = "uvicorn.access"
MASK = "***"


def mask_query_values(path_with_query: str) -> str:
    """'/oauth/exchange?code=a&state=b' -> '/oauth/exchange?code=***&state=***'."""
    path, sep, query = path_with_query.partition("?")
    if not sep:
        return path_with_query
    masked = "&".join(f"{part.partition('=')[0]}={MASK}" for part in query.split("&") if part)
    return f"{path}?{masked}"


class OAuthCodeFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            if args[2].partition("?")[0] == OAUTH_CALLBACK_PATH:
                record.args = (*args[:2], mask_query_values(args[2]), *args[3:])
        return True  # never drops a line


def install_access_log_filter() -> None:
    """Called once at startup; adding it again is a no-op."""
    logger = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, OAuthCodeFilter) for f in logger.filters):
        logger.addFilter(OAuthCodeFilter())
