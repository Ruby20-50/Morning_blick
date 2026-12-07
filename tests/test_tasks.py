"""Manual tasks: routes, validation, page section. Offline, SQLite in a temporary file only.

SQLite is acceptable here: the tests cover inserts, updates, deletes, counts and
ordering, which behave the same on Postgres. Timezone round-trips are not asserted.
"""

import logging
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.database.models import Base, Task
from app.main import create_app
from app.services import cleanup, tasks

FAKE_URL = "postgresql+psycopg://user:pw@db.invalid:5432/postgres"  # dummy; replaced by SQLite
SECRET_TITLE = "SECRET-TITLE-call-the-landlord"


NOW = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def fresh_throttle():
    cleanup.reset_cleanup_throttle()
    yield
    cleanup.reset_cleanup_throttle()


@pytest.fixture
def factory(monkeypatch, tmp_path):
    # A file database: each thread gets its own connection, as with Postgres. (One shared
    # in-memory connection would let the parallel tasks and plan cards undo each other.)
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: factory)
    yield factory
    engine.dispose()


def make_client(**settings) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(**settings)
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def client(factory):
    return make_client(database_url=FAKE_URL)


def rows(factory) -> list[Task]:
    with factory() as db:
        return list(db.scalars(select(Task).order_by(Task.id)))


def add(client, title, due_date=""):
    return client.post("/tasks", data={"title": title, "due_date": due_date})


def section(html: str) -> str:
    start = html.index('<section class="card my-tasks" id="my-tasks">')
    return html[start : html.index("</section>", start)]


def assert_back(response, error=None):
    assert response.status_code == 303
    expected = f"/?task_error={error}#my-tasks" if error else "/#my-tasks"
    assert response.headers["location"] == expected


# --- create / toggle / delete -----------------------------------------------

def test_create_trims_title_and_stores_due_date(client, factory):
    assert_back(add(client, "  Buy milk  ", "2026-12-10"))
    (task,) = rows(factory)
    assert (task.title, task.done, task.due_date, task.done_at) == ("Buy milk", False, date(2026, 12, 10), None)
    assert task.created_at is not None

    page = section(client.get("/").text)
    assert "Buy milk" in page and "due 2026-12-10" in page
    assert 'action="/tasks/1/done"' in page and 'action="/tasks/1/delete"' in page


def test_create_without_due_date(client, factory):
    assert_back(add(client, "Read chapter 3"))
    assert rows(factory)[0].due_date is None


def test_toggle_sets_and_clears_done_at(client, factory):
    add(client, "Laundry")
    assert_back(client.post("/tasks/1/done"))
    (task,) = rows(factory)
    assert task.done is True and task.done_at is not None
    assert "Reopen" in section(client.get("/").text)

    assert_back(client.post("/tasks/1/done"))
    (task,) = rows(factory)
    assert task.done is False and task.done_at is None


def test_delete_removes_the_row_immediately(client, factory):
    add(client, "Keep")
    add(client, "Remove")
    assert_back(client.post("/tasks/2/delete"))
    assert [t.title for t in rows(factory)] == ["Keep"]
    assert "Remove" not in section(client.get("/").text)


@pytest.mark.parametrize("action", ["done", "delete"])
def test_unknown_task_id_is_not_found(client, action):
    assert_back(client.post(f"/tasks/999/{action}"), "not_found")


def test_non_numeric_id_is_rejected_without_500(client):
    assert client.post("/tasks/abc/delete").status_code == 422


def test_order_open_by_due_date_then_done(client, factory):
    add(client, "No date")
    add(client, "Later", "2026-12-20")
    add(client, "Sooner", "2026-12-08")
    add(client, "Finished")
    client.post("/tasks/4/done")
    with factory() as db:
        titles = [t.title for t in tasks.list_tasks(db)]
    assert titles == ["Sooner", "Later", "No date", "Finished"]


# --- validation -------------------------------------------------------------

