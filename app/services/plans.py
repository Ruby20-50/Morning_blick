"""Daily plans and the interests text: storage and the "Today's plan" card. No AI here.

Stored: the validated plan (JSON), the model name and the time it was made; the
interests text in app_meta under "interests". Never the facts or the prompt.
Logging: counts and exception types only; never plan text or interests.
"""

import logging
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.ai_models.client import ERROR_MESSAGES as MODEL_ERRORS
from app.ai_models.plan import DailyPlan
from app.config import Settings
from app.database.models import AppMeta, DailyPlanRecord, utc_now
from app.schemas.briefing import NewsItem, NewsSection, PlanSection
from app.services.hackernews import ITEM_PAGE_URL
from app.services.nylas_service import today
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


class PlanError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def plan_date(settings: Settings) -> date:
    """Today, from the clock, in the app's time zone."""
    return today(ZoneInfo(settings.timezone))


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


def save_plan(settings: Settings, plan: DailyPlan, day: date) -> None:
    """Store the validated plan for `day`, replacing an earlier one for the same day."""
    with session_for(settings) as db:
        row = db.scalar(select(DailyPlanRecord).where(DailyPlanRecord.plan_date == day))
        if row is None:
            row = DailyPlanRecord(plan_date=day)
            db.add(row)
        row.created_at = utc_now()
        row.model_name = (settings.model_name or "")[:100]
        row.plan_json = plan.model_dump_json()
        db.commit()
    logger.info(
        "plans: saved (%d bring, %d notes, %d news picks)", len(plan.bring), len(plan.notes), len(plan.news_picks)
    )


def _local_time(moment: datetime, settings: Settings) -> str:
    if moment.tzinfo is None:  # SQLite returns naive values; they are stored as UTC
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(settings.timezone)).strftime("%H:%M")


def get_plan_section(settings: Settings) -> PlanSection:
    """Blocking (database); the briefing runs it in its thread pool. Today's plan and the
    interests. Raises without a database, so the card shows "Plans need the database"."""
    with session_for(settings) as db:
        interests = db.get(AppMeta, INTERESTS_KEY)
        row = db.scalar(select(DailyPlanRecord).where(DailyPlanRecord.plan_date == plan_date(settings)))
        interests_text = interests.value if interests else None
        if row is None:
            return PlanSection(status="empty", interests=interests_text)
        plan = DailyPlan.model_validate_json(row.plan_json)
        return PlanSection(
            status="ok",
            interests=interests_text,
            made_at=_local_time(row.created_at, settings),
            model_name=row.model_name,
            **plan.model_dump(),
        )


def picked_news(picks: list[int], news: NewsSection) -> list[NewsItem]:
    """The picked stories from the current news list; a story that left the list since
    the plan was made links to its Hacker News page."""
    by_id = {item.id: item for item in news.items}
    return [
        by_id.get(pick) or NewsItem(id=pick, title=f"Hacker News story {pick}", url=ITEM_PAGE_URL.format(id=pick))
        for pick in picks
    ]
