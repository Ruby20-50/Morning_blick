"""CSRF middleware: cross-site POST/PUT/PATCH/DELETE get a plain 403. Offline."""

import logging

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.services import nylas_service

PORT = 8123
BASE = "https://blick.example.org"  # APP_BASE_URL used for these tests

PROTECTED = ["/tasks", "/tasks/1/done", "/tasks/1/delete", "/ask", "/nylas/send-email"]


@pytest.fixture
def client(monkeypatch):
    # Never the real .env: fixed PORT and APP_BASE_URL for the allowed origins.
    monkeypatch.setenv("PORT", str(PORT))
    monkeypatch.setenv("APP_BASE_URL", BASE)
    get_settings.cache_clear()
    return TestClient(create_app())


def post(client, path="/ask", **headers):
    return client.post(path, data={"question": "hi"}, headers=headers)


@pytest.mark.parametrize("site", ["same-origin", "none", "Same-Origin"])
def test_sec_fetch_site_same_origin_or_none_passes(client, site):
    assert post(client, **{"Sec-Fetch-Site": site}).status_code == 200


@pytest.mark.parametrize("site", ["cross-site", "same-site", "bogus", ""])
def test_sec_fetch_site_other_values_are_403(client, site):
    response = post(client, **{"Sec-Fetch-Site": site})
    assert response.status_code == 403
    assert response.text == "Forbidden"
    assert response.headers["content-type"].startswith("text/plain")


def test_sec_fetch_site_wins_over_origin(client):
    # A same-origin fetch with an unusual Origin still passes; cross-site never does.
    assert post(client, **{"Sec-Fetch-Site": "same-origin", "Origin": "https://evil.example"}).status_code == 200
    assert post(client, **{"Sec-Fetch-Site": "cross-site", "Origin": f"http://localhost:{PORT}"}).status_code == 403


@pytest.mark.parametrize("origin", [f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}", BASE, BASE.upper()])
def test_allowed_origins_pass(client, origin):
    assert post(client, Origin=origin).status_code == 200


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "null",
        f"http://localhost:{PORT + 1}",  # another local port
        "http://localhost",  # no port
        f"https://localhost:{PORT}",  # other scheme
        f"{BASE}.evil.example",
    ],
)
def test_foreign_origins_are_403(client, origin):
    assert post(client, Origin=origin).status_code == 403


def test_no_headers_pass(client):
    # curl, the Nylas webhook and the other tests send neither header.
    assert post(client).status_code == 200


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_safe_methods_always_pass(client, method):
    response = client.request(method, "/health", headers={"Sec-Fetch-Site": "cross-site", "Origin": "null"})
    assert response.status_code != 403


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_other_unsafe_methods_are_checked(client, method):
    response = client.request(method, "/health", headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403


@pytest.mark.parametrize("path", PROTECTED)
def test_routes_are_protected_before_they_run(client, monkeypatch, path):
    monkeypatch.setattr(nylas_service, "get_nylas_client", lambda: pytest.fail("route must not run"))
    monkeypatch.setattr("app.services.tasks.get_sessionmaker", lambda: pytest.fail("route must not run"))
    headers = {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"}
    response = client.post(path, json={"subject": "s", "body": "b", "to_email": "x@example.com"}, headers=headers)
    assert response.status_code == 403
    assert "session_id" not in response.cookies  # blocked before the session middleware


def test_blocked_request_logs_method_path_and_reason_only(client, caplog):
    with caplog.at_level(logging.WARNING, logger="app.api.csrf"):
        post(client, "/tasks/7/delete?x=SECRET-QUERY", Origin="https://SECRET-ORIGIN.example")
        post(client, "/ask", **{"Sec-Fetch-Site": "cross-site"})
    assert "csrf: blocked method=POST path=/tasks/7/delete reason=origin" in caplog.text
    assert "csrf: blocked method=POST path=/ask reason=sec_fetch_site" in caplog.text
    assert "SECRET-ORIGIN" not in caplog.text and "SECRET-QUERY" not in caplog.text
    assert "cross-site" not in caplog.text


def test_webhook_without_browser_headers_still_reaches_the_route(client):
    # No Sec-Fetch-Site/Origin (like Nylas): the route answers (401 without a valid signature), not the CSRF 403.
    response = client.post("/events", content=b"{}", headers={"content-type": "application/json"})
    assert response.status_code == 401
