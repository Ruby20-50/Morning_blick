"""Host check against DNS rebinding: ALLOWED_HOSTS and TrustedHostMiddleware."""

from urllib.parse import urlsplit

import pytest
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.csrf import CSRFMiddleware
from app.config import Settings, get_settings
from app.main import create_app
from app.services.nylas_service import redirect_uri


@pytest.fixture
def app_with(monkeypatch):
    """Build the app with ALLOWED_HOSTS set as given (None: not set at all)."""

    def build(allowed_hosts: str | None):
        if allowed_hosts is None:
            monkeypatch.delenv("ALLOWED_HOSTS", raising=False)
        else:
            monkeypatch.setenv("ALLOWED_HOSTS", allowed_hosts)
        get_settings.cache_clear()
        return TestClient(create_app())

    yield build
    get_settings.cache_clear()


def status(client: TestClient, host: str, method: str = "GET", path: str = "/health", **kwargs) -> int:
    return client.request(method, path, headers={"Host": host, **kwargs.pop("headers", {})}, **kwargs).status_code


@pytest.mark.parametrize("value", [None, "", " , "], ids=["unset", "empty", "only-commas"])
def test_default_allows_only_localhost_names(app_with, value):
    client = app_with(value)
    assert status(client, "127.0.0.1:8000") == 200
    assert status(client, "localhost:8000") == 200
    assert status(client, "LOCALHOST:8000") == 200  # host names are case-insensitive
    response = client.get("/health", headers={"Host": "evil.example"})
    assert response.status_code == 400 and response.text == "Invalid host header"


def test_allowed_hosts_from_the_environment(app_with):
    client = app_with(" blick.example , 192.168.1.20 ")
    assert status(client, "blick.example:8000") == 200
    assert status(client, "192.168.1.20:8000") == 200
    assert status(client, "localhost:8000") == 400  # the default no longer applies
    assert get_settings().allowed_hosts == ["blick.example", "192.168.1.20"]


def test_foreign_host_is_rejected_before_csrf_and_routes(app_with):
    """DNS rebinding: the attacker's page is same-origin for the browser, so CSRF lets it
    pass; only the Host header shows the foreign name."""
    client = app_with(None)
    assert status(client, "evil.example:8000", "POST", "/tasks", data={"title": "x"},
                  headers={"Sec-Fetch-Site": "same-origin"}) == 400
    assert status(client, "evil.example:8000", "GET", "/") == 400


def test_host_check_is_the_outermost_middleware():
    middleware = [m.cls for m in create_app().user_middleware]
    assert middleware[0] is TrustedHostMiddleware  # first in this list = runs first
    assert middleware.index(TrustedHostMiddleware) < middleware.index(CSRFMiddleware)


@pytest.mark.parametrize(
    "value, words",
    [
        ("*", "'\\*' \\(any host\\) is not allowed"),
        ("localhost,*", "'\\*' \\(any host\\) is not allowed"),
        ("*.example.com", "'\\*' \\(any host\\) is not allowed"),
        ("localhost:8000", "without scheme or port"),
        ("http://localhost", "without scheme or port"),
    ],
)
def test_wildcards_ports_and_urls_are_refused(monkeypatch, value, words):
    monkeypatch.setenv("ALLOWED_HOSTS", value)
    get_settings.cache_clear()
    with pytest.raises(ValidationError, match=words):
        get_settings()
    get_settings.cache_clear()


def test_default_oauth_redirect_host_is_allowed(app_with):
    settings = Settings()
    assert urlsplit(redirect_uri(settings)).hostname in settings.allowed_hosts
    client = app_with(None)
    response = client.get("/oauth/exchange", headers={"Host": "localhost:8000"})
    assert response.text != "Invalid host header"  # reaches the route
