"""Facts for today's plan: the one list of lines the model receives.

The Facts card shows exactly these lines, and make_plan() sends exactly these lines,
so what you see is what the model gets. Pure and offline: no I/O, no logging.
Emails: the counts per category from today's sorting (the chain's step 1), never
senders, subjects or ids. News is not a fact: the news step picks it on its own.
The date is not a fact line:
the plan step takes it from the clock. An unavailable source keeps a line that says
"unavailable".
"""

from app.ai_models.emails import CATEGORIES
from app.schemas.briefing import Briefing

UNAVAILABLE = "unavailable"


def build_facts(briefing: Briefing) -> list[str]:
    lines: list[str] = []

    weather = briefing.weather
    if weather.status == "unavailable":
        lines.append(f"Weather: {UNAVAILABLE}")
    elif weather.items:
        lines += [f"Weather: {item}" for item in weather.items]
    else:
        lines.append("Weather: no data")

    schedule = briefing.schedule
    if schedule.status == "unavailable":
        lines.append(f"Appointments: {UNAVAILABLE}")
    elif schedule.items:
        lines += [f"Appointment: {event.time or 'all day'} {event.title}" for event in schedule.items]
    else:
        lines.append("Appointments today: none")

    tasks = briefing.tasks
    open_tasks = [task for task in tasks.items if not task.done]
    if tasks.status == "unavailable":
        lines.append(f"Open tasks: {UNAVAILABLE}")
    elif open_tasks:
        for task in open_tasks:
            due = f" (due {task.due_date.isoformat()})" if task.due_date else ""
            lines.append(f"Open task: {task.title}{due}")
    else:
        lines.append("Open tasks: none")

    emails = briefing.emails
    if emails.status == "unavailable":
        lines.append(f"Emails: {UNAVAILABLE}")
    elif emails.status == "empty":
        lines.append("Emails: not sorted yet")
    else:
        lines.append("Emails: " + ", ".join(f"{c} {emails.counts.get(c, 0)}" for c in CATEGORIES))

    plan = briefing.plan  # the interests live in the same database as the plans
    if plan.status == "unavailable":
        lines.append(f"Interests: {UNAVAILABLE}")
    else:
        lines.append(f"Interests: {plan.interests or 'not set'}")

    return lines
