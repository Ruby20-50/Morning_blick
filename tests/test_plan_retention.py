"""Retention for stored plans (RETENTION_DAYS, counted from created_at), the 4 am plan
day and the two delete buttons. Offline: SQLite in a temporary file; plans.plan_date is
fixed to TODAY by the factory fixture unless a test restores the real one."""

import logging
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

import app.api.plan_routes as plan_routes
import app.main as main_module
from app.ai_models.plan import DailyPlan
from app.config import Settings
from app.database.models import AppMeta, DailyPlanRecord, ProcessedWebhook, Task, utc_now
from app.main import create_app
from app.services import cleanup, plans, tasks
from app.services.plans import plan_date as real_plan_date
from tests.test_plan import (  # noqa: F401
    FAKE_URL, SECRET_OUTFIT, TODAY, factory, make_client, model, plan_card, plan_dict,
)

SETTINGS = Settings(database_url=FAKE_URL)
NOW = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)  # 09:00 in Berlin, plan day = TODAY


@pytest.fixture(autouse=True)
def fresh_throttle():
    cleanup.reset_cleanup_throttle()
    yield
    cleanup.reset_cleanup_throttle()


def add_plans(factory, *days: date, created_at: datetime | None = None) -> None:
    """One plan per day; created on its own day (relative to NOW) unless created_at is given."""
    with factory() as db:
        for day in days:
            made = created_at or NOW - timedelta(days=(TODAY - day).days)
            db.add(DailyPlanRecord(plan_date=day, created_at=made, model_name="tiny-model",
                                   plan_json=DailyPlan(**plan_dict()).model_dump_json()))
        db.commit()


def plan_days(factory) -> list[date]:
    with factory() as db:
        return list(db.scalars(select(DailyPlanRecord.plan_date).order_by(DailyPlanRecord.plan_date)))


def days_ago(n: int) -> date:
    return TODAY - timedelta(days=n)


# --- automatic deletion ---------------------------------------------------------

def test_older_plans_are_deleted_newer_kept(factory, caplog):
    add_plans(factory, days_ago(40), days_ago(15), days_ago(14), days_ago(1), TODAY)
    with caplog.at_level(logging.DEBUG):
        assert plans.cleanup_old_plans(SETTINGS, now=NOW) == 2
    assert plan_days(factory) == [days_ago(14), days_ago(1), TODAY]  # exactly 14 days old is kept
    assert "plans: cleanup deleted 2 old plans" in caplog.text
    assert SECRET_OUTFIT not in caplog.text


def test_retention_days_setting(factory):
    add_plans(factory, days_ago(2), days_ago(1), TODAY)
    assert plans.cleanup_old_plans(Settings(database_url=FAKE_URL, retention_days=1), now=NOW) == 1
    assert plan_days(factory) == [days_ago(1), TODAY]


def test_retention_counts_from_created_at_not_plan_date(factory):
    add_plans(factory, days_ago(40), created_at=NOW - timedelta(days=1))  # old date, made yesterday
    add_plans(factory, TODAY, created_at=NOW - timedelta(days=15))  # today's date, made long ago
    assert plans.cleanup_old_plans(SETTINGS, now=NOW) == 1
    assert plan_days(factory) == [days_ago(40)]


# --- the plan day starts at 4 am ---------------------------------------------------

@pytest.mark.parametrize(
    "local_time, expected",
    [
        ("2026-12-07T23:59", date(2026, 12, 7)),
        ("2026-12-08T00:30", date(2026, 12, 7)),  # after midnight: still yesterday's plan day
        ("2026-12-08T03:59", date(2026, 12, 7)),
        ("2026-12-08T04:00", date(2026, 12, 8)),  # 4 am: a new plan day
        ("2026-12-08T09:00", date(2026, 12, 8)),
    ],
)
def test_plan_day_starts_at_4_am_local_time(local_time, expected):
    berlin = datetime.fromisoformat(local_time).replace(tzinfo=plans.ZoneInfo("Europe/Berlin"))
    assert real_plan_date(Settings(), now=berlin) == expected
    assert real_plan_date(Settings(), now=berlin.astimezone(timezone.utc)) == expected  # any input zone


