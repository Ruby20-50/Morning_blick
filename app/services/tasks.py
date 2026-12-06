"""Manual tasks: validation, database operations and the page section. No AI.

Logging rule: ids, counts and exception types only. Never task titles.

Done tasks are deleted DONE_TASK_HOURS after done_at (cleanup_done_tasks). Open tasks
are never deleted automatically.
"""

import logging
import re
import threading
import time
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import Task, utc_now
from app.database.session import get_sessionmaker
from app.schemas.briefing import TaskItem, TaskSection

logger = logging.getLogger(__name__)

TITLE_MAX = 200
MAX_OPEN_TASKS = 200
CLEANUP_INTERVAL_SECONDS = 600  # page loads run the cleanup at most this often
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

# Error codes travel in the redirect URL; the page maps them to these fixed texts,
# so user input is never echoed back through the URL.
ERROR_MESSAGES = {
    "title_empty": "Please enter a task title.",
    "title_too_long": f"Task titles can have at most {TITLE_MAX} characters.",
    "bad_due_date": "The due date must be a date like 2026-12-31.",
    "too_many_open": f"You already have {MAX_OPEN_TASKS} open tasks. Check some off or delete them first.",
    "not_found": "That task no longer exists.",
    "no_database": "Tasks need the database.",
}


class TaskError(Exception):
    """A user-facing problem; `code` is a key of ERROR_MESSAGES."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class TasksNotConfiguredError(RuntimeError):
    """DATABASE_URL is missing: the Tasks section shows "Tasks need the database"."""


def clean_title(raw: str) -> str:
    title = raw.strip()
    if not title:
        raise TaskError("title_empty")
    if len(title) > TITLE_MAX:
        raise TaskError("title_too_long")
    return title


def parse_due_date(raw: str) -> date | None:
    """Empty means no due date; otherwise strictly YYYY-MM-DD (what <input type=date> sends)."""
    raw = raw.strip()
    if not raw:
        return None
    if not _ISO_DATE.fullmatch(raw):
        raise TaskError("bad_due_date")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise TaskError("bad_due_date") from None


def session_for(settings: Settings) -> Session:
    if not settings.database_url:
        raise TasksNotConfiguredError("DATABASE_URL is not set")
    return get_sessionmaker()()


def create_task(db: Session, title: str, due_date: date | None) -> int:
    open_count = db.scalar(select(func.count()).select_from(Task).where(Task.done.is_(False))) or 0
    if open_count >= MAX_OPEN_TASKS:
        raise TaskError("too_many_open")
    task = Task(title=title, due_date=due_date)
    db.add(task)
    db.commit()
    logger.info("tasks: created id=%d (%d open)", task.id, open_count + 1)
    return task.id


def toggle_task(db: Session, task_id: int) -> bool:
    """Flip done/open; returns the new `done` value."""
    task = db.get(Task, task_id)
    if task is None:
        raise TaskError("not_found")
    task.done = not task.done
    task.done_at = utc_now() if task.done else None
    db.commit()
    logger.info("tasks: id=%d done=%s", task_id, task.done)
    return task.done


def delete_task(db: Session, task_id: int) -> None:
    """Removes the row immediately. Nothing deletes tasks automatically."""
    task = db.get(Task, task_id)
    if task is None:
        raise TaskError("not_found")
    db.delete(task)
    db.commit()
    logger.info("tasks: deleted id=%d", task_id)


def delete_expired_done(db: Session, hours: int, now: datetime | None = None) -> int:
    """Delete done tasks whose done_at is at least `hours` old; returns the row count.
    Open tasks are never touched, whatever their age."""
    cutoff = (now or utc_now()) - timedelta(hours=hours)
    result = db.execute(
        delete(Task).where(Task.done.is_(True), Task.done_at.is_not(None), Task.done_at <= cutoff)
    )
    db.commit()
    return result.rowcount or 0


def cleanup_done_tasks(settings: Settings, now: datetime | None = None) -> int | None:
    """Never raises. Returns the number of deleted rows, or None if skipped
    (no DATABASE_URL: silent; database error: one line with the exception type)."""
    if not settings.database_url:
        return None
    try:
        with session_for(settings) as db:
            deleted = delete_expired_done(db, settings.done_task_hours, now)
    except SQLAlchemyError as exc:
        logger.warning("tasks: cleanup skipped: %s", type(exc).__name__)
        return None
    logger.info("tasks: cleanup deleted %d done tasks", deleted)
    return deleted


# In-memory throttle: monotonic time of the last cleanup attempt (per process).
_cleanup_lock = threading.Lock()
_last_cleanup: float | None = None


def reset_cleanup_throttle() -> None:
    global _last_cleanup
    with _cleanup_lock:
        _last_cleanup = None


def maybe_cleanup_done_tasks(settings: Settings) -> int | None:
    """Run cleanup_done_tasks unless an attempt started less than
    CLEANUP_INTERVAL_SECONDS ago. A failed attempt counts too, so an unreachable
    database is not retried (with its connect timeout) on every page load."""
    global _last_cleanup
    if not settings.database_url:
        return None
    now = time.monotonic()
    with _cleanup_lock:
        if _last_cleanup is not None and now - _last_cleanup < CLEANUP_INTERVAL_SECONDS:
            return None
        _last_cleanup = now
    return cleanup_done_tasks(settings)


def list_tasks(db: Session) -> list[TaskItem]:
    """All open tasks (due date first, undated last, then oldest first), then all done
    ones, most recently checked off first. Expired done tasks are removed by the cleanup."""
    open_tasks = db.scalars(
        select(Task)
        .where(Task.done.is_(False))
        .order_by(Task.due_date.is_(None), Task.due_date, Task.created_at, Task.id)
    ).all()
    done_tasks = db.scalars(
        select(Task).where(Task.done.is_(True)).order_by(Task.done_at.desc(), Task.id.desc())
    ).all()
    return [
        TaskItem(id=t.id, title=t.title, done=t.done, due_date=t.due_date) for t in [*open_tasks, *done_tasks]
    ]


def get_task_section(settings: Settings) -> TaskSection:
    """Blocking (database); the briefing runs it in its thread pool. Not cached, so a
    change shows on the next page load. The throttled cleanup runs first, so an
    expired done task is not shown."""
    maybe_cleanup_done_tasks(settings)
    with session_for(settings) as db:
        items = list_tasks(db)
    logger.info("tasks: %d shown", len(items))
    return TaskSection.from_items(items)
