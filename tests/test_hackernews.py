"""Hacker News tests (the chain's news source since U1). All HTTP goes through
httpx2.MockTransport."""

import json
import logging
import re
import threading
import time

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.api import plan_routes, routes
from app.config import Settings
from app.main import app
from app.schemas.briefing import NewsItem
from app.services import briefing, hackernews, http
from tests.conftest import load_fixture, mock_client

SETTINGS = Settings()
COUNT = 5  # the count these tests were written for (the old HN_STORY_COUNT default)
TOP = load_fixture("hn_topstories.json")
ITEMS = load_fixture("hn_items.json")
ITEM_PATH = re.compile(r"^/v0/item/(\d+)\.json$")


def json_response(payload) -> httpx2.Response:
    # Response(json=None) sends an empty body; the real API sends the literal `null`.
    return httpx2.Response(200, content=json.dumps(payload), headers={"content-type": "application/json"})


def hn_handler(top=TOP, items=ITEMS, calls: list | None = None, item_override=None):
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "hacker-news.firebaseio.com"
        if calls is not None:
            calls.append(request.url.path)
        if request.url.path == "/v0/topstories.json":
            return json_response(top)
        match = ITEM_PATH.match(request.url.path)
        assert match, request.url.path
        if item_override:
            response = item_override(int(match[1]), request)
            if response is not None:
                return response
        return json_response(items.get(match[1]))

    return handler


def test_happy_path_skips_bad_items_and_keeps_rank_order():
    calls: list[str] = []
    section = hackernews.get_news_section(mock_client(hn_handler(calls=calls)), SETTINGS, COUNT)

    assert section.status == "ok"
    assert section.items == [
        NewsItem(id=9001, title="Show HN: Tea & Biscuits, a tiny scheduler", url="https://example.com/tea"),
        # No url -> HN item page
        NewsItem(id=9005, title="Ask HN: How do you take notes?", url="https://news.ycombinator.com/item?id=9005"),
        NewsItem(id=9007, title="Acme (YC W24) is hiring engineers", url="https://acme.example/jobs"),
        # Non-http url -> HN item page instead
        NewsItem(id=9008, title="Suspicious link", url="https://news.ycombinator.com/item?id=9008"),
        NewsItem(id=9009, title="A story about <b>bold</b> HTML", url="http://example.org/bold"),
    ]
    # topstories + count + BACKFILL item requests; 9011/9012 are never fetched.
    assert calls[0] == "/v0/topstories.json"
    assert sorted(calls[1:]) == [f"/v0/item/{i}.json" for i in range(9001, 9011)]


def test_story_count_setting_is_respected():
    section = hackernews.get_news_section(mock_client(hn_handler()), SETTINGS, 2)
    assert [item.title for item in section.items] == [
        "Show HN: Tea & Biscuits, a tiny scheduler",
        "Ask HN: How do you take notes?",
    ]


def test_items_are_fetched_concurrently():
    active = 0
    peak = 0
    lock = threading.Lock()

    def slow_item(item_id, request):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.2)
        with lock:
            active -= 1
        return None

    started = time.monotonic()
    hackernews.get_news_section(mock_client(hn_handler(item_override=slow_item)), SETTINGS, COUNT)
    elapsed = time.monotonic() - started
    assert peak > 1
    assert elapsed < 1.0  # 10 items x 0.2 s sequentially would be 2 s


def test_topstories_timeout_raises_and_the_chain_gets_no_news(caplog, monkeypatch):
    def handler(request):
        raise httpx2.ReadTimeout("timed out", request=request)

    with pytest.raises(httpx2.ReadTimeout):
        hackernews.get_news_section(mock_client(handler), SETTINGS, COUNT)
    # The chain then goes on without picks and logs the type only.
    monkeypatch.setattr(http, "make_http_client", lambda settings: mock_client(handler))
    with caplog.at_level(logging.WARNING):
        assert plan_routes.fetch_news(SETTINGS) == []
    assert "chain: news unavailable: ReadTimeout" in caplog.text


def test_single_item_timeout_is_skipped(caplog):
    def flaky(item_id, request):
        if item_id == 9001:
            raise httpx2.ReadTimeout("timed out", request=request)
        return None

    with caplog.at_level(logging.WARNING):
        section = hackernews.get_news_section(mock_client(hn_handler(item_override=flaky)), SETTINGS, COUNT)
    titles = [item.title for item in section.items]
    assert "Show HN: Tea & Biscuits, a tiny scheduler" not in titles
    assert titles[-1] == "Sixth valid story"  # backfilled
    assert "hackernews: 1 of 10 item requests failed" in caplog.text
    # Titles are never logged.
    assert "Ask HN" not in caplog.text


def test_all_item_requests_failing_raises():
    def broken(item_id, request):
        return httpx2.Response(500)

    with pytest.raises(httpx2.HTTPStatusError):
        hackernews.get_news_section(mock_client(hn_handler(item_override=broken)), SETTINGS, COUNT)


@pytest.mark.parametrize("top", [None, {"0": 1}, "9001"], ids=["null", "object", "string"])
def test_malformed_topstories_raises(top):
    with pytest.raises(ValueError):
        hackernews.get_news_section(mock_client(hn_handler(top=top)), SETTINGS, COUNT)


def test_empty_topstories_is_empty():
    section = hackernews.get_news_section(mock_client(hn_handler(top=[])), SETTINGS, COUNT)
    assert section.status == "empty"


def test_malformed_and_null_items_are_skipped():
    top = [1, 2, 3, 4, 5, "x", True, 6]
    items = {
        "1": None,
        "2": {"id": "not-a-number", "title": "bad id"},
        "3": {"id": 3, "title": 12345},  # title must be a string
        "4": [1, 2],
        "5": {"id": 5, "title": "   ", "type": "story"},
        "6": {"id": 6, "title": "The only good one", "type": "story"},
    }
    section = hackernews.get_news_section(mock_client(hn_handler(top=top, items=items)), SETTINGS, COUNT)
    assert section.items == [NewsItem(id=6, title="The only good one", url="https://news.ycombinator.com/item?id=6")]


def test_cache_hit_avoids_second_round_trip():
    calls: list[str] = []
    client = mock_client(hn_handler(calls=calls))
    first = hackernews.get_news_section(client, SETTINGS, COUNT)
    count = len(calls)
    second = hackernews.get_news_section(client, SETTINGS, COUNT)
    assert first == second
    assert len(calls) == count == 11


def test_the_start_page_makes_no_hacker_news_request(monkeypatch):
    calls = []
    client = mock_client(hn_handler(calls=calls))
    monkeypatch.setattr(routes, "build_briefing", lambda settings, **kwargs: briefing.build_briefing(settings, client=client))
    TestClient(app).get("/")
    assert not any(path.startswith("/v0/") for path in calls)  # news is fetched by the chain only


def test_the_chain_asks_for_the_latest_10(monkeypatch):
    seen = []
    monkeypatch.setattr(hackernews, "get_news_section",
                        lambda client, settings, count: seen.append(count) or hackernews.NewsSection())
    plan_routes.fetch_news(SETTINGS)
    assert seen == [10]