def test_yesterdays_plan_shows_until_4_am_then_is_hidden_not_deleted(monkeypatch, factory):
    monkeypatch.setattr(plans, "plan_date", real_plan_date)
    add_plans(factory, date(2026, 12, 7))
    clock = [datetime(2026, 12, 8, 3, 59, tzinfo=plans.ZoneInfo("Europe/Berlin"))]
    monkeypatch.setattr(plans, "now_in", lambda zone: clock[0].astimezone(zone))
    client = make_client()
    assert SECRET_OUTFIT in plan_card(client.get("/").text)
    clock[0] = datetime(2026, 12, 8, 4, 0, tzinfo=plans.ZoneInfo("Europe/Berlin"))
    card = plan_card(client.get("/").text)
    assert SECRET_OUTFIT not in card and "No plan yet" in card
    assert plan_days(factory) == [date(2026, 12, 7)]  # hidden, still stored


def test_cleanup_and_delete_all_leave_tasks_interests_and_webhooks_alone(factory):
    """There is no routes table yet; everything that is stored besides plans is checked."""
    long_ago = utc_now() - timedelta(days=400)
    with factory() as db:
        db.add_all([
            Task(title="open, old", created_at=long_ago),
            Task(title="done, old", done=True, done_at=long_ago),
            AppMeta(key=plans.INTERESTS_KEY, value="chess"),
            ProcessedWebhook(notification_id="n-1", received_at=long_ago),
        ])
        db.commit()
    add_plans(factory, days_ago(100), TODAY)
    plans.cleanup_old_plans(SETTINGS)
    plans.delete_all_plans(SETTINGS)
    assert plan_days(factory) == []
    with factory() as db:
        assert sorted(db.scalars(select(Task.title))) == ["done, old", "open, old"]
        assert db.get(AppMeta, plans.INTERESTS_KEY).value == "chess"
        assert db.get(ProcessedWebhook, "n-1") is not None


def test_cleanup_without_database_url_is_a_silent_skip(monkeypatch, caplog):
    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: pytest.fail("must not touch the database"))
    with caplog.at_level(logging.DEBUG):
        assert plans.cleanup_old_plans(Settings(database_url=None)) is None
        assert plans.maybe_cleanup_old_plans(Settings(database_url=None)) is None
    assert "cleanup" not in caplog.text


def test_cleanup_with_unavailable_database_does_not_raise(monkeypatch, caplog):
    def broken():
        raise OperationalError("DELETE FROM daily_plans", {}, Exception("connection to db.invalid refused"))

    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: broken)
    with caplog.at_level(logging.DEBUG):
        assert plans.cleanup_old_plans(SETTINGS) is None
        assert plans.maybe_cleanup_old_plans(SETTINGS) is None
        assert plans.maybe_cleanup_old_plans(SETTINGS) is None  # throttled: no retry
    lines = [r.getMessage() for r in caplog.records if "cleanup" in r.getMessage()]
    assert lines == ["plans: cleanup skipped: OperationalError"] * 2
    assert "db.invalid" not in caplog.text


def test_page_load_deletes_old_plans(factory):
    add_plans(factory, days_ago(30), TODAY)
    make_client().get("/")
    assert plan_days(factory) == [TODAY]


def test_page_load_cleanup_is_throttled_to_once_per_10_minutes(monkeypatch, factory):
    clock = [1000.0]
    monkeypatch.setattr(cleanup.time, "monotonic", lambda: clock[0])
    plan_calls, task_calls = [], []
    monkeypatch.setattr(plans, "cleanup_old_plans", lambda settings: plan_calls.append(1) or 0)
    monkeypatch.setattr(tasks, "cleanup_done_tasks", lambda settings: task_calls.append(1) or 0)
    client = make_client()

    client.get("/")
    client.get("/")
    clock[0] += cleanup.CLEANUP_INTERVAL_SECONDS - 1
    client.get("/")
    assert (len(plan_calls), len(task_calls)) == (1, 1)  # separate throttles, both ran once
    clock[0] += 1
    client.get("/")
    assert (len(plan_calls), len(task_calls)) == (2, 2)


def test_startup_runs_the_plan_cleanup(monkeypatch):
    seen = []
    monkeypatch.setattr(main_module, "init_db", lambda: True)
    monkeypatch.setattr(main_module, "cleanup_done_tasks", lambda settings: 0)
    monkeypatch.setattr(main_module, "cleanup_old_plans", lambda settings: seen.append(settings) or 0)
    with TestClient(create_app()):
        pass
    assert len(seen) == 1


