"""Shared test setup: no test may reach the network, and caches start empty."""

import json
import os
from pathlib import Path

# Before any app import (app.main builds the app at import time): TestClient sends
# "Host: testserver", which the host check must accept in tests. Overrides .env.
os.environ["ALLOWED_HOSTS"] = "127.0.0.1,localhost,testserver"

import httpx2
import ollama
import pytest
import requests

from app.ai_models import client as model_client
from app.config import get_settings
from app.services import cache, http

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _refuse_network(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("network access is disabled in tests", request=request)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any client the app builds itself refuses to connect; tests pass their own MockTransport client."""
    monkeypatch.setattr(
        http, "make_http_client", lambda settings: httpx2.Client(transport=httpx2.MockTransport(_refuse_network))
    )


@pytest.fixture(autouse=True)
def no_nylas_network(monkeypatch):
    """The Nylas SDK sends requests via requests.request; refuse them (tests use a fake client)."""

    def refuse(*args, **kwargs):
        raise requests.ConnectionError("network access is disabled in tests")

    monkeypatch.setattr(requests, "request", refuse)


class _RefusingOllamaClient:
    def __init__(self, **kwargs):
        pass

    def chat(self, **kwargs):
        raise ConnectionError("model access is disabled in tests")


@pytest.fixture(autouse=True)
def no_model_server(monkeypatch):
    """The real .env may set MODEL_NAME: no test may reach a real Ollama server.
    Tests that need answers install their own fake ollama.Client."""
    monkeypatch.setattr(ollama, "Client", _RefusingOllamaClient)
    model_client._client.cache_clear()
    yield
    model_client._client.cache_clear()


@pytest.fixture(autouse=True)
def no_database_url(monkeypatch):
    """Tests never use a real database: DATABASE_URL (e.g. from .env) is removed."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def empty_caches():
    cache.clear_all()
    yield
    cache.clear_all()


def mock_client(handler) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler))