@pytest.mark.parametrize(
    "title, due_date, error",
    [
        ("", "", "title_empty"),
        ("   \t ", "", "title_empty"),
        ("x" * 201, "", "title_too_long"),
        ("ok", "2026-13-01", "bad_due_date"),
        ("ok", "12/10/2026", "bad_due_date"),
        ("ok", "20261210", "bad_due_date"),
        ("ok", "2026-W49-1", "bad_due_date"),
        ("ok", "tomorrow", "bad_due_date"),
    ],
)
def test_validation_errors_store_nothing(client, factory, title, due_date, error):
    assert_back(add(client, title, due_date), error)
    assert rows(factory) == []


def test_missing_form_fields_are_a_validation_error(client, factory):
    assert_back(client.post("/tasks", content=b""), "title_empty")


def test_title_of_200_characters_after_trimming_is_allowed(client, factory):
    assert_back(add(client, "  " + "y" * 200 + "  "))
    assert len(rows(factory)[0].title) == 200


def test_at_most_200_open_tasks(client, factory):
    with factory() as db:
        db.add_all(Task(title=f"t{i}") for i in range(tasks.MAX_OPEN_TASKS))
        db.commit()
    assert_back(add(client, "one too many"), "too_many_open")
    assert len(rows(factory)) == 200

    client.post("/tasks/1/done")  # done tasks do not count
    assert_back(add(client, "now it fits"))
    assert len(rows(factory)) == 201


def test_error_code_shows_a_fixed_message(client):
    page = section(client.get("/?task_error=title_too_long").text)
    assert "Task titles can have at most 200 characters." in page


def test_unknown_error_code_is_ignored(client):
    page = section(client.get("/?task_error=%3Cscript%3Ealert(1)%3C/script%3E").text)
    assert "task-error" not in page and "script" not in page


# --- no database ------------------------------------------------------------

def test_without_database_url_page_says_tasks_need_the_database(monkeypatch):
    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: pytest.fail("must not touch the database"))
    client = make_client(database_url=None)
    html = client.get("/").text
    page = section(html)
    assert "Tasks need the database" in page
    assert 'action="/tasks"' not in page and "Currently unavailable" not in page
    assert '<section class="card facts">' in html  # the other cards still render

    for path in ["/tasks", "/tasks/1/done", "/tasks/1/delete"]:
        response = client.post(path, data={"title": "x"})
        assert_back(response, "no_database")
    assert "Tasks need the database." in section(client.get("/?task_error=no_database").text)


def test_unreachable_database_never_returns_500(monkeypatch, caplog):
    def broken():
        raise OperationalError("SELECT 1", {}, Exception("connection to db.invalid refused"))

    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: broken)
    client = make_client(database_url=FAKE_URL)
    with caplog.at_level(logging.WARNING):
        assert "Tasks need the database" in section(client.get("/").text)
        for path in ["/tasks", "/tasks/1/done", "/tasks/1/delete"]:
            assert_back(client.post(path, data={"title": "x"}), "no_database")
    assert "tasks: database unavailable: OperationalError" in caplog.text
    assert "db.invalid" not in caplog.text


# --- privacy and escaping ---------------------------------------------------

def test_titles_never_appear_in_logs(client, caplog):
    with caplog.at_level(logging.DEBUG):
        add(client, SECRET_TITLE, "2026-12-24")
        add(client, "x" * 201 + SECRET_TITLE)  # rejected input is not logged either
        client.get("/")
        client.post("/tasks/1/done")
        client.post("/tasks/1/delete")
    assert "tasks: created id=1 (1 open)" in caplog.text
    assert "tasks: id=1 done=True" in caplog.text
    assert "tasks: deleted id=1" in caplog.text
    assert SECRET_TITLE not in caplog.text


