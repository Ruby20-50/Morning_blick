"""Builds the Briefing shown on the index page.

Each provider runs in its own worker thread with its own deadline and error
handling, so total latency is roughly the slowest provider and one failure
only turns its own card "unavailable".
"""

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx2
from nylas.models.errors import NylasApiError

from app.config import Settings
from app.schemas.briefing import (
    Briefing,
    DateSection,
    EmailSection,
    NewsSection,
    PlanSection,
    ScheduleSection,
    TaskSection,
    WeatherSection,
)
from app.services import hackernews, http, nylas_service, plans, tasks, weather

logger = logging.getLogger(__name__)

DATE_FORMAT = "%A, %d %B %Y"


def today_label(settings: Settings) -> str:
    return datetime.now(ZoneInfo(settings.timezone)).strftime(DATE_FORMAT)


# name -> (zero-argument callable returning a section, section class for the fallback)
Providers = dict[str, tuple[Callable[[], object], type]]


def status_code_of(exc: BaseException) -> int | None:
    """HTTP status from known exception types only; never parsed from the message."""
    if isinstance(exc, httpx2.HTTPStatusError):
        status = exc.response.status_code
    elif isinstance(exc, NylasApiError):
        status = exc.status_code
    else:
        return None
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _timed(fn: Callable[[], object], timing: dict[str, float]) -> Callable[[], object]:
    """Wrap a provider so it records when it started and, if it raised, when it failed."""

    def run() -> object:
        timing["start"] = time.monotonic()
        try:
            return fn()
        except BaseException:
            timing["end"] = time.monotonic()
            raise

    return run


def run_providers(providers: Providers, timeout: float) -> dict[str, object]:
    """Run all providers concurrently; any error or overrun becomes `unavailable()`."""
    results: dict[str, object] = {}
    timings: dict[str, dict[str, float]] = {name: {} for name in providers}
    executor = ThreadPoolExecutor(max_workers=max(len(providers), 1), thread_name_prefix="briefing")
    try:
        submitted = time.monotonic()
        futures: dict[str, Future] = {
            name: executor.submit(_timed(fn, timings[name])) for name, (fn, _) in providers.items()
        }
        deadline = submitted + timeout
        for name, future in futures.items():
            fallback = providers[name][1]
            try:
                results[name] = future.result(timeout=max(0.0, deadline - time.monotonic()))
            except Exception as exc:  # noqa: BLE001 - one provider must never break the page
                # Exception type, status code and duration only: str(exc) can contain URLs,
                # ids or payload snippets. An overrun has no "end" yet, so it counts until now.
                timing = timings[name]
                elapsed = timing.get("end", time.monotonic()) - timing.get("start", submitted)
                status = status_code_of(exc)
                logger.warning(
                    "briefing provider failed: provider=%s error=%s status=%s elapsed=%.1fs",
                    name,
                    type(exc).__name__,
                    "-" if status is None else status,
                    elapsed,
                )
                results[name] = fallback.unavailable()
    finally:
        # Do not wait for a provider that overran its deadline.
        executor.shutdown(wait=False, cancel_futures=True)
    return results


def build_briefing(
    settings: Settings, *, client: httpx2.Client | None = None, grant_id: str | None = None
) -> Briefing:
    """All providers concurrently; the Nylas SDK is blocking and runs in the same pool."""
    own_client = client is None
    if own_client:
        client = http.make_http_client(settings)
    try:
        providers: Providers = {
            "weather": (lambda: weather.get_weather_section(client, settings), WeatherSection),
            "news": (lambda: hackernews.get_news_section(client, settings), NewsSection),
            "schedule": (lambda: nylas_service.get_schedule_section(grant_id, settings), ScheduleSection),
            "emails": (lambda: nylas_service.get_email_section(grant_id, settings), EmailSection),
            "tasks": (lambda: tasks.get_task_section(settings), TaskSection),
            "plan": (lambda: plans.get_plan_section(settings), PlanSection),
        }
        results = run_providers(providers, settings.provider_timeout)
    finally:
        if own_client:
            client.close()

    plan = results["plan"]
    plan.news = plans.picked_news(plan.news_picks, results["news"])
    return Briefing(
        date=DateSection(label=today_label(settings)),
        weather=results["weather"],
        news=results["news"],
        schedule=results["schedule"],
        emails=results["emails"],
        tasks=results["tasks"],
        plan=plan,
    )
