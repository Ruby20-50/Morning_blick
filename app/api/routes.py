"""HTTP routes for the app: the start page, the "Show" page for one email category, /health."""

import logging
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.ai_models.emails import CATEGORIES
from app.config import Settings, get_settings
from app.schemas.briefing import EmailItem
from app.services import nylas_service, plans
from app.services.briefing import build_briefing
from app.services.facts import build_facts
from app.services.http import is_http_url
from app.services.plans import DONE_MESSAGES as PLAN_DONE
from app.services.plans import ERROR_MESSAGES as PLAN_ERRORS
from app.services.tasks import ERROR_MESSAGES as TASK_ERRORS

logger = logging.getLogger(__name__)
router = APIRouter()
# ?plan_confirm=<value> shows a plain "are you sure" line on the plan card (no JavaScript).
PLAN_CONFIRM = {"delete", "delete_all"}
templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")
templates.env.tests["http_url"] = is_http_url


def optional_grant_id(request: Request, settings: Settings) -> str | None:
    """Same lookup as nylas_routes.get_grant_id, but optional: no grant just makes the
    schedule card and the emails "unavailable"."""
    session = getattr(request.state, "session", None) or {}
    return settings.nylas_grant_id or session.get("grant_id")


@router.get("/", response_class=HTMLResponse)
def index(request: Request, settings: Settings = Depends(get_settings)) -> HTMLResponse:
    briefing = build_briefing(settings, grant_id=optional_grant_id(request, settings))
    facts = build_facts(briefing)  # exactly the lines the plan model receives
    # Only known codes map to a fixed text; anything else in the URL is ignored.
    confirm = request.query_params.get("plan_confirm")
    context = {
        "briefing": briefing,
        "facts": facts,
        "task_error": TASK_ERRORS.get(request.query_params.get("task_error", "")),
        "plan_error": PLAN_ERRORS.get(request.query_params.get("plan_error", "")),
        "plan_done": PLAN_DONE.get(request.query_params.get("plan_done", "")),
        "plan_confirm": confirm if confirm in PLAN_CONFIRM else None,
    }
    return templates.TemplateResponse(request, "index.html", context)


UNKNOWN_CATEGORY = "Unknown email category."
NOT_SORTED = (
    "Your emails have not been sorted today in this app session. "
    "Click \"Make today's plan\" to sort them."
)
EMAILS_UNAVAILABLE = "Emails are currently unavailable."


@router.get("/emails", response_class=HTMLResponse)
def emails_in_category(request: Request, settings: Settings = Depends(get_settings)) -> HTMLResponse:
    """The "Show" link of one category: fetches today's unread emails from Nylas on
    request and lists those that today's sorting (in memory) put into the category.
    Sender, subject and received time only; never a body. Nothing is cached or stored.
    Logs counts and exception types only."""
    category = request.query_params.get("category", "")
    context: dict = {"category": None, "emails": [], "notice": None}
    status = 200
    grant_id = optional_grant_id(request, settings)
    sorting = plans.todays_sorting(settings, grant_id) if grant_id else None
    if category not in CATEGORIES:
        context["notice"], status = UNKNOWN_CATEGORY, 400
    elif sorting is None:
        context["category"], context["notice"] = category, NOT_SORTED
    else:
        context["category"] = category
        try:
            inbox = nylas_service.list_unread_today(grant_id, settings)
        except Exception as exc:  # noqa: BLE001 - a fixed notice, never a 500
            logger.warning("emails page: unavailable: %s", type(exc).__name__)
            context["notice"] = EMAILS_UNAVAILABLE
        else:
            zone = ZoneInfo(settings.timezone)
            context["emails"] = [
                EmailItem(sender=email.sender, subject=email.subject,
                          received=datetime.fromtimestamp(email.received, zone).strftime("%H:%M"))
                for email in inbox if sorting.get(email.id) == category
            ]
            logger.info("emails page: %d of %d shown", len(context["emails"]), len(inbox))
    return templates.TemplateResponse(request, "emails.html", context, status_code=status)


@router.get("/health")
def health(settings: Settings = Depends(get_settings)) -> dict[str, str]:
    return {"status": "ok", "app": settings.app_name}