def test_html_in_a_title_is_escaped(client):
    add(client, "<script>alert(1)</script><b>bold</b>")
    page = section(client.get("/").text)
    assert "<script>" not in page and "<b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;&lt;b&gt;bold&lt;/b&gt;" in page


# --- headings and order -----------------------------------------------------

def test_headings_render(client):
    html = client.get("/").text
    assert "<h2>Tasks</h2>" in section(html)
    assert "My tasks" not in html
    assert "<h2>Appointments</h2>" in html and "Tasks of the day" not in html


def test_done_tasks_render_below_open_ones(client, factory):
    add(client, "Open one")
    add(client, "Finished one")
    add(client, "Open two")
    client.post("/tasks/2/done")
    page = section(client.get("/").text)
    label = page.index('<p class="done-label">Done</p>')
    assert page.index("Open one") < label and page.index("Open two") < label
    assert page.index("Finished one") > label
    assert page.index('class="task-list-done"') > label


def test_no_done_label_without_done_tasks(client):
    add(client, "Only open")
    assert "done-label" not in section(client.get("/").text)


def test_more_than_20_done_tasks_are_all_listed(client, factory):
    with factory() as db:
        db.add_all(Task(title=f"d{i}", done=True, done_at=tasks.utc_now()) for i in range(25))
        db.commit()
    with factory() as db:
        assert len(tasks.list_tasks(db)) == 25


def test_an_open_task_can_be_deleted(client, factory):
    add(client, "Open and deletable")
    page = section(client.get("/").text)
    assert 'action="/tasks/1/delete"' in page
    assert_back(client.post("/tasks/1/delete"))
    assert rows(factory) == []


# --- 24-hour cleanup --------------------------------------------------------

def seed(factory):
    """Old/new done tasks and old/new open tasks, relative to NOW."""
    with factory() as db:
        db.add_all([
            Task(title="done 25h ago", done=True, done_at=NOW - timedelta(hours=25)),
            Task(title="done exactly 24h ago", done=True, done_at=NOW - timedelta(hours=24)),
            Task(title="done 23h ago", done=True, done_at=NOW - timedelta(hours=23)),
            Task(title="open, created a year ago", created_at=NOW - timedelta(days=365)),
            Task(title="open, new", created_at=NOW),
        ])
        db.commit()


def titles(factory):
    return [t.title for t in rows(factory)]


def test_cleanup_deletes_only_done_tasks_older_than_24_hours(factory):
    seed(factory)
    deleted = tasks.cleanup_done_tasks(Settings(database_url=FAKE_URL), now=NOW)
    assert deleted == 2
    assert titles(factory) == ["done 23h ago", "open, created a year ago", "open, new"]


def test_cleanup_never_deletes_open_tasks(factory):
    seed(factory)
    tasks.cleanup_done_tasks(Settings(database_url=FAKE_URL), now=NOW + timedelta(days=3650))
    assert titles(factory) == ["open, created a year ago", "open, new"]


def test_done_task_hours_setting(factory):
    seed(factory)
    assert tasks.cleanup_done_tasks(Settings(database_url=FAKE_URL, done_task_hours=0), now=NOW) == 3
    assert titles(factory) == ["open, created a year ago", "open, new"]


def test_done_task_hours_from_environment(monkeypatch):
    from app.config import get_settings as real_get_settings

    assert real_get_settings().done_task_hours == 24
    monkeypatch.setenv("DONE_TASK_HOURS", "0")
    real_get_settings.cache_clear()
    assert real_get_settings().done_task_hours == 0


def test_reopening_clears_done_at_so_it_is_not_deleted(client, factory):
    add(client, "Reopened")
    client.post("/tasks/1/done")
    client.post("/tasks/1/done")  # reopen
    (task,) = rows(factory)
    assert task.done is False and task.done_at is None
    tasks.cleanup_done_tasks(Settings(database_url=FAKE_URL), now=NOW + timedelta(days=30))
    assert titles(factory) == ["Reopened"]