def test_startup_skips_the_plan_cleanup_when_init_db_fails(monkeypatch):
    monkeypatch.setattr(main_module, "init_db", lambda: False)
    monkeypatch.setattr(main_module, "cleanup_old_plans", lambda settings: pytest.fail("must not run"))
    with TestClient(create_app()):
        pass



def test_plan_made_after_midnight_gets_the_calendar_date_but_is_filed_under_the_plan_day(
    monkeypatch, factory, model
):
    fake = model(plan_dict())
    monkeypatch.setattr(plans, "plan_date", real_plan_date)
    night = datetime(2026, 12, 8, 1, 30, tzinfo=plans.ZoneInfo("Europe/Berlin"))
    monkeypatch.setattr(plans, "now_in", lambda zone: night.astimezone(zone))
    monkeypatch.setattr(plan_routes, "today", lambda zone: night.astimezone(zone).date())
    make_client().post("/plan")
    assert fake.user_message().startswith("Today is Tuesday, 08 December 2026.")
    assert plan_days(factory) == [date(2026, 12, 7)]  # hidden at 4 am like the rest of that plan day

# --- delete buttons -------------------------------------------------------------

def test_delete_asks_first_with_a_plain_line(factory):
    add_plans(factory, TODAY)
    client = make_client()
    page = client.get("/").text
    card = plan_card(page)
    assert '<a href="/?plan_confirm=delete#plan">Delete</a>' in card
    assert '<a href="/?plan_confirm=delete_all#plan">Delete all stored plans</a>' in card
    assert 'action="/plan/delete"' not in card  # no delete form before the confirmation
    card = plan_card(client.get("/?plan_confirm=delete").text)
    assert "Delete today's plan?" in card and 'action="/plan/delete"' in card
    assert '<a href="/#plan">Cancel</a>' in card
    card = plan_card(client.get("/?plan_confirm=delete_all").text)
    assert "Delete all stored plans, including today's?" in card and 'action="/plan/delete-all"' in card
    for javascript in ["<script", "onclick", "confirm("]:
        assert javascript not in page


def test_delete_removes_only_todays_plan_and_confirms(factory):
    add_plans(factory, days_ago(1), TODAY)
    client = make_client()
    response = client.post("/plan/delete")
    assert response.status_code == 303 and response.headers["location"] == "/?plan_done=deleted#plan"
    assert plan_days(factory) == [days_ago(1)]
    card = plan_card(client.get("/?plan_done=deleted").text)
    assert "Today&#39;s plan was deleted." in card and "No plan yet" in card
    assert client.post("/plan/delete").headers["location"] == "/#plan"  # nothing left: no confirmation


def test_delete_all_removes_every_plan_keeps_interests_and_confirms(factory):
    add_plans(factory, days_ago(3), days_ago(1), TODAY)
    client = make_client()
    client.post("/plan/interests", data={"interests": "chess"})
    assert client.post("/plan/delete-all").headers["location"] == "/?plan_done=deleted_all#plan"
    assert plan_days(factory) == []
    card = plan_card(client.get("/?plan_done=deleted_all").text)
    assert "All stored plans were deleted." in card and 'value="chess"' in card
    assert client.post("/plan/delete-all").headers["location"] == "/#plan"


def test_delete_buttons_log_counts_only(factory, caplog):
    add_plans(factory, days_ago(1), TODAY)
    client = make_client()
    with caplog.at_level(logging.DEBUG):
        client.post("/plan/delete")
        client.post("/plan/delete-all")
    assert "plans: deleted today's plan (1)" in caplog.text
    assert "plans: deleted all stored plans (1)" in caplog.text
    assert SECRET_OUTFIT not in caplog.text


@pytest.mark.parametrize("path", ["/plan/delete", "/plan/delete-all"])
def test_delete_without_database_says_so(monkeypatch, path):
    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: pytest.fail("must not touch the database"))
    assert make_client(database_url=None).post(path).headers["location"] == "/?plan_error=no_database#plan"


@pytest.mark.parametrize("path", ["/plan/delete", "/plan/delete-all"])
def test_cross_site_delete_is_403_and_deletes_nothing(factory, path):
    add_plans(factory, TODAY)
    response = make_client().post(path, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403
    assert plan_days(factory) == [TODAY]


def test_unknown_confirm_and_done_values_are_ignored(factory):
    add_plans(factory, TODAY)
    card = plan_card(make_client().get("/?plan_confirm=%3Cscript%3E&plan_done=%3Cb%3E").text)
    assert "script" not in card and "&lt;b&gt;" not in card and "plan-confirm" not in card
