"""View model for the index page: one typed section per card.

Every section carries a status:
- "ok": the provider answered and there is something to show
- "empty": the provider answered but there is nothing to show
- "unavailable": the provider failed (timeout, HTTP error, bad data, not configured)
"""

from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, Field

Status = Literal["ok", "empty", "unavailable"]


class _Section(BaseModel):
    status: Status = "empty"

    @classmethod
    def from_items(cls, items: list) -> Self:
        return cls(status="ok" if items else "empty", items=items)

    @classmethod
    def unavailable(cls) -> Self:
        return cls(status="unavailable")


class DateSection(BaseModel):
    label: str


class WeatherSection(_Section):
    items: list[str] = Field(default_factory=list)


class NewsItem(BaseModel):
    id: int  # Hacker News item id; offered to the news step (app/ai_models/news.py)
    title: str
    url: str | None = None


class NewsPick(BaseModel):
    """One "Worth reading today" pick. id, title and url are copied by the code from the
    offered item, never taken from the model; only `why` is model text."""

    id: int
    title: str
    url: str | None = None
    why: str


class NewsSection(_Section):
    items: list[NewsItem] = Field(default_factory=list)


class ScheduleItem(BaseModel):
    title: str
    time: str | None = None  # "09:00"; None when there is no clock time
    all_day: bool = False


class ScheduleSection(_Section):
    items: list[ScheduleItem] = Field(default_factory=list)


class EmailItem(BaseModel):
    """One row of the "Show" page (GET /emails): never a body or a snippet."""

    sender: str  # display name, else address (already truncated)
    subject: str
    received: str  # "08:12", local time


class EmailCountSection(BaseModel):
    """Today's email counts per category, from today's stored plan (the chain's step 1).
    "ok": sorted; "empty": not sorted yet today; "unavailable": no database, or Nylas
    failed when the plan was made."""

    status: Status = "empty"
    counts: dict[str, int] = Field(default_factory=dict)  # in category order

    @classmethod
    def unavailable(cls) -> Self:
        return cls(status="unavailable")


class TaskItem(BaseModel):
    id: int
    title: str
    done: bool = False
    due_date: date | None = None


class TaskSection(_Section):
    # "unavailable" here means: no database (missing, unreachable or no table).
    items: list[TaskItem] = Field(default_factory=list)


class PlanSection(BaseModel):
    """Today's plan card. "unavailable": no database; "empty": no plan for today yet."""

    status: Status = "empty"
    interests: str | None = None
    outfit: str = ""
    bring: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    mood_note: str = ""
    reading: list[NewsPick] = Field(default_factory=list)  # "Worth reading today"
    email_counts: dict[str, int] | None = None  # None: not sorted (Nylas failed or no plan)
    made_at: str = ""  # "08:12", local time
    model_name: str = ""

    @classmethod
    def unavailable(cls) -> Self:
        return cls(status="unavailable")


class Briefing(BaseModel):
    date: DateSection
    weather: WeatherSection
    schedule: ScheduleSection
    emails: EmailCountSection
    tasks: TaskSection
    plan: PlanSection