def test_page_load_hides_an_expired_done_task(client, factory):
    with factory() as db:
        db.add(Task(title="Expired", done=True, done_at=tasks.utc_now() - timedelta(hours=25)))
        db.commit()
    assert "Expired" not in section(client.get("/").text)
    assert rows(factory) == []


def test_page_load_cleanup_is_throttled_to_once_per_10_minutes(monkeypatch, client, factory):
    clock = [1000.0]
    monkeypatch.setattr(cleanup.time, "monotonic", lambda: clock[0])
    calls = []
    monkeypatch.setattr(tasks, "cleanup_done_tasks", lambda settings: calls.append(1) or 0)

    client.get("/")
    client.get("/")
    clock[0] += cleanup.CLEANUP_INTERVAL_SECONDS - 1
    client.get("/")
    assert len(calls) == 1
    clock[0] += 1
    client.get("/")
    assert len(calls) == 2


def test_cleanup_without_database_url_is_a_silent_skip(monkeypatch, caplog):
    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: pytest.fail("must not touch the database"))
    with caplog.at_level(logging.DEBUG):
        assert tasks.cleanup_done_tasks(Settings(database_url=None)) is None
        assert tasks.maybe_cleanup_done_tasks(Settings(database_url=None)) is None
    assert "cleanup" not in caplog.text


def test_cleanup_with_unavailable_database_does_not_raise(monkeypatch, caplog):
    def broken():
        raise OperationalError("DELETE FROM tasks", {}, Exception("connection to db.invalid refused"))

    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: broken)
    with caplog.at_level(logging.DEBUG):
        assert tasks.cleanup_done_tasks(Settings(database_url=FAKE_URL)) is None
        # A failed attempt also counts for the throttle: the second call does not retry.
        assert tasks.maybe_cleanup_done_tasks(Settings(database_url=FAKE_URL)) is None
        assert tasks.maybe_cleanup_done_tasks(Settings(database_url=FAKE_URL)) is None
    lines = [r.getMessage() for r in caplog.records if "cleanup" in r.getMessage()]
    assert lines == ["tasks: cleanup skipped: OperationalError"] * 2
    assert "db.invalid" not in caplog.text


def test_startup_runs_the_cleanup_and_survives_a_broken_database(monkeypatch, factory):
    import app.main as main_module

    monkeypatch.setattr(main_module, "init_db", lambda: True)
    seen = []
    monkeypatch.setattr(main_module, "cleanup_done_tasks", lambda settings: seen.append(settings) or 0)
    with TestClient(create_app()):
        pass
    assert len(seen) == 1

    def broken():
        raise OperationalError("DELETE FROM tasks", {}, Exception("down"))

    monkeypatch.setattr(main_module, "cleanup_done_tasks", tasks.cleanup_done_tasks)
    monkeypatch.setattr(
        main_module, "get_settings", lambda: Settings(database_url=FAKE_URL, allowed_hosts="testserver")
    )
    monkeypatch.setattr(tasks, "get_sessionmaker", lambda: broken)
    with TestClient(create_app()) as started:
        assert started.get("/health").status_code == 200


def test_startup_skips_the_cleanup_when_init_db_fails(monkeypatch):
    import app.main as main_module

    monkeypatch.setattr(main_module, "init_db", lambda: False)
    monkeypatch.setattr(main_module, "cleanup_done_tasks", lambda settings: pytest.fail("must not run"))
    with TestClient(create_app()):
        pass


def test_cleanup_logs_only_the_count(factory, caplog):
    with factory() as db:
        db.add(Task(title=SECRET_TITLE, done=True, done_at=NOW - timedelta(hours=48)))
        db.commit()
    with caplog.at_level(logging.DEBUG):
        tasks.cleanup_done_tasks(Settings(database_url=FAKE_URL), now=NOW)
    assert "tasks: cleanup deleted 1 done tasks" in caplog.text
    assert SECRET_TITLE not in caplog.text
