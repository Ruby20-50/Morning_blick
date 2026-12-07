"""The prompt chain behind "Make today's plan": three small model steps, one after
another (Ollama on a CPU answers one call at a time, so nothing runs in parallel):

  1. sort emails (emails.py)  ->  2. pick news (news.py)  ->  3. daily plan (plan.py)

After each step the step's own code checks the result (the gate). A failed gate or a
model error raises ModelError and stops the chain at that step; the caller then saves
nothing. Step 3 gets step 1's counts through build_facts() (rule 2: the same lines the
Facts card shows). No inbox (Nylas unavailable) skips step 1 and marks the email line
"unavailable"; no news items makes step 2 return no picks without a model call.
Logging: step names, counts and elapsed seconds only.
"""

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date

from app.ai_models.client import ModelError
from app.ai_models.emails import count_categories, sort_emails
from app.ai_models.news import pick_news
from app.ai_models.plan import DailyPlan, make_plan
from app.schemas.briefing import Briefing, EmailCountSection, NewsItem, NewsPick
from app.services.facts import build_facts
from app.services.nylas_service import InboxEmail

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChainResult:
    plan: DailyPlan
    email_counts: dict[str, int] | None  # None: Nylas was unavailable
    sorting: dict[str, str] | None  # email id -> category; memory only, never stored
    reading: list[NewsPick]


@contextmanager
def _step(name: str, started: float) -> Iterator[None]:
    """Log which step stopped the chain (code only), then let the ModelError propagate."""
    try:
        yield
    except ModelError as error:
        logger.warning("chain: stopped at step=%s code=%s elapsed=%.1fs", name, error.code, time.monotonic() - started)
        raise


def run_chain(
    inbox: list[InboxEmail] | None, news_items: list[NewsItem], briefing: Briefing, today: date
) -> ChainResult:
    """Blocking (three model calls, minutes on a CPU). Raises ModelError at the first
    failed step; returns the results only when all three steps passed."""
    started = time.monotonic()
    sorting = None
    with _step("emails", started):
        if inbox is not None:
            sorting = sort_emails(inbox)
    counts = count_categories(sorting) if sorting is not None else None
    with _step("news", started):
        reading = pick_news(news_items, briefing.plan.interests)
    emails = EmailCountSection(status="ok", counts=counts) if counts is not None else EmailCountSection(
        status="unavailable"
    )
    with _step("plan", started):
        plan = make_plan(build_facts(briefing.model_copy(update={"emails": emails})), today)
    logger.info(
        "chain: done emails=%s picks=%d elapsed=%.1fs",
        "unavailable" if counts is None else sum(counts.values()), len(reading), time.monotonic() - started,
    )
    return ChainResult(plan=plan, email_counts=counts, sorting=sorting, reading=reading)
