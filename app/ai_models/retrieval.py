"""Retrieval step for "question_about_day": before the answer call, look up a few
stored past plans that match the question and give them to the model as data.

No SQL here (the query is plans.find_past_plans) and no model call: the keywords come
from code. Only past plans are retrieved; open tasks and appointments already come from
build_facts() (rule 2). The blocks are capped at RETRIEVAL_MAX_CHARS in total; a plan
that does not fit is left out whole (never cut mid-plan), and so are the older ones.
Logging: number of keywords and rows only; never keywords, rows or plan text.
"""

import logging
import re
from dataclasses import dataclass
from datetime import date

from sqlalchemy.exc import SQLAlchemyError

from app.ai_models.answer import plan_lines
from app.config import Settings
from app.schemas.briefing import PlanSection
from app.services import plans
from app.services.tasks import TasksNotConfiguredError

logger = logging.getLogger(__name__)

KEYWORDS_MAX = 5
# One plan at DailyPlan's maximum lengths formats to 2418 characters (plan_block):
# header 19 + outfit 2+8+200 + bring 8 x (2+7+80) + notes 6 x (2+6+200) + mood 2+11+200,
# + 16 line breaks. News picks are ids only and add no lines. So one plan always fits.
RETRIEVAL_MAX_CHARS = 2500
_WORD = re.compile(r"[^\W\d_]{3,}")  # letters only, 3 or more

# Small English stop-word list, plus words that say nothing about a plan's content:
# the plan's own JSON keys (outfit, bring, notes, news_picks, mood_note), which every
# stored plan contains, and time words the query does not use.
STOP_WORDS = frozenset("""
about after again all also and any are because been before but can could day days did
does doing for from had has have how into its just last let like may more most much must
not now off once only other our out over own plan plans said same say says should since
some still such than that the their them then there these they this those through today
too under until very was way week weeks were what when where which while who why will
with would yesterday you your

bring mood news note notes outfit picks
""".split())


@dataclass(frozen=True)
class RetrievedPlan:
    plan_date: date
    text: str  # the block the model gets


def keywords(description: str) -> list[str]:
    """Lowercase words of 3+ letters, minus STOP_WORDS, without repeats, at most 5."""
    found: list[str] = []
    for word in _WORD.findall(description.lower()):
        if word not in STOP_WORDS and word not in found:
            found.append(word)
    return found[:KEYWORDS_MAX]


def plan_block(past: plans.PastPlan) -> str:
    lines = plan_lines(PlanSection(status="ok", **past.plan.model_dump()))
    return "\n".join([f"Plan of {past.plan_date.isoformat()}:", *(f"- {line}" for line in lines)])


def within_cap(past_plans: list[plans.PastPlan]) -> list[RetrievedPlan]:
    """Newest first; stops at the first plan that would pass RETRIEVAL_MAX_CHARS."""
    given: list[RetrievedPlan] = []
    used = 0
    for past in past_plans:
        text = plan_block(past)
        if used + len(text) > RETRIEVAL_MAX_CHARS:
            break
        given.append(RetrievedPlan(past.plan_date, text))
        used += len(text)
    return given


def retrieve(settings: Settings, description: str) -> list[RetrievedPlan]:
    """Blocking (database). Never raises: without a database it returns [] silently; on a
    database error it logs the exception type and returns []."""
    words = keywords(description)
    if not settings.database_url:
        return []
    try:
        found = plans.find_past_plans(settings, words)
    except (TasksNotConfiguredError, SQLAlchemyError) as exc:
        logger.warning("retrieval: skipped: %s", type(exc).__name__)
        return []
    given = within_cap(found)
    logger.info("retrieval: keywords=%d rows=%d given=%d", len(words), len(found), len(given))
    return given
