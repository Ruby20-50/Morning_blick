"""Database session and schema layer. Offline: in-memory SQLite or a stubbed create_all.

SQLite in memory is acceptable here: the tests check session handling and that the
tables and columns exist, which SQLAlchemy creates the same way on both databases.
Timezone round-trips differ (SQLite drops tzinfo), so they are not asserted.
"""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.database import session as db_session
from app.database.models import AppMeta, Base
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FAKE_PASSWORD = "FAKE-PW-s3cr3t"
FAKE_QUERY = "application_name=FAKE-QUERY-VALUE"
FAKE_URL = f"postgresql+psycopg://fakeuser:{FAKE_PASSWORD}@db.invalid:5432/postgres?{FAKE_QUERY}"


@pytest.fixture(autouse=True)
def fresh_engine_caches():
    # Keep the real cached functions: a test may monkeypatch them until after this teardown.
    cached = [db_session.get_engine, db_session.get_sessionmaker]
    for fn in cached:
        fn.cache_clear()
    yield
    for fn in cached:
        fn.cache_clear()


class TrackingSession(Session):
    closed_count = 0

    def close(self) -> None:
        TrackingSession.closed_count += 1
        super().close()


@pytest.fixture
def sqlite_factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=TrackingSession, autoflush=False, expire_on_commit=False)
    TrackingSession.closed_count = 0
    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: factory)
    yield factory
    engine.dispose()


def db_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name.startswith(("app.database", "sqlalchemy"))]


# --- session dependency -----------------------------------------------------

def test_get_db_opens_and_closes_a_session(sqlite_factory):
    dependency = db_session.get_db()
    db = next(dependency)
    assert isinstance(db, TrackingSession)
    db.add(AppMeta(key="schema", value="1"))
    db.commit()
    assert TrackingSession.closed_count == 0
    with pytest.raises(StopIteration):
        next(dependency)  # FastAPI finishes the generator after the response
    assert TrackingSession.closed_count == 1


def test_get_db_closes_the_session_when_the_request_fails(sqlite_factory):
    dependency = db_session.get_db()
    next(dependency)
    with pytest.raises(RuntimeError):
        dependency.throw(RuntimeError("request failed"))
    assert TrackingSession.closed_count == 1


def test_app_meta_table(sqlite_factory):
    engine = sqlite_factory.kw["bind"]
    columns = {c["name"] for c in inspect(engine).get_columns("app_meta")}
    assert columns == {"key", "value", "created_at"}
    with sqlite_factory() as db:
        db.add(AppMeta(key="schema", value="1"))
        db.commit()
        row = db.scalars(select(AppMeta)).one()
    assert (row.key, row.value) == ("schema", "1")
    assert row.created_at is not None  # default set; tz round-trip not asserted on SQLite


def test_engine_is_lazy_and_quiet(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", FAKE_URL)
    get_settings.cache_clear()
    engine = db_session.get_engine()  # no connection is made here
    assert engine.echo is False
    assert engine.hide_parameters is True
    assert engine.dialect.name == "postgresql"


# --- startup ----------------------------------------------------------------

def test_import_without_database_does_not_fail():
    # A fresh interpreter: DATABASE_URL set to empty (load_dotenv does not override it),
    # so the import must neither fail nor build an engine.
    env = {**os.environ, "DATABASE_URL": ""}
    code = (
        "import app.main\n"
        "from app.database import session\n"
        "assert session.get_engine.cache_info().currsize == 0\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr[-500:]
    assert result.stdout.strip() == "ok"


def test_missing_database_url_starts_and_logs_one_line_with_the_key_name(caplog, monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("create_all must not run without DATABASE_URL")

    monkeypatch.setattr(Base.metadata, "create_all", must_not_run)
    with caplog.at_level(logging.DEBUG):
        with TestClient(create_app()) as client:  # runs the startup (lifespan)
            assert client.get("/health").status_code == 200
            assert client.get("/").status_code == 200  # the cards still render
    [record] = db_records(caplog)
    assert record.getMessage() == "Database disabled: DATABASE_URL is not set"


def test_unreachable_database_starts_and_logs_only_the_type(caplog, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", FAKE_URL)
    get_settings.cache_clear()

    def unreachable(*args, **kwargs):
        # Real driver errors can contain host, user and URL; none of it may be logged.
        raise OperationalError("SELECT 1", {"pw": FAKE_PASSWORD}, Exception(f"connection to {FAKE_URL} failed"))

    monkeypatch.setattr(Base.metadata, "create_all", unreachable)
    with caplog.at_level(logging.DEBUG):
        with TestClient(create_app()) as client:
            assert client.get("/health").status_code == 200
    [record] = db_records(caplog)
    assert record.getMessage() == "Database initialisation failed: OperationalError"
    for secret in [FAKE_PASSWORD, "FAKE-QUERY-VALUE", "fakeuser", "db.invalid", "postgresql"]:
        assert secret not in caplog.text


def test_fake_password_never_logged_when_schema_is_created(caplog, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", FAKE_URL)
    get_settings.cache_clear()
    created = []
    monkeypatch.setattr(Base.metadata, "create_all", lambda engine: created.append(engine))
    with caplog.at_level(logging.DEBUG):
        assert db_session.init_db() is True
    assert len(created) == 1
    assert FAKE_PASSWORD not in caplog.text and "FAKE-QUERY-VALUE" not in caplog.text
