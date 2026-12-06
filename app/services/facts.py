"""Facts for today's plan: a few short lines built from sections the page already has.

Pure and offline: no I/O, no logging. The same lines will later be given to the model,
so they hold values and counts only, never event titles or email content. The date is
not a fact here: the page header shows it, and the plan will take it from the clock.
"""

from app.schemas.briefing import EmailSection, ScheduleSection, WeatherSection
from app.services.nylas_service import EMAIL_COUNT

UNAVAILABLE = "unavailable"


def build_facts(weather: WeatherSection, schedule: ScheduleSection, emails: EmailSection) -> list[str]:
    """One line per source. An unavailable source keeps its line and says "unavailable"."""
    if weather.status == "unavailable":
        weather_text = UNAVAILABLE
    else:
        weather_text = "; ".join(weather.items) or "no data"

    if schedule.status == "unavailable":
        appointments_text = UNAVAILABLE
    else:
        appointments_text = str(len(schedule.items))

    if emails.status == "unavailable":
        emails_text = UNAVAILABLE
    elif len(emails.items) >= EMAIL_COUNT:
        # The Emails card fetches at most EMAIL_COUNT messages, so a full card is a lower bound.
        emails_text = f"{EMAIL_COUNT} or more"
    else:
        emails_text = str(len(emails.items))

    return [
        f"Weather: {weather_text}",
        f"Appointments today: {appointments_text}",
        f"New emails (last 24 h): {emails_text}",
    ]
