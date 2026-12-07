"""Today's unread emails (nylas_service.list_unread_today), used by the chain's step 1
and the "Show" page. The SDK client is a MagicMock; responses are decoded with the real
SDK Message model from a hand-written fixture."""

import logging
from dataclasses import fields
from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastapi.testclient import TestClient
from nylas.models.messages import Message
from nylas.models.response import ListResponse

from app.api import routes
from app.config import Settings
from app.main import app
from app.services import briefing, nylas_service
from tests.conftest import load_fixture, mock_client

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 11, 30, 10, 0, tzinfo=BERLIN)
SETTINGS = Settings(nylas_api_key="test-key", http_timeout=5.0, timezone="Europe/Berlin")
GRANT = "grant-test"

NOW_TS = 1796029200  # NOW as a Unix timestamp
MIDNIGHT = NOW_TS - 10 * 3600  # 30 November 2026, 00:00 in Berlin


def sdk_messages(data=None) -> ListResponse:
    raw = load_fixture("nylas_messages.json")
    if data is not None:
        raw["data"] = data
    return ListResponse.from_dict(raw, Message)


def message(id_, minutes_ago, sender="x@example.com", name=None, subject="s", unread=True):
    sender_entry = {"email": sender, **({"name": name} if name is not None else {})}
    return {"id": id_, "grant_id": GRANT, "from": [sender_entry], "subject": subject,
            "date": NOW_TS - minutes_ago * 60, "unread": unread}


class Raw:
    """Stand-in for an SDK object whose data the SDK itself would not decode."""

    def __init__(self, data):
        self.data = data

    def to_dict(self):
        return dict(self.data)


@pytest.fixture
def fake_client(monkeypatch):
    fake = MagicMock()
    fake.messages.list.return_value = sdk_messages()
    monkeypatch.setattr(nylas_service, "get_nylas_client", lambda: fake)
    monkeypatch.setattr(nylas_service, "today", lambda tz: NOW.astimezone(tz).date())
    return fake


def test_request_asks_for_todays_unread_inbox_without_bodies(fake_client):
    nylas_service.list_unread_today(GRANT, SETTINGS)
    fake_client.messages.list.assert_called_once_with(
        GRANT,
        query_params={
            "in": "INBOX",
            "unread": True,
            "received_after": MIDNIGHT,  # local midnight in TIMEZONE
            "limit": 20,
            "select": "id,grant_id,from,subject,date,unread",  # no body, no snippet
        },
        overrides={"timeout": 5.0},
    )


def test_fixture_keeps_only_unread_from_today(fake_client, caplog):
    with caplog.at_level(logging.INFO, logger="app.services.nylas_service"):
        emails = nylas_service.list_unread_today(GRANT, SETTINGS)
    # msg-11h is unread but from yesterday; msg-2h, msg-3h... are read; two are malformed.
    assert emails == [nylas_service.InboxEmail(
        id="msg-latest", received=NOW_TS - 48 * 60, sender="Alice Example", subject="Lecture moved to room 204")]
    assert "nylas: 8 messages fetched, 1 unread today" in caplog.text


def test_an_email_carries_no_body_or_snippet():
    assert [f.name for f in fields(nylas_service.InboxEmail)] == ["id", "received", "sender", "subject"]


def test_midnight_is_inclusive_and_newest_first(fake_client):
    data = [message("before", 10 * 60 + 1), message("at", 10 * 60), message("new", 5), message("mid", 60)]
    fake_client.messages.list.return_value = sdk_messages(data=data)
    assert [e.id for e in nylas_service.list_unread_today(GRANT, SETTINGS)] == ["new", "mid", "at"]


def test_read_messages_are_dropped_even_if_the_filter_is_ignored(fake_client):
    data = [message("read", 5, unread=False), message("unread", 6)]
    fake_client.messages.list.return_value = sdk_messages(data=data)
    assert [e.id for e in nylas_service.list_unread_today(GRANT, SETTINGS)] == ["unread"]


def test_at_most_20_newest(fake_client):
    data = [message(f"m{i}", i) for i in range(1, 26)]
    fake_client.messages.list.return_value = sdk_messages(data=data)
    emails = nylas_service.list_unread_today(GRANT, SETTINGS)
    assert [e.id for e in emails] == [f"m{i}" for i in range(1, 21)]


def test_sender_name_else_address_truncation_and_default_subject(fake_client):
    data = [message("a", 1, sender="a@example.com", name="Ann"), message("b", 2, sender="b@example.com", name=""),
            message("c", 3, subject=""), message("d", 4, name="x" * 100, subject="y" * 100)]
    fake_client.messages.list.return_value = sdk_messages(data=data)
    a, b, c, d = nylas_service.list_unread_today(GRANT, SETTINGS)
    assert (a.sender, b.sender, c.subject) == ("Ann", "b@example.com", "(no subject)")
    assert len(d.sender) == nylas_service.SENDER_MAX and d.sender.endswith("…")
    assert len(d.subject) == nylas_service.SUBJECT_MAX and d.subject.endswith("…")


def test_malformed_messages_are_skipped_and_only_counted(fake_client, caplog):
    raws = [message("ok", 1, sender="alice@example.com", name="Alice", subject="Lecture moved")]
    raws.append({"grant_id": GRANT, "subject": "SECRET-NO-ID", "date": NOW_TS - 60})
    raws.append({"id": "m-bad-date", "grant_id": GRANT, "subject": "SECRET-BAD-DATE", "date": "yesterday"})
    raws.append({"id": "m-no-from", "grant_id": GRANT, "subject": "SECRET-NO-FROM", "date": NOW_TS - 60})
    raws.append({"id": "m-blank", "grant_id": GRANT, "subject": "SECRET-BLANK", "date": NOW_TS - 60,
                 "from": [{"name": "Nobody", "email": "  "}]})
    fake_client.messages.list.return_value = ListResponse(data=[Raw(r) for r in raws], request_id="r")
    with caplog.at_level(logging.DEBUG, logger="app.services.nylas_service"):
        emails = nylas_service.list_unread_today(GRANT, SETTINGS)
    assert [e.id for e in emails] == ["ok"]
    assert "nylas: skipped 4 malformed messages of 5" in caplog.text
    for secret in ["SECRET", "Lecture moved", "alice@example.com", "Alice", "Nobody", GRANT, "m-bad-date"]:
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "settings, grant", [(SETTINGS, None), (Settings(nylas_api_key=None), GRANT)], ids=["no-grant", "no-key"]
)
def test_not_configured_raises_and_never_calls_nylas(fake_client, settings, grant):
    with pytest.raises(nylas_service.NylasNotConfiguredError):
        nylas_service.list_unread_today(grant, settings)
    fake_client.messages.list.assert_not_called()


def test_fetched_on_request_never_cached(fake_client):
    nylas_service.list_unread_today(GRANT, SETTINGS)
    nylas_service.list_unread_today(GRANT, SETTINGS)
    assert fake_client.messages.list.call_count == 2


def test_the_start_page_fetches_no_emails(fake_client, monkeypatch):
    monkeypatch.setattr(
        routes, "build_briefing",
        lambda settings, **kw: briefing.build_briefing(
            SETTINGS, client=mock_client(lambda r: httpx2.Response(404)), grant_id=GRANT),
    )
    html = TestClient(app).get("/").text
    fake_client.messages.list.assert_not_called()
    assert "Lecture moved" not in html and "Alice" not in html
