"""Lazy SQLAlchemy engine/session setup; safe to import without DATABASE_URL."""

import logging
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    url = get_settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    # Short connect timeout: a slow database must not make a webhook miss Nylas' 10 s limit.
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3})


@lru_cache
def get_sessionmaker() -> sessionmaker:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def init_db() -> None:
    """Create missing tables. Errors are logged (type only) and never raised."""
    import app.database.models  # noqa: F401  (registers the tables on Base.metadata)

    try:
        Base.metadata.create_all(get_engine())
    except SQLAlchemyError as exc:
        logger.warning("Database initialisation failed: %s", type(exc).__name__)


def get_db():
    with get_sessionmaker()() as db:
        yield db
