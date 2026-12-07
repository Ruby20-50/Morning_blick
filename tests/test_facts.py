"""build_facts: the one list the Facts card shows and the plan model receives. Pure."""

from datetime import date

from app.schemas.briefing import (
    Briefing,
    DateSection,
    EmailCountSection,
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
        emails=EmailCountSection(status="ok", counts={"advertising": 3, "school": 2, "work": 1, "events": 1, "other": 0}),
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
        "Emails: advertising 3, school 2, work 1, events 1, other 0",
        "Interests: Python, cycling",
    ]


def test_open_tasks_are_included_done_tasks_are_not():
    text = "\n".join(build_facts(briefing()))
    assert "Buy milk" in text and "Read chapter 3" in text
    assert "DONE-TASK" not in text


def test_emails_are_counts_per_category_in_fixed_order_missing_ones_are_0():
    facts = build_facts(briefing(emails=EmailCountSection(status="ok", counts={"work": 2, "advertising": 1})))
    assert "Emails: advertising 1, school 0, work 2, events 0, other 0" in facts


def test_emails_not_sorted_yet():
    assert "Emails: not sorted yet" in build_facts(briefing(emails=EmailCountSection(status="empty")))


def test_no_news_lines():
    assert not any(line.startswith("News") for line in build_facts(briefing()))


def test_no_date_line():
    assert not any("December" in line or line.startswith(("Today", "Date")) for line in build_facts(briefing()))


def test_empty_sources():
    facts = build_facts(
        briefing(
            weather=WeatherSection.from_items([]),
            schedule=ScheduleSection.from_items([]),
            tasks=TaskSection.from_items([TaskItem(id=3, title="x", done=True)]),
            emails=EmailCountSection(status="empty"),
            plan=PlanSection(status="empty"),
        )
    )
    assert facts == [
        "Weather: no data",
        "Appointments today: none",
        "Open tasks: none",
        "Emails: not sorted yet",
        "Interests: not set",
    ]


def test_unavailable_sources_keep_their_line():
    facts = build_facts(
        briefing(
            weather=WeatherSection.unavailable(),
            schedule=ScheduleSection.unavailable(),
            tasks=TaskSection.unavailable(),
            emails=EmailCountSection.unavailable(),
            plan=PlanSection.unavailable(),
        )
    )
    assert facts == [
        "Weather: unavailable",
        "Appointments: unavailable",
        "Open tasks: unavailable",
        "Emails: unavailable",
        "Interests: unavailable",
    ]
