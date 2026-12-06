"""HTTP routes for the app."""

from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.api.forms import form_fields
from app.config import Settings, get_settings
from app.services.briefing import build_briefing
from app.services.facts import build_facts
from app.services.http import is_http_url
from app.services.tasks import ERROR_MESSAGES as TASK_ERRORS

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")
templates.env.tests["http_url"] = is_http_url


@router.get("/", response_class=HTMLResponse)
def index(request: Request, settings: Settings = Depends(get_settings)) -> HTMLResponse:
    # Same grant lookup as nylas_routes.get_grant_id, but optional: no grant just
    # makes the schedule card "unavailable".
    session = getattr(request.state, "session", None) or {}
    grant_id = settings.nylas_grant_id or session.get("grant_id")
    briefing = build_briefing(settings, grant_id=grant_id)
    facts = build_facts(briefing.weather, briefing.schedule, briefing.emails)
    # Only known codes map to a fixed text; anything else in the URL is ignored.
    task_error = TASK_ERRORS.get(request.query_params.get("task_error", ""))
    return templates.TemplateResponse(request, "index.html", {"briefing": briefing, "facts": facts, "task_error": task_error})


@router.post("/ask")
async def ask(request: Request) -> dict[str, str]:
    question = (await form_fields(request)).get("question", "")
    return {"question": question, "answer": f"You asked: {question}"}


@router.get("/health")
def health(settings: Settings = Depends(get_settings)) -> dict[str, str]:
    return {"status": "ok", "app": settings.app_name}

