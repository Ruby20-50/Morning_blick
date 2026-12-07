"""app/ai_models/client.py: the basic and the structured model call. Offline: ollama.Client is replaced by
a fake; no test ever builds a real client or reaches a server."""

import importlib
import importlib.util
import logging
from types import SimpleNamespace

import httpx
import ollama
import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.ai_models import client
from app.config import Settings
from app.scripts import try_model

PROMPT = "SECRET-PROMPT what should I do first?"
SYSTEM = "SECRET-SYSTEM you plan the day"
ANSWER = "SECRET-ANSWER start with the report"


class FakeClient:
    def __init__(self, result=None, raises: Exception | None = None):
        self.result, self.raises, self.calls, self.init = result, raises, [], None

    def __call__(self, **kwargs):  # stands in for ollama.Client(host=..., timeout=...)
        self.init = kwargs
        return self

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        if self.raises:
            raise self.raises
        return self.result


def answer(text):
    return SimpleNamespace(message=SimpleNamespace(content=text))


@pytest.fixture
def use(monkeypatch):
    """Install a fake client and settings; returns the fake."""

    def install(fake: FakeClient, **settings) -> FakeClient:
        values = {"model_name": "tiny-model", "ollama_url": "http://SECRET-HOST:11434", "model_timeout": 7.0}
        values.update(settings)
        monkeypatch.setattr(client, "get_settings", lambda: Settings(**values))
        monkeypatch.setattr(ollama, "Client", fake)
        client._client.cache_clear()
        return fake

    yield install
    client._client.cache_clear()


def test_success_returns_the_text_and_sends_system_and_user(use):
    fake = use(FakeClient(answer(f"  {ANSWER}\n")))
    assert client.ask(SYSTEM, PROMPT) == ANSWER
    assert fake.init == {"host": "http://SECRET-HOST:11434", "timeout": 7.0}
    (call,) = fake.calls
    assert call["model"] == "tiny-model" and call["stream"] is False
    assert call["messages"] == [{"role": "system", "content": SYSTEM}, {"role": "user", "content": PROMPT}]


def test_client_is_created_once_and_reused(use):
    fake = use(FakeClient(answer("ok")))
    client.ask("s", "u")
    client.ask("s", "u")
    assert client._client.cache_info().misses == 1 and len(fake.calls) == 2


def request():
    return httpx.Request("POST", "http://SECRET-HOST:11434/api/chat")


@pytest.mark.parametrize(
    "exc, code, status",
    [
        (ConnectionError("Failed to connect to Ollama SECRET-HOST"), "unreachable", None),
        (httpx.ConnectError("refused SECRET-HOST", request=request()), "unreachable", None),
        (httpx.RemoteProtocolError("dropped SECRET-HOST", request=request()), "unreachable", None),
        (httpx.ReadTimeout("timed out SECRET-HOST", request=request()), "timeout", None),
        (httpx.ConnectTimeout("timed out SECRET-HOST", request=request()), "timeout", None),
        (ollama.ResponseError('{"error":"model SECRET-MODEL-TEXT not found"}', 404), "not_configured", 404),
        (ollama.ResponseError("SECRET-MODEL-TEXT out of memory", 500), "bad_answer", 500),
        (ollama.RequestError("SECRET-MODEL-TEXT must provide a model"), "bad_answer", None),
        (ValueError("SECRET-MODEL-TEXT unexpected shape"), "bad_answer", None),
    ],
    ids=["connection", "connect-error", "protocol", "read-timeout", "connect-timeout", "404", "500", "request", "other"],
)
def test_each_failure_becomes_the_right_model_error(use, caplog, exc, code, status):
    use(FakeClient(raises=exc))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(client.ModelError) as info:
            client.ask(SYSTEM, PROMPT)
    assert info.value.code == code and info.value.status == status
    assert str(info.value) == client.ERROR_MESSAGES[code]
    records = [r for r in caplog.records if r.name == "app.ai_models.client"]
    assert len(records) == 1  # one line per failure
    expected_status = "-" if status is None else str(status)
    assert records[0].getMessage().startswith(
        f"model call failed: code={code} error={type(exc).__name__} status={expected_status} elapsed="
    )
    for private in ["SECRET-PROMPT", "SECRET-SYSTEM", "SECRET-HOST", "SECRET-MODEL-TEXT"]:
        assert private not in caplog.text
    assert info.value.__cause__ is None and info.value.__suppress_context__  # model text not chained


