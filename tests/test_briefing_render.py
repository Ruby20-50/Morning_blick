"""Rendering tests for index.html driven by a Briefing object (no network)."""

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.main import app
from app.schemas.briefing import (
    Briefing,
    DateSection,
    EmailCountSection,
    TaskSection,
    NewsPick,
    PlanSection,
    ScheduleItem,
    ScheduleSection,
    WeatherSection,
)

client = TestClient(app)

# Strings index() used to hardcode; none may leak into a page rendered from other data.
OLD_PLACEHOLDERS = [
    "8 °C, light clouds",
    "Rain expected after 16:00",
    "S-Bahn Ring: delays between Ostkreuz and Treptower Park this morning.",
    "Review lecture notes",
    "Push milestone 1",
]


def sentinel_briefing() -> Briefing:
    return Briefing(
        date=DateSection(label="SENTINEL-DATE"),
        weather=WeatherSection.from_items(["SENTINEL-WEATHER-1", "SENTINEL-WEATHER-2"]),
        schedule=ScheduleSection.from_items(
            [
                ScheduleItem(title="SENTINEL-EVENT", time="09:00"),
                ScheduleItem(title="SENTINEL-ALLDAY", all_day=True),
            ]
        ),
        emails=EmailCountSection(
            status="ok", counts={"advertising": 3, "school": 0, "work": 1, "events": 0, "other": 0}
        ),
        tasks=TaskSection.from_items([]),
        plan=PlanSection(reading=[
            NewsPick(id=101, title="SENTINEL-NEWS-LINK", url="https://example.com/story", why="SENTINEL-WHY-1"),
            NewsPick(id=102, title="SENTINEL-NEWS-NOLINK", why="SENTINEL-WHY-2"),
        ]),
    )


def render(monkeypatch, briefing: Briefing) -> str:
    monkeypatch.setattr(routes, "build_briefing", lambda settings, **kwargs: briefing)
    response = client.get("/")
    assert response.status_code == 200
    return response.text


def card_html(html: str, css_class: str) -> str:
    start = html.index(f'<section class="card {css_class}">')
    return html[start : html.index("</section>", start)]


def test_sentinels_render_and_placeholders_do_not(monkeypatch):
    html = render(monkeypatch, sentinel_briefing())
    for sentinel in [
        "SENTINEL-DATE",
        "Weather: SENTINEL-WEATHER-1",
        "Weather: SENTINEL-WEATHER-2",
        "SENTINEL-NEWS-LINK",
        "SENTINEL-NEWS-NOLINK",
        "09:00 SENTINEL-EVENT",
        "All day · SENTINEL-ALLDAY",
    ]:
        assert sentinel in html
    for old in OLD_PLACEHOLDERS:
        assert old not in html
    assert "No data yet" not in html
    assert "Currently unavailable" not in html
    assert "Berlin updates" not in html and 'class="card updates"' not in html
    assert 'class="card weather"' not in html


def test_facts_card_shows_exactly_the_build_facts_lines(monkeypatch):
    from app.services.facts import build_facts

    briefing = sentinel_briefing()
    facts = card_html(render(monkeypatch, briefing), "facts")
    assert "<h2>Facts for today&#39;s plan</h2>" in facts or "<h2>Facts for today's plan</h2>" in facts
    assert "SENTINEL-DATE" not in facts  # the date is in the page header only
    assert facts.count("<li>") == len(build_facts(briefing))
    for line in build_facts(briefing):
        assert f"<li>{line}</li>" in facts
    assert "<li>Appointment: 09:00 SENTINEL-EVENT</li>" in facts
    # Emails: the counts per category only; news is not a fact any more.
    assert "<li>Emails: advertising 3, school 0, work 1, events 0, other 0</li>" in facts
    assert "SENTINEL-NEWS" not in facts


@pytest.mark.parametrize(
    "field, line",
    [
        ("weather", "Weather: unavailable"),
        ("schedule", "Appointments: unavailable"),
        ("emails", "Emails: unavailable"),
        ("tasks", "Open tasks: unavailable"),
        ("plan", "Interests: unavailable"),
    ],
)
def test_facts_line_says_unavailable(monkeypatch, field, line):
    briefing = sentinel_briefing()
    section_cls = type(getattr(briefing, field))
    setattr(briefing, field, section_cls.unavailable())
    facts = card_html(render(monkeypatch, briefing), "facts")
    assert f"<li>{line}</li>" in facts  # the line stays, nothing disappears
    assert "Currently unavailable" not in facts


