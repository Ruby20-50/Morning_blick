"""Lazy SQLAlchemy engine/session setup; safe to import without DATABASE_URL.

Nothing connects at import time: the engine is created on first use, and a
connection is opened only when a session first needs one.
Logging rule: never the URL, password, host or query parameters; exception types only.
"""

import logging
from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.database.models import Base  # noqa: F401  (re-exported; also registers all tables)

logger = logging.getLogger(__name__)

# Short connect timeout: an unreachable database must not hang startup, a request,
# or a webhook (Nylas waits 10 s).
CONNECT_TIMEOUT_SECONDS = 3


@lru_cache
def get_engine() -> Engine:
    url = get_settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    parsed = make_url(url)
    # psycopg/libpq take connect_timeout; other drivers (e.g. SQLite in tests) would reject it.
    connect_args = {"connect_timeout": CONNECT_TIMEOUT_SECONDS} if parsed.get_backend_name() == "postgresql" else {}
    return create_engine(
        parsed,
        echo=False,  # never log SQL (it would include values)
        hide_parameters=True,  # keep SQL parameters out of exception messages
        pool_pre_ping=True,
        connect_args=connect_args,
    )


@lru_cache
def get_sessionmaker() -> sessionmaker:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def init_db() -> bool:
    """Create missing tables (create_all). Never raises; logs exactly one line on failure.

    Returns True if the schema is in place, False if the database is not configured
    or could not be reached.
    """
    if not get_settings().database_url:
        logger.warning("Database disabled: DATABASE_URL is not set")
        return False
    try:
        Base.metadata.create_all(get_engine())
    except Exception as exc:  # noqa: BLE001 - startup must never fail because of the database
        # Type only: messages can contain the host, user or URL.
        logger.warning("Database initialisation failed: %s", type(exc).__name__)
        return False
    return True


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed afterwards."""
    with get_sessionmaker()() as db:
        yield db
