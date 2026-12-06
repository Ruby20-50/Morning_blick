"""build_facts: pure, offline; values and counts only."""

from app.schemas.briefing import EmailItem, EmailSection, ScheduleItem, ScheduleSection, WeatherSection
from app.services.facts import build_facts

WEATHER = WeatherSection.from_items(["8 °C, Overcast", "Today 4–9 °C · rain chance 60 %"])
SCHEDULE = ScheduleSection.from_items([ScheduleItem(title="SECRET-EVENT", time="09:00"), ScheduleItem(title="b")])
EMAILS = EmailSection.from_items([EmailItem(sender="SECRET-SENDER", subject="SECRET-SUBJECT")])


def test_all_sources_ok():
    assert build_facts(WEATHER, SCHEDULE, EMAILS) == [
        "Weather: 8 °C, Overcast; Today 4–9 °C · rain chance 60 %",
        "Appointments today: 2",
        "New emails (last 24 h): 1",
    ]


def test_no_date_line():
    facts = build_facts(WEATHER, SCHEDULE, EMAILS)
    assert len(facts) == 3
    assert not any(line.startswith(("Today:", "Date:")) for line in facts)


def test_counts_only_never_titles_or_email_content():
    text = "\n".join(build_facts(WEATHER, SCHEDULE, EMAILS))
    assert "SECRET" not in text


def test_empty_sources_give_zero_and_no_data():
    facts = build_facts(WeatherSection.from_items([]), ScheduleSection.from_items([]), EmailSection.from_items([]))
    assert facts == ["Weather: no data", "Appointments today: 0", "New emails (last 24 h): 0"]


def test_unavailable_sources_keep_their_line():
    facts = build_facts(WeatherSection.unavailable(), ScheduleSection.unavailable(), EmailSection.unavailable())
    assert facts == [
        "Weather: unavailable",
        "Appointments today: unavailable",
        "New emails (last 24 h): unavailable",
    ]


def test_a_full_email_card_is_a_lower_bound():
    five = EmailSection.from_items([EmailItem(sender="s", subject="x")] * 5)
    assert build_facts(WEATHER, SCHEDULE, five)[2] == "New emails (last 24 h): 5 or more"
    four = EmailSection.from_items([EmailItem(sender="s", subject="x")] * 4)
    assert build_facts(WEATHER, SCHEDULE, four)[2] == "New emails (last 24 h): 4"
