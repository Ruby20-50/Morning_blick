"""The one place that talks to the language model (a local Ollama server).

Basic call: ask(system, user) -> the model's text. Structured call:
ask_structured(system, user, schema) -> a validated Pydantic object. Every failure
becomes a ModelError with a short code. Logging rule: one line per failure with the
exception type, the HTTP status if there is one, and the elapsed seconds. Never the
prompt, the answer, the model's error text or the server address.

Package: ollama 0.6.5 (Client(host=..., timeout=...) -> chat(model, messages)).
Structured output (docs.ollama.com/capabilities/structured-outputs): pass the Pydantic
model's JSON schema as `format`, then validate message.content with
model_validate_json; the docs advise temperature 0.
Errors it raises, from its source: ResponseError (HTTP error status, has status_code),
the built-in ConnectionError (server not reachable), and httpx timeouts unwrapped.
"""

import logging
import time
from functools import lru_cache
from typing import Any, TypeVar

import httpx
import ollama
from pydantic import BaseModel, ValidationError

from app.config import get_settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

ERROR_MESSAGES = {
    "not_configured": "The model is not configured: set MODEL_NAME in .env to a name from `ollama list`.",
    "unreachable": "The model server is unreachable: is Ollama running at OLLAMA_URL?",
    "timeout": "The model did not answer in time: raise MODEL_TIMEOUT in .env.",
    "bad_answer": "The model gave no usable answer.",
}


class ModelError(Exception):
    """`code` is a key of ERROR_MESSAGES; the message is that fixed text, never model output."""

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(ERROR_MESSAGES[code])
        self.code = code
        self.status = status


@lru_cache
def _client(host: str, timeout: float) -> ollama.Client:
    """Created on first use (never at import time), one per address and timeout."""
    return ollama.Client(host=host, timeout=timeout)


def _classify(exc: Exception) -> ModelError:
    if isinstance(exc, ollama.ResponseError):
        # 404: the model in MODEL_NAME is not pulled on this server.
        code = "not_configured" if exc.status_code == 404 else "bad_answer"
        return ModelError(code, exc.status_code if exc.status_code > 0 else None)
    if isinstance(exc, httpx.TimeoutException):
        return ModelError("timeout")
    if isinstance(exc, (ConnectionError, httpx.TransportError)):
        return ModelError("unreachable")
    return ModelError("bad_answer")


def _log_failure(error: ModelError, exc_type: str, started: float) -> None:
    logger.warning(
        "model call failed: code=%s error=%s status=%s elapsed=%.1fs",
        error.code,
        exc_type,
        "-" if error.status is None else error.status,
        time.monotonic() - started,
    )


def _chat(system: str, user: str, started: float, **extra: Any) -> str:
    """One chat request without streaming; returns non-empty text or raises ModelError."""
    settings = get_settings()
    if not settings.model_name:
        error = ModelError("not_configured")
        _log_failure(error, "ModelNotConfigured", started)
        raise error
    try:
        response = _client(settings.ollama_url, settings.model_timeout).chat(
            model=settings.model_name,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            stream=False,
            **extra,
        )
        text = (response.message.content or "").strip()
    except Exception as exc:  # noqa: BLE001 - every failure becomes a ModelError
        error = _classify(exc)
        _log_failure(error, type(exc).__name__, started)
        raise error from None
    if not text:
        error = ModelError("bad_answer")
        _log_failure(error, "EmptyAnswer", started)
        raise error
    return text


def ask(system: str, user: str) -> str:
    """Blocking; the model's text. Raises ModelError on any failure."""
    return _chat(system, user, time.monotonic())


def ask_structured(system: str, user: str, schema: type[T]) -> T:
    """Blocking; the answer validated against `schema`. Invalid JSON or a schema
    violation is ModelError("bad_answer"); the answer is never repaired."""
    started = time.monotonic()
    text = _chat(system, user, started, format=schema.model_json_schema(), options={"temperature": 0})
    try:
        return schema.model_validate_json(text)
    except ValidationError as exc:  # its message contains the answer: type only
        error = ModelError("bad_answer")
        _log_failure(error, type(exc).__name__, started)
        raise error from None
