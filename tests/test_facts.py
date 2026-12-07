"""build_facts: the one list the Facts card shows and the plan model receives. Pure."""

from datetime import date

from app.schemas.briefing import (
    Briefing,
    DateSection,
    EmailItem,
    EmailSection,
    NewsItem,
    NewsSection,
    PlanSection,
    ScheduleItem,
    ScheduleSection,
    TaskItem,
    TaskSection,
    WeatherSection,
)
from app.services.facts import build_facts


def briefing(**sections) -> Briefing:
    values = dict(
        date=DateSection(label="Monday, 07 December 2026"),
        weather=WeatherSection.from_items(["8 °C, Overcast", "Today 4–9 °C · rain chance 60 %"]),
        schedule=ScheduleSection.from_items(
            [ScheduleItem(title="Standup", time="09:00"), ScheduleItem(title="Conference", all_day=True)]
        ),
        tasks=TaskSection.from_items(
            [
                TaskItem(id=1, title="Buy milk", due_date=date(2026, 12, 8)),
                TaskItem(id=2, title="Read chapter 3"),
                TaskItem(id=3, title="DONE-TASK", done=True),
            ]
        ),
        emails=EmailSection.from_items(
            [EmailItem(sender="SECRET-SENDER", subject="SECRET-SUBJECT", snippet="SECRET-SNIPPET")]
        ),
        news=NewsSection.from_items([NewsItem(id=9001, title="Show HN: Tea"), NewsItem(id=9005, title="Ask HN")]),
        plan=PlanSection(status="empty", interests="Python, cycling"),
    )
    values.update(sections)
    return Briefing(**values)


def test_all_sources_ok_in_order():
    assert build_facts(briefing()) == [
        "Weather: 8 °C, Overcast",
        "Weather: Today 4–9 °C · rain chance 60 %",
        "Appointment: 09:00 Standup",
        "Appointment: all day Conference",
        "Open task: Buy milk (due 2026-12-08)",
        "Open task: Read chapter 3",
        "New emails (last 24 h): 1",
        "News 9001: Show HN: Tea",
        "News 9005: Ask HN",
        "Interests: Python, cycling",
    ]


def test_open_tasks_are_included_done_tasks_are_not():
    text = "\n".join(build_facts(briefing()))
    assert "Buy milk" in text and "Read chapter 3" in text
    assert "DONE-TASK" not in text


def test_emails_are_a_count_never_sender_subject_or_text():
    text = "\n".join(build_facts(briefing()))
    assert "SECRET" not in text


def test_no_date_line():
    assert not any("December" in line or line.startswith(("Today", "Date")) for line in build_facts(briefing()))


def test_empty_sources():
    facts = build_facts(
        briefing(
            weather=WeatherSection.from_items([]),
            schedule=ScheduleSection.from_items([]),
            tasks=TaskSection.from_items([TaskItem(id=3, title="x", done=True)]),
            emails=EmailSection.from_items([]),
            news=NewsSection.from_items([]),
            plan=PlanSection(status="empty"),
        )
    )
    assert facts == [
        "Weather: no data",
        "Appointments today: none",
        "Open tasks: none",
        "New emails (last 24 h): 0",
        "News: none",
        "Interests: not set",
    ]


def test_unavailable_sources_keep_their_line():
    facts = build_facts(
        briefing(
            weather=WeatherSection.unavailable(),
            schedule=ScheduleSection.unavailable(),
            tasks=TaskSection.unavailable(),
            emails=EmailSection.unavailable(),
            news=NewsSection.unavailable(),
            plan=PlanSection.unavailable(),
        )
    )
    assert facts == [
        "Weather: unavailable",
        "Appointments: unavailable",
        "Open tasks: unavailable",
        "New emails (last 24 h): unavailable",
        "News: unavailable",
        "Interests: unavailable",
    ]


def test_a_full_email_card_is_a_lower_bound():
    five = EmailSection.from_items([EmailItem(sender="s", subject="x")] * 5)
    assert "New emails (last 24 h): 5 or more" in build_facts(briefing(emails=five))
    four = EmailSection.from_items([EmailItem(sender="s", subject="x")] * 4)
    assert "New emails (last 24 h): 4" in build_facts(briefing(emails=four))