def test_news_link_has_safe_rel(monkeypatch):
    html = render(monkeypatch, sentinel_briefing())
    assert (
        '<a href="https://example.com/story" rel="noopener noreferrer" target="_blank">SENTINEL-NEWS-LINK</a>'
        in html
    )


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "data:text/html,x", "ftp://example.com/x", "//example.com", "https://"]
)
def test_non_http_urls_are_not_linked(monkeypatch, url):
    briefing = sentinel_briefing()
    briefing.plan.reading = [NewsPick(id=103, title="SENTINEL-BADLINK", url=url, why="why")]
    news = card_html(render(monkeypatch, briefing), "reading")
    assert "SENTINEL-BADLINK" in news
    assert "<a " not in news


def test_external_text_is_autoescaped(monkeypatch):
    briefing = sentinel_briefing()
    briefing.plan.reading = [NewsPick(id=104, title="<script>alert(1)</script>", why="<b>why</b>")]
    briefing.weather = WeatherSection.from_items(['<img src=x onerror="x">'])
    html = render(monkeypatch, briefing)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<b>why</b>" not in html and "&lt;b&gt;why&lt;/b&gt;" in html
    assert "<img src=x" not in html


SECTIONS = {
    # briefing field -> (card css class, section class, text shown when empty)
    "schedule": ("tasks", ScheduleSection, "No appointments today"),
}


@pytest.mark.parametrize("field", SECTIONS)
def test_unavailable_state(monkeypatch, field):
    css, section_cls, _ = SECTIONS[field]
    briefing = sentinel_briefing()
    setattr(briefing, field, section_cls.unavailable())
    html = render(monkeypatch, briefing)
    card = card_html(html, css)
    assert "Currently unavailable" in card
    assert "<ul>" not in card
    # The other sections still render normally.
    assert html.count("Currently unavailable") == 1


@pytest.mark.parametrize("field", SECTIONS)
def test_empty_state(monkeypatch, field):
    css, section_cls, empty_text = SECTIONS[field]
    briefing = sentinel_briefing()
    setattr(briefing, field, section_cls.from_items([]))
    assert getattr(briefing, field).status == "empty"
    card = card_html(render(monkeypatch, briefing), css)
    assert empty_text in card
    assert "<ul>" not in card
    assert "Currently unavailable" not in card


def test_default_page_without_network():
    # conftest blocks the network, so every live provider renders "unavailable"
    # while the date, form and footer still render.
    html = client.get("/").text
    facts = card_html(html, "facts")
    for line in ["Weather: unavailable", "Appointments: unavailable", "Emails: unavailable",
                 "Open tasks: unavailable", "Interests: unavailable"]:
        assert f"<li>{line}</li>" in facts
    assert "Berlin updates" not in html
    assert "Currently unavailable" in card_html(html, "tasks")
    for old in OLD_PLACEHOLDERS:
        assert old not in html
    assert "No picks yet" in card_html(html, "reading")
    assert 'action="/ask"' in html


# --- U1: removed cards, "Worth reading today", "Show" links ----------------------------

def test_email_list_and_article_list_cards_are_gone(monkeypatch):
    html = render(monkeypatch, sentinel_briefing())
    assert 'class="card emails"' not in html and 'class="card news"' not in html
    assert "Most recent news" not in html and "<h2>Emails</h2>" not in html
    assert "/nylas/recent-emails" not in html


def test_worth_reading_card_shows_title_links_and_why(monkeypatch):
    card = card_html(render(monkeypatch, sentinel_briefing()), "reading")
    assert "<h2>Worth reading today</h2>" in card
    assert '<a href="https://example.com/story" rel="noopener noreferrer" target="_blank">SENTINEL-NEWS-LINK</a>' in card
    assert '<span class="why">SENTINEL-WHY-1</span>' in card
    assert "SENTINEL-NEWS-NOLINK" in card and card.count("<a ") == 1


def test_worth_reading_empty_state(monkeypatch):
    briefing = sentinel_briefing()
    briefing.plan.reading = []
    card = card_html(render(monkeypatch, briefing), "reading")
    assert "No picks yet" in card and "<ul>" not in card


def test_show_links_only_for_categories_above_zero(monkeypatch):
    facts = card_html(render(monkeypatch, sentinel_briefing()), "facts")
    assert '<a href="/emails?category=advertising">Show advertising (3)</a>' in facts
    assert '<a href="/emails?category=work">Show work (1)</a>' in facts
    for category in ["school", "events", "other"]:
        assert f"category={category}" not in facts


@pytest.mark.parametrize("emails, line", [
    (EmailCountSection(status="empty"), "Emails: not sorted yet"),
    (EmailCountSection.unavailable(), "Emails: unavailable"),
])
def test_no_show_links_when_not_sorted_or_unavailable(monkeypatch, emails, line):
    briefing = sentinel_briefing()
    briefing.emails = emails
    facts = card_html(render(monkeypatch, briefing), "facts")
    assert f"<li>{line}</li>" in facts and "/emails?" not in facts