@pytest.mark.parametrize("content", ["", "   \n", None])
def test_empty_answer_is_bad_answer(use, caplog, content):
    use(FakeClient(answer(content)))
    with caplog.at_level(logging.WARNING), pytest.raises(client.ModelError) as info:
        client.ask(SYSTEM, PROMPT)
    assert info.value.code == "bad_answer"
    assert "error=EmptyAnswer" in caplog.text


@pytest.mark.parametrize("name", [None, ""])
def test_not_configured_fails_before_any_network_call(monkeypatch, caplog, name):
    monkeypatch.setattr(client, "get_settings", lambda: Settings(model_name=name))
    monkeypatch.setattr(ollama, "Client", lambda **kw: pytest.fail("no client may be built"))
    client._client.cache_clear()
    with caplog.at_level(logging.WARNING), pytest.raises(client.ModelError) as info:
        client.ask(SYSTEM, PROMPT)
    assert info.value.code == "not_configured"
    assert "code=not_configured error=ModelNotConfigured status=- elapsed=" in caplog.text


def test_success_logs_nothing_with_prompt_or_answer(use, caplog):
    use(FakeClient(answer(ANSWER)))
    with caplog.at_level(logging.DEBUG):
        client.ask(SYSTEM, PROMPT)
    for private in ["SECRET-PROMPT", "SECRET-SYSTEM", "SECRET-ANSWER", "SECRET-HOST"]:
        assert private not in caplog.text


# --- ask_structured -------------------------------------------------------------

class Small(BaseModel):
    model_config = ConfigDict(extra="forbid")
    word: str = Field(max_length=10)


def test_structured_returns_the_validated_object_and_sends_the_schema(use):
    fake = use(FakeClient(answer('{"word": "hello"}')))
    assert client.ask_structured(SYSTEM, PROMPT, Small) == Small(word="hello")
    (call,) = fake.calls
    assert call["format"] == Small.model_json_schema()
    assert call["options"] == {"temperature": 0} and call["stream"] is False
    assert call["messages"] == [{"role": "system", "content": SYSTEM}, {"role": "user", "content": PROMPT}]


@pytest.mark.parametrize(
    "content",
    ["SECRET-ANSWER not json", '{"word": "SECRET-ANSWER"', '{"word": "SECRET-ANSWER-far-too-long"}',
     '{"word": "ok", "SECRET-ANSWER": 1}', '{"other": "SECRET-ANSWER"}'],
    ids=["not-json", "broken-json", "too-long", "extra-field", "missing-field"],
)
def test_structured_invalid_answer_is_bad_answer_without_its_text(use, caplog, content):
    use(FakeClient(answer(content)))
    with caplog.at_level(logging.DEBUG), pytest.raises(client.ModelError) as info:
        client.ask_structured(SYSTEM, PROMPT, Small)
    assert info.value.code == "bad_answer" and str(info.value) == client.ERROR_MESSAGES["bad_answer"]
    assert "model call failed: code=bad_answer error=ValidationError status=- elapsed=" in caplog.text
    assert "SECRET-ANSWER" not in caplog.text and "SECRET-PROMPT" not in caplog.text
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_structured_passes_transport_errors_through(use):
    use(FakeClient(raises=ConnectionError("SECRET-HOST")))
    with pytest.raises(client.ModelError) as info:
        client.ask_structured(SYSTEM, PROMPT, Small)
    assert info.value.code == "unreachable"


def test_importing_the_module_makes_no_call(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("import must not build a client or call the model")

    monkeypatch.setattr(ollama, "Client", forbidden)
    monkeypatch.setattr(ollama, "chat", forbidden)
    # Execute a fresh copy of the module under another name (reload would replace
    # ModelError for the rest of the test session).
    spec = importlib.util.spec_from_file_location("client_import_check", client.__file__)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))


# --- try-it script -------------------------------------------------------------

def test_script_prints_the_answer(use, capsys):
    use(FakeClient(answer("Start with the report.")))
    assert try_model.main(["What", "first?"]) == 0
    assert capsys.readouterr().out == "Start with the report.\n"


@pytest.mark.parametrize(
    "settings, raises, words",
    [
        ({"model_name": None}, None, "not configured"),
        ({}, ConnectionError("x"), "unreachable"),
    ],
)
def test_script_says_what_failed_in_plain_words(use, capsys, settings, raises, words):
    use(FakeClient(raises=raises), **settings)
    assert try_model.main(["hi"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and words in captured.err


def test_script_without_a_question_shows_usage(capsys):
    assert try_model.main([]) == 2
    assert "Usage:" in capsys.readouterr().err
