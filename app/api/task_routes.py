"""Manual task routes: plain HTML forms that redirect back to the start page.

Forms are parsed by app/api/forms.py, like /ask (no python-multipart). A database problem never
becomes a 500: the user is sent back with the "no_database" message.
"""

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.forms import form_fields
from app.config import Settings, get_settings
from app.services import tasks

logger = logging.getLogger(__name__)
router = APIRouter()

ANCHOR = "#my-tasks"


def back(error: str | None = None) -> RedirectResponse:
    # 303: the browser follows with GET, so a reload does not resend the form.
    url = f"/?task_error={error}{ANCHOR}" if error else f"/{ANCHOR}"
    return RedirectResponse(url, status_code=303)


def run_db(settings: Settings, action) -> RedirectResponse:
    """Run `action(db)` in its own session; map every failure to a redirect."""
    try:
        with tasks.session_for(settings) as db:
            action(db)
    except tasks.TaskError as exc:
        return back(exc.code)
    except (tasks.TasksNotConfiguredError, SQLAlchemyError) as exc:
        logger.warning("tasks: database unavailable: %s", type(exc).__name__)
        return back("no_database")
    return back()


@router.post("/tasks")
async def create_task(request: Request, settings: Settings = Depends(get_settings)) -> RedirectResponse:
    fields = await form_fields(request)
    try:
        title = tasks.clean_title(fields.get("title", ""))
        due_date = tasks.parse_due_date(fields.get("due_date", ""))
    except tasks.TaskError as exc:
        return back(exc.code)
    return await run_in_threadpool(run_db, settings, lambda db: tasks.create_task(db, title, due_date))


@router.post("/tasks/{task_id}/done")
async def toggle_task(task_id: int, settings: Settings = Depends(get_settings)) -> RedirectResponse:
    return await run_in_threadpool(run_db, settings, lambda db: tasks.toggle_task(db, task_id))


@router.post("/tasks/{task_id}/delete")
async def delete_task(task_id: int, settings: Settings = Depends(get_settings)) -> RedirectResponse:
    return await run_in_threadpool(run_db, settings, lambda db: tasks.delete_task(db, task_id))
