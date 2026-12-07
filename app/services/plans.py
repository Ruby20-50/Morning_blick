"""Daily plans and the interests text: storage and the "Today's plan" card. No AI here.

Stored: the validated plan plus the chain's results, the email counts per category and
the news picks (one JSON in the same daily_plans row, same retention), the model name
and the time it was made; the interests text in app_meta under "interests". Never the
facts, the prompt, email ids, senders or subjects. Rows stored before the chain carry
an old "news_picks" list of ids: loading ignores fields that are no longer used.
Today's email sorting (email id -> category) is kept in process memory only, for the
"Show" links: never stored, never logged, gone after a restart.
Plan day: from 04:00 to 04:00 local time (plan_date). The card shows the plan of the
current plan day, so a plan stays visible until 4 am the next morning and is then hidden
(not deleted).
Retention: plans created more than RETENTION_DAYS days ago are deleted at startup and,
throttled, on page loads. Tasks and the interests are never touched.
Retrieval: find_past_plans() returns a few stored plans before today that contain a
keyword (plain SQL LIKE, parameterised; never a whole table).
Logging: counts and exception types only; never plan text or interests.
"""

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Annotated
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_, select
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from app.ai_models.client import ERROR_MESSAGES as MODEL_ERRORS
from app.ai_models.emails import EmailCategory
from app.ai_models.news import PICKS_MAX
from app.ai_models.plan import DailyPlan
from app.config import Settings
from app.database.models import AppMeta, DailyPlanRecord, utc_now
from app.schemas.briefing import EmailCountSection, NewsPick, PlanSection
from app.services.cache import TTLCache
from app.services.cleanup import run_throttled
from app.services.nylas_service import now_in
from app.services.tasks import session_for

logger = logging.getLogger(__name__)

INTERESTS_KEY = "interests"
INTERESTS_MAX = 300

# Fixed texts for the plan_error code in the redirect URL; never model output.
ERROR_MESSAGES = {
    **MODEL_ERRORS,
    "no_database": "Plans need the database.",
    "interests_too_long": f"Interests can have at most {INTERESTS_MAX} characters.",
}

# Fixed confirmation texts for the plan_done code after a deletion.
DONE_MESSAGES = {
    "deleted": "Today's plan was deleted.",
    "deleted_all": "All stored plans were deleted.",
}


class PlanError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


DAY_STARTS_AT_HOUR = 4  # local time; before 4 am it is still the previous plan day


def plan_date(settings: Settings, now: datetime | None = None) -> date:
    """The current plan day in the app's time zone. It starts at 04:00, not at midnight:
    at 01:30 on 8 December the plan day is still 7 December."""
    zone = ZoneInfo(settings.timezone)
    local = now.astimezone(zone) if now else now_in(zone)
    return (local - timedelta(hours=DAY_STARTS_AT_HOUR)).date()


def save_interests(settings: Settings, raw: str) -> None:
    """Empty text clears the interests. Raises PlanError, or a database error."""
    text = " ".join(raw.split())
    if len(text) > INTERESTS_MAX:
        raise PlanError("interests_too_long")
    with session_for(settings) as db:
        row = db.get(AppMeta, INTERESTS_KEY)
        if not text:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(AppMeta(key=INTERESTS_KEY, value=text))
        else:
            row.value = text
        db.commit()
    logger.info("plans: interests %s", "saved" if text else "cleared")


class ChainResults(BaseModel):
    """What the chain adds to the stored plan JSON. email_counts None: Nylas was
    unavailable when the plan was made. Other keys (the plan's own fields, an old
    news_picks list) are ignored here."""

    model_config = ConfigDict(extra="ignore")

    email_counts: dict[EmailCategory, Annotated[int, Field(ge=0)]] | None = None
    reading: list[NewsPick] = Field(default_factory=list, max_length=PICKS_MAX)


def load_plan(plan_json: str) -> tuple[DailyPlan, ChainResults]:
    """A stored row's JSON: the plan (only DailyPlan's own fields, so fields that are no
    longer used are ignored) and the chain's results."""
    data = json.loads(plan_json)
    plan = DailyPlan.model_validate({key: data[key] for key in DailyPlan.model_fields if key in data})
    return plan, ChainResults.model_validate(data)


def save_plan(
    settings: Settings, plan: DailyPlan, day: date, email_counts: dict[str, int] | None, reading: list[NewsPick]
) -> None:
    """Store the validated plan and the chain's results for `day`, replacing an earlier
    one for the same day."""
    results = ChainResults(email_counts=email_counts, reading=reading)
    with session_for(settings) as db:
        row = db.scalar(select(DailyPlanRecord).where(DailyPlanRecord.plan_date == day))
        if row is None:
            row = DailyPlanRecord(plan_date=day)
            db.add(row)
        row.created_at = utc_now()
        row.model_name = (settings.model_name or "")[:100]
        row.plan_json = json.dumps({**plan.model_dump(), **results.model_dump(mode="json")}, ensure_ascii=False)
        db.commit()
    logger.info(
        "plans: saved (%d bring, %d notes, %d news picks, emails %s)",
        len(plan.bring), len(plan.notes), len(reading), "sorted" if email_counts is not None else "unavailable",
    )


def delete_todays_plan(settings: Settings) -> int:
    """Deletes today's plan; returns 1, or 0 if there was none. Raises without a database."""
    with session_for(settings) as db:
        result = db.execute(delete(DailyPlanRecord).where(DailyPlanRecord.plan_date == plan_date(settings)))
        db.commit()
    deleted = result.rowcount or 0
    logger.info("plans: deleted today's plan (%d)", deleted)
    return deleted


