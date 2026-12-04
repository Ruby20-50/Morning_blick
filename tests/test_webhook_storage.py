"""Storing Nylas webhook notifications: offline, in-memory SQLite only (never Supabase)."""

import logging

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import nylas_routes
from app.database.crud import mark_processed
from app.database.models import ProcessedWebhook
from app.database.session import Base

from tests.test_nylas_webhook import make_client, post_events, sign, webhook_body  # noqa: F401

FAKE_URL = "postgresql+psycopg://user:pw@db.invalid:5432/postgres"  # dummy; never connected to


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    yield factory
    engine.dispose()


@pytest.fixture
def use_sqlite(monkeypatch, session_factory):
    """The webhook route gets the in-memory SQLite sessionmaker."""
    monkeypatch.setattr(nylas_routes, "get_sessionmaker", lambda: session_factory)
    return session_factory


def all_rows(factory) -> list[ProcessedWebhook]:
    with factory() as db:
        return list(db.scalars(select(ProcessedWebhook)))


# --- mark_processed ---------------------------------------------------------

def test_mark_processed_true_then_false(session_factory):
    with session_factory() as db:
        assert mark_processed(db, "evt-1") is True
        assert mark_processed(db, "evt-1") is False
        assert mark_processed(db, "evt-2", event_type="grant.updated") is True
    assert len(all_rows(session_factory)) == 2


def test_only_ids_and_type_are_stored(session_factory):
    columns = {c["name"] for c in inspect(session_factory.kw["bind"]).get_columns("processed_webhooks")}
    assert columns == {"notification_id", "received_at", "event_type", "message_id"}

    with session_factory() as db:
        mark_processed(db, "evt-1", event_type="message.created", message_id="msg-1")
    (row,) = all_rows(session_factory)
    assert (row.notification_id, row.event_type, row.message_id) == ("evt-1", "message.created", "msg-1")
    assert row.received_at is not None


# --- POST /events -----------------------------------------------------------

def test_signed_delivery_stored_once_and_duplicate_ignored(make_client, use_sqlite, caplog):  # noqa: F811
    client = make_client(database_url=FAKE_URL)
    body = webhook_body()

    first = post_events(client, body, sign(body))
    assert first.status_code == 200
    (row,) = all_rows(use_sqlite)
    assert (row.notification_id, row.event_type, row.message_id) == ("evt-1", "message.created", "msg-1")

    with caplog.at_level(logging.INFO):
        second = post_events(client, body, sign(body))
    assert second.status_code == 200
    assert second.json() == {"status": "ok"}
    assert len(all_rows(use_sqlite)) == 1
    assert "Ignoring duplicate webhook notification evt-1" in caplog.text
    assert "New email" not in caplog.text  # the duplicate is not processed again


def test_database_error_still_returns_200(make_client, monkeypatch, caplog):  # noqa: F811
    def broken_factory():
        raise OperationalError("SELECT 1", {}, Exception("db down"))

    monkeypatch.setattr(nylas_routes, "get_sessionmaker", lambda: broken_factory)
    body = webhook_body()
    with caplog.at_level(logging.INFO):
        response = post_events(make_client(database_url=FAKE_URL), body, sign(body))
    assert response.status_code == 200
    assert "OperationalError" in caplog.text
    assert "db down" not in caplog.text  # exception type only
    assert "New email" in caplog.text  # processed as if it were new


def test_no_database_url_never_touches_database(make_client, monkeypatch):  # noqa: F811
    def fail():
        raise AssertionError("database must not be used without DATABASE_URL")

    monkeypatch.setattr(nylas_routes, "get_sessionmaker", fail)
    monkeypatch.setattr(nylas_routes, "mark_processed", fail)
    body = webhook_body()
    for _ in range(2):  # a repeated delivery is processed normally, too
        response = post_events(make_client(), body, sign(body))
        assert response.status_code == 200
