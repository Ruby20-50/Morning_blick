"""HTTP routes for the app."""

from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.config import Settings, get_settings
from app.services.briefing import build_briefing
from app.services.facts import build_facts
from app.services.http import is_http_url
from app.services.plans import DONE_MESSAGES as PLAN_DONE
from app.services.plans import ERROR_MESSAGES as PLAN_ERRORS
from app.services.tasks import ERROR_MESSAGES as TASK_ERRORS

router = APIRouter()
# ?plan_confirm=<value> shows a plain "are you sure" line on the plan card (no JavaScript).
PLAN_CONFIRM = {"delete", "delete_all"}
templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")
templates.env.tests["http_url"] = is_http_url


def optional_grant_id(request: Request, settings: Settings) -> str | None:
    """Same lookup as nylas_routes.get_grant_id, but optional: no grant just makes the
    schedule and Emails cards "unavailable"."""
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


@router.get("/health")
def health(settings: Settings = Depends(get_settings)) -> dict[str, str]:
    return {"status": "ok", "app": settings.app_name}