def delete_all_plans(settings: Settings) -> int:
    """Deletes every stored plan (not the interests); returns the count. Raises without a database."""
    with session_for(settings) as db:
        result = db.execute(delete(DailyPlanRecord))
        db.commit()
    deleted = result.rowcount or 0
    logger.info("plans: deleted all stored plans (%d)", deleted)
    return deleted


def cleanup_old_plans(settings: Settings, now: datetime | None = None) -> int | None:
    """Never raises. Deletes plans whose created_at is more than RETENTION_DAYS days ago
    (a plan exactly RETENTION_DAYS old is kept). Returns the count, or None if skipped
    (no DATABASE_URL: silent; database error: one line with the exception type)."""
    if not settings.database_url:
        return None
    cutoff = (now or utc_now()) - timedelta(days=settings.retention_days)
    try:
        with session_for(settings) as db:
            result = db.execute(delete(DailyPlanRecord).where(DailyPlanRecord.created_at < cutoff))
            db.commit()
    except SQLAlchemyError as exc:
        logger.warning("plans: cleanup skipped: %s", type(exc).__name__)
        return None
    deleted = result.rowcount or 0
    logger.info("plans: cleanup deleted %d old plans", deleted)
    return deleted


def maybe_cleanup_old_plans(settings: Settings) -> int | None:
    """cleanup_old_plans, at most once per cleanup.CLEANUP_INTERVAL_SECONDS (page loads)."""
    return run_throttled("plans", settings, lambda s: cleanup_old_plans(s))  # looked up at call time


def _local_time(moment: datetime, settings: Settings) -> str:
    if moment.tzinfo is None:  # SQLite returns naive values; they are stored as UTC
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(settings.timezone)).strftime("%H:%M")


def get_plan_section(settings: Settings) -> PlanSection:
    """Blocking (database); the briefing runs it in its thread pool. Today's plan and the
    interests. Raises without a database, so the card shows "Plans need the database".
    The throttled retention cleanup runs first."""
    maybe_cleanup_old_plans(settings)
    with session_for(settings) as db:
        interests = db.get(AppMeta, INTERESTS_KEY)
        row = db.scalar(select(DailyPlanRecord).where(DailyPlanRecord.plan_date == plan_date(settings)))
        interests_text = interests.value if interests else None
        if row is None:
            return PlanSection(status="empty", interests=interests_text)
        plan, results = load_plan(row.plan_json)
        return PlanSection(
            status="ok",
            interests=interests_text,
            made_at=_local_time(row.created_at, settings),
            model_name=row.model_name,
            reading=results.reading,
            email_counts=results.email_counts,
            **plan.model_dump(),
        )


def email_count_section(plan: PlanSection) -> EmailCountSection:
    """The Facts card's email line comes from today's stored plan: no plan today means
    "not sorted yet"; no database, or Nylas failed when the plan was made, "unavailable"."""
    if plan.status == "empty":
        return EmailCountSection(status="empty")
    if plan.status == "unavailable" or plan.email_counts is None:
        return EmailCountSection(status="unavailable")
    return EmailCountSection(status="ok", counts=plan.email_counts)


SORTING_TTL_SECONDS = 26 * 60 * 60  # longer than a plan day; the key holds the plan day anyway
_sorting = TTLCache()


def remember_sorting(settings: Settings, grant_id: str, sorting: dict[str, str]) -> None:
    """Today's email id -> category map, in process memory only (never stored or logged)."""
    _sorting.set((grant_id, plan_date(settings)), dict(sorting), SORTING_TTL_SECONDS)


def todays_sorting(settings: Settings, grant_id: str) -> dict[str, str] | None:
    """Today's map for this grant, or None (not sorted today in this app process)."""
    return _sorting.get((grant_id, plan_date(settings)))


PAST_PLANS_MAX = 3
LIKE_ESCAPE = "\\"


@dataclass(frozen=True)
class PastPlan:
    plan_date: date
    plan: DailyPlan


def like_pattern(keyword: str) -> str:
    """'%keyword%' with LIKE's own wildcards (% and _) and the escape character made literal."""
    literal = keyword.lower().replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
    literal = literal.replace("%", LIKE_ESCAPE + "%").replace("_", LIKE_ESCAPE + "_")
    return f"%{literal}%"


def find_past_plans(settings: Settings, keywords: list[str], limit: int = PAST_PLANS_MAX) -> list[PastPlan]:
    """Stored plans of plan days before today, newest first, at most min(limit, 3).
    With keywords: only plans whose stored JSON contains at least one of them (case is
    ignored); without: the newest ones. Bound parameters only, LIKE with an ESCAPE
    clause. Raises without a database (TasksNotConfiguredError) or on a database error."""
    query = select(DailyPlanRecord).where(DailyPlanRecord.plan_date < plan_date(settings))
    if keywords:
        text = func.lower(DailyPlanRecord.plan_json)
        query = query.where(or_(*(text.like(like_pattern(k), escape=LIKE_ESCAPE) for k in keywords)))
    query = query.order_by(DailyPlanRecord.plan_date.desc()).limit(max(0, min(limit, PAST_PLANS_MAX)))
    with session_for(settings) as db:
        rows = db.scalars(query).all()
        return [PastPlan(row.plan_date, load_plan(row.plan_json)[0]) for row in rows]
