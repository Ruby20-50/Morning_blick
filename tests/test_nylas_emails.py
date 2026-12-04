"""Newest inbox emails for the Emails card. The SDK client is a MagicMock;
responses are decoded with the real SDK Message model from a hand-written fixture."""

import logging
import re
from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastapi.testclient import TestClient
from nylas.models.errors import NylasSdkTimeoutError
from nylas.models.messages import Message
from nylas.models.response import ListResponse

from app.api import routes
from app.config import Settings
from app.main import app
from app.schemas.briefing import EmailItem
from app.services import briefing, nylas_service
from tests.conftest import load_fixture, mock_client

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 11, 30, 10, 0, tzinfo=BERLIN)
SETTINGS = Settings(nylas_api_key="test-key", http_timeout=5.0, timezone="Europe/Berlin")
GRANT = "grant-test"

NOW_TS = 1796029200  # NOW as a Unix timestamp
CUTOFF = NOW_TS - 24 * 3600
EXPECTED_ORDER = ["Alice Example", "noreply@bank.example", "Dave", "Bob Builder", "carol@example.com"]


def sdk_messages(data=None) -> ListResponse:
    raw = load_fixture("nylas_messages.json")
    if data is not None:
        raw["data"] = data
    return ListResponse.from_dict(raw, Message)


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
    monkeypatch.setattr(nylas_service, "now_in", lambda tz: NOW.astimezone(tz))
    return fake


def test_request_asks_only_for_what_the_card_needs(fake_client):
    nylas_service.get_email_section(GRANT, SETTINGS)
    fake_client.messages.list.assert_called_once_with(
        GRANT,
        query_params={
            "in": "INBOX",
            "received_after": CUTOFF,  # rolling window: now minus 24 hours
            "limit": 5,
            "select": "id,grant_id,from,subject,snippet,date,unread",
        },
        overrides={"timeout": 5.0},
    )


def test_mapping_and_newest_first(fake_client):
    section = nylas_service.get_email_section(GRANT, SETTINGS)
    assert section.status == "ok"
    assert [item.sender for item in section.items] == EXPECTED_ORDER
    assert section.items[0] == EmailItem(
        sender="Alice Example",
        subject="Lecture moved to room 204",
        snippet="Hi all, today's lecture takes place in room 204.",
        unread=True,
    )
    assert [item.unread for item in section.items] == [True, False, False, True, False]


def test_23_hours_old_shows_and_25_hours_old_does_not(fake_client, caplog):
    with caplog.at_level(logging.INFO, logger="app.services.nylas_service"):
        subjects = [item.subject for item in nylas_service.get_email_section(GRANT, SETTINGS).items]
    assert subjects[-1].startswith("A very long subject")  # msg-23h
    assert "Older than 24 hours" not in subjects  # msg-25h, dropped on our side
    assert "nylas: dropped 1 messages older than 24 h" in caplog.text


def test_boundary_is_inclusive_on_our_side(fake_client):
    data = [
        {"id": "at", "grant_id": GRANT, "from": [{"email": "at@example.com"}], "subject": "at", "date": CUTOFF},
        {"id": "before", "grant_id": GRANT, "from": [{"email": "b@example.com"}], "subject": "b", "date": CUTOFF - 1},
    ]
    fake_client.messages.list.return_value = sdk_messages(data=data)
    assert [i.subject for i in nylas_service.get_email_section(GRANT, SETTINGS).items] == ["at"]


def test_at_most_five_newest(fake_client):
    data = load_fixture("nylas_messages.json")["data"]
    data.append({"id": "extra", "grant_id": GRANT, "from": [{"email": "x@example.com"}],
                 "subject": "Extra", "date": NOW_TS - 60})
    fake_client.messages.list.return_value = sdk_messages(data=data)
    items = nylas_service.get_email_section(GRANT, SETTINGS).items
    assert len(items) == 5
    assert items[0].subject == "Extra"
    assert "carol@example.com" not in [i.sender for i in items]  # the oldest of six recent ones


def test_sender_without_name_uses_address(fake_client):
    items = nylas_service.get_email_section(GRANT, SETTINGS).items
    assert items[1].sender == "noreply@bank.example"  # "name" absent
    assert items[4].sender == "carol@example.com"  # "name" empty


def test_long_text_is_truncated_and_missing_subject_has_default(fake_client):
    items = nylas_service.get_email_section(GRANT, SETTINGS).items
    carol = items[4]
    assert len(carol.subject) == nylas_service.SUBJECT_MAX and carol.subject.endswith("…")
    assert len(carol.snippet) <= nylas_service.SNIPPET_MAX and carol.snippet.endswith("…")
    assert "\n" not in carol.snippet and carol.snippet.startswith("Hello team, please find")
    assert items[2].subject == "(no subject)" and items[2].snippet == ""
    long_name = nylas_service._truncate("x" * 100, nylas_service.SENDER_MAX)
    assert len(long_name) == nylas_service.SENDER_MAX


