"""Plan routes: plain HTML forms that redirect back to the "Today's plan" card.

POST /plan collects the facts (build_facts, the same list the Facts card shows), makes
ONE structured model call and stores the validated plan. It runs in the thread pool;
the browser waits (minutes on a CPU-only model). Errors are fixed codes, never model
text. POST /plan/delete deletes today's plan, POST /plan/delete-all every stored plan
(the page asks first with a plain confirmation line). All routes are covered by the
CSRF middleware.
"""

import logging
from collections.abc import Callable
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import SQLAlchemyError

from app.ai_models.client import ModelError
from app.ai_models.plan import make_plan
from app.api.forms import back_to, form_fields
from app.api.routes import optional_grant_id
from app.config import Settings, get_settings
from app.services import plans
from app.services.briefing import build_briefing
from app.services.facts import build_facts
from app.services.nylas_service import today
from app.services.tasks import TasksNotConfiguredError

logger = logging.getLogger(__name__)
router = APIRouter()


def back(error: str | None = None) -> RedirectResponse:
    return back_to("plan", "plan_error", error)


def run_delete(settings: Settings, delete_plans: Callable[[Settings], int], done_code: str) -> RedirectResponse:
    """Run a delete; the card confirms it (plan_done) only if a plan was deleted."""
    try:
        count = delete_plans(settings)
    except (TasksNotConfiguredError, SQLAlchemyError) as exc:
        logger.warning("plans: database unavailable: %s", type(exc).__name__)
        return back("no_database")
    return back_to("plan", "plan_done", done_code) if count else back()


def make_todays_plan(settings: Settings, grant_id: str | None) -> RedirectResponse:
    briefing = build_briefing(settings, grant_id=grant_id)
    if briefing.plan.status == "unavailable":
        return back("no_database")  # checked before the (slow) model call
    facts = build_facts(briefing)
    try:
        # The prompt gets the calendar date; the plan is stored under the plan day (4 am to 4 am).
        plan = make_plan(facts, [item.id for item in briefing.news.items], today(ZoneInfo(settings.timezone)))
        plans.save_plan(settings, plan, plans.plan_date(settings))
    except ModelError as error:
        return back(error.code)  # already logged by the client or make_plan
    except (TasksNotConfiguredError, SQLAlchemyError) as exc:
        logger.warning("plans: database unavailable: %s", type(exc).__name__)
        return back("no_database")
    return back()


@router.post("/plan")
async def create_plan(request: Request, settings: Settings = Depends(get_settings)) -> RedirectResponse:
    return await run_in_threadpool(make_todays_plan, settings, optional_grant_id(request, settings))


def save_interests(settings: Settings, text: str) -> RedirectResponse:
    try:
        plans.save_interests(settings, text)
    except plans.PlanError as error:
        return back(error.code)
    except (TasksNotConfiguredError, SQLAlchemyError) as exc:
        logger.warning("plans: database unavailable: %s", type(exc).__name__)
        return back("no_database")
    return back()


@router.post("/plan/interests")
async def update_interests(request: Request, settings: Settings = Depends(get_settings)) -> RedirectResponse:
    text = (await form_fields(request)).get("interests", "")
    return await run_in_threadpool(save_interests, settings, text)


@router.post("/plan/delete")
async def delete_todays_plan(settings: Settings = Depends(get_settings)) -> RedirectResponse:
    return await run_in_threadpool(run_delete, settings, plans.delete_todays_plan, "deleted")


@router.post("/plan/delete-all")
async def delete_all_plans(settings: Settings = Depends(get_settings)) -> RedirectResponse:
    return await run_in_threadpool(run_delete, settings, plans.delete_all_plans, "deleted_all")