def test_malformed_messages_are_skipped_and_only_counted(fake_client, caplog):
    raws = [m.to_dict() for m in sdk_messages().data]
    raws.append({"grant_id": GRANT, "subject": "SECRET-NO-ID", "date": NOW_TS - 60})
    raws.append({"id": "m-bad-date", "grant_id": GRANT, "subject": "SECRET-BAD-DATE", "date": "yesterday"})
    raws.append({"id": "m-no-from", "grant_id": GRANT, "subject": "SECRET-NO-FROM", "date": NOW_TS - 60})
    raws.append({"id": "m-empty-from", "grant_id": GRANT, "subject": "SECRET-EMPTY", "date": NOW_TS - 60, "from": []})
    raws.append({"id": "m-blank", "grant_id": GRANT, "subject": "SECRET-BLANK", "date": NOW_TS - 60,
                 "from": [{"name": "Nobody", "email": "  "}]})
    fake_client.messages.list.return_value = ListResponse(data=[Raw(r) for r in raws], request_id="r")
    with caplog.at_level(logging.DEBUG, logger="app.services.nylas_service"):
        items = nylas_service.get_email_section(GRANT, SETTINGS).items
    # Fixture: no date, no sender address. Added: no id, text date, no "from", empty "from", blank address.
    assert "nylas: skipped 7 malformed messages of 13" in caplog.text
    subjects = [i.subject for i in items]
    assert "Message without a date" not in subjects and "Sender without an address" not in subjects
    assert not any(s.startswith("SECRET") for s in subjects)
    assert [i.sender for i in items] == EXPECTED_ORDER  # an unknown sender with an address still shows
    for secret in ["SECRET", "Lecture moved", "alice@example.com", "Alice", "Ghost", GRANT]:
        assert secret not in caplog.text


def test_empty_inbox(fake_client):
    fake_client.messages.list.return_value = sdk_messages(data=[])
    section = nylas_service.get_email_section(GRANT, SETTINGS)
    assert section.status == "empty" and section.items == []


def test_only_old_emails_give_empty_card(fake_client):
    data = [m for m in load_fixture("nylas_messages.json")["data"] if m["id"] == "msg-25h"]
    fake_client.messages.list.return_value = sdk_messages(data=data)
    assert nylas_service.get_email_section(GRANT, SETTINGS).status == "empty"


@pytest.mark.parametrize(
    "settings, grant",
    [(SETTINGS, None), (Settings(nylas_api_key=None), GRANT)],
    ids=["no-grant", "no-key"],
)
def test_not_configured_is_unavailable_and_never_calls_nylas(fake_client, settings, grant):
    with pytest.raises(nylas_service.NylasNotConfiguredError):
        nylas_service.get_email_section(grant, settings)
    result = briefing.build_briefing(settings, client=mock_client(lambda r: httpx2.Response(404)), grant_id=grant)
    assert result.emails.status == "unavailable"
    fake_client.messages.list.assert_not_called()


def test_timeout_makes_section_unavailable_without_logging_details(fake_client, caplog):
    fake_client.messages.list.side_effect = NylasSdkTimeoutError(url="https://api.example/grant-test", timeout=5.0)
    with caplog.at_level(logging.DEBUG):
        result = briefing.build_briefing(SETTINGS, client=mock_client(lambda r: httpx2.Response(404)), grant_id=GRANT)
    assert result.emails.status == "unavailable"
    assert "briefing provider failed: provider=emails error=NylasSdkTimeoutError status=- elapsed=" in caplog.text
    assert "grant-test" not in caplog.text


def test_cache_hit_avoids_second_round_trip(fake_client):
    first = nylas_service.get_email_section(GRANT, SETTINGS)
    second = nylas_service.get_email_section(GRANT, SETTINGS)
    assert first == second
    assert fake_client.messages.list.call_count == 1
    nylas_service.get_email_section("other-grant", SETTINGS)  # cached per grant
    assert fake_client.messages.list.call_count == 2


def test_failures_are_not_cached(fake_client):
    fake_client.messages.list.side_effect = [RuntimeError("boom"), sdk_messages()]
    with pytest.raises(RuntimeError):
        nylas_service.get_email_section(GRANT, SETTINGS)
    assert nylas_service.get_email_section(GRANT, SETTINGS).status == "ok"


def test_page_renders_emails_as_plain_escaped_text(fake_client, monkeypatch):
    hostile = '<script>alert("x")</script><a href="https://evil.example">click</a>'
    data = load_fixture("nylas_messages.json")["data"]
    data[3]["subject"] = hostile  # msg-latest
    fake_client.messages.list.return_value = sdk_messages(data=data)

    def fake_build(settings, **kwargs):
        return briefing.build_briefing(
            SETTINGS, client=mock_client(lambda r: httpx2.Response(404)), grant_id=kwargs.get("grant_id")
        )

    monkeypatch.setattr(routes, "build_briefing", fake_build)
    app.dependency_overrides[routes.get_settings] = lambda: Settings(nylas_api_key="k", nylas_grant_id=GRANT)
    try:
        html = TestClient(app).get("/").text
    finally:
        app.dependency_overrides.clear()
    start = html.index('<section class="card emails">')
    card = html[start : html.index("</section>", start)]
    assert "<script>" not in card and "<a " not in card
    assert "&lt;script&gt;" in card
    assert "Alice Example" in card and "Unread: " in card
    assert card.count("<li>") == 5
    # No date or time on the card.
    # ("November" in a snippet is message text, so match label shapes, not the bare word.)
    for text in ["Today", "Yesterday", "email-date", "09:12", "07:45"]:
        assert text not in card
    assert not re.search(r"\b\d{1,2}:\d{2}\b", card)  # clock time
    assert not re.search(r"\b\d{1,2} (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b", card)  # "28 Nov"


def test_empty_card_text(fake_client, monkeypatch):
    fake_client.messages.list.return_value = sdk_messages(data=[])
    monkeypatch.setattr(
        routes,
        "build_briefing",
        lambda settings, **kw: briefing.build_briefing(
            SETTINGS, client=mock_client(lambda r: httpx2.Response(404)), grant_id=GRANT
        ),
    )
    html = TestClient(app).get("/").text
    start = html.index('<section class="card emails">')
    card = html[start : html.index("</section>", start)]
    assert "No new emails in the last 24 hours" in card and "<ul>" not in card
