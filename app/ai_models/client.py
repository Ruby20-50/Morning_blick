"""The one place that talks to the language model (a local Ollama server).

Basic call: ask(system, user) -> the model's text. Structured call:
ask_structured(system, user, schema) -> a validated Pydantic object. Tool loop:
ask_with_tools(system, user, declarations, runners) -> the final text (read tools only,
at most MAX_TOOL_ROUNDS requests). Every failure
becomes a ModelError with a short code. Logging rule: one line per failure with the
exception type, the HTTP status if there is one, and the elapsed seconds. Never the
prompt, the answer, the model's error text or the server address.

Package: ollama 0.6.5 (Client(host=..., timeout=...) -> chat(model, messages)).
Structured output (docs.ollama.com/capabilities/structured-outputs): pass the Pydantic
model's JSON schema as `format`, then validate message.content with
model_validate_json; the docs advise temperature 0.
Tools (docs.ollama.com/capabilities/tool-calling and the package's _types.py): chat(tools=[JSON schema])
returns message.tool_calls (Optional: may be None), each with function.name and
function.arguments; results go back as {"role": "tool", "tool_name": ..., "content": ...}.
Errors it raises, from its source: ResponseError (HTTP error status, has status_code),
the built-in ConnectionError (server not reachable), and httpx timeouts unwrapped.
"""

import logging
import time
from functools import lru_cache
from collections.abc import Callable, Mapping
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


def _send(messages: list[dict[str, Any]], started: float, **extra: Any) -> Any:
    """One chat request without streaming; returns the response message or raises ModelError."""
    settings = get_settings()
    if not settings.model_name:
        error = ModelError("not_configured")
        _log_failure(error, "ModelNotConfigured", started)
        raise error
    try:
        response = _client(settings.ollama_url, settings.model_timeout).chat(
            model=settings.model_name, messages=messages, stream=False, **extra
        )
        return response.message
    except Exception as exc:  # noqa: BLE001 - every failure becomes a ModelError
        error = _classify(exc)
        _log_failure(error, type(exc).__name__, started)
        raise error from None


def _text_of(message: Any, started: float) -> str:
    """The message's non-empty text, or ModelError("bad_answer")."""
    text = (getattr(message, "content", None) or "").strip()
    if not text:
        error = ModelError("bad_answer")
        _log_failure(error, "EmptyAnswer", started)
        raise error
    return text


def _chat(system: str, user: str, started: float, **extra: Any) -> str:
    """One system + user request; returns non-empty text or raises ModelError."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    return _text_of(_send(messages, started, **extra), started)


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


MAX_TOOL_ROUNDS = 3
REFUSED_UNKNOWN = '{"error": "unknown tool, not executed"}'
REFUSED_ARGUMENTS = '{"error": "invalid arguments, not executed"}'


def ask_with_tools(
    system: str, user: str, declarations: list[dict[str, Any]], runners: Mapping[str, Callable[[Any], str]]
) -> str:
    """Blocking; the model's final text after at most MAX_TOOL_ROUNDS requests.

    Pattern: docs.ollama.com/capabilities/tool-calling ("agent loop"), with a hard limit.
    Each round is one request with `declarations` as tools. A reply without tool calls
    (tool_calls missing, None or empty) ends the loop with its text. Otherwise each call
    is answered with a role "tool" message: the runner's result (data for the model), or
    a fixed refusal for an unknown name or arguments the runner rejects (ValidationError);
    a refused call is never executed. Still calling tools after the last round is
    ModelError("bad_answer"). Logging: tool names (unknown ones as "unknown") and the
    round count only; never arguments, results or text.
    """
    started = time.monotonic()
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for round_number in range(1, MAX_TOOL_ROUNDS + 1):
        message = _send(messages, started, tools=declarations)
        calls = list(getattr(message, "tool_calls", None) or [])
        if not calls:
            logger.info("model tools: done rounds=%d elapsed=%.1fs", round_number, time.monotonic() - started)
            return _text_of(message, started)
        messages.append({
            "role": "assistant",
            "content": getattr(message, "content", None) or "",
            "tool_calls": [{"function": {"name": c.function.name, "arguments": c.function.arguments}} for c in calls],
        })
        names = []
        for call in calls:
            name, runner = call.function.name, runners.get(call.function.name)
            if runner is None:
                names.append("unknown(refused)")
                result = REFUSED_UNKNOWN
            else:
                try:
                    result = runner(call.function.arguments)
                    names.append(name)
                except ValidationError:  # its message contains the arguments: name only
                    names.append(f"{name}(refused)")
                    result = REFUSED_ARGUMENTS
            messages.append({"role": "tool", "tool_name": name, "content": result})
        logger.info("model tools: round=%d tools=%s", round_number, ",".join(names))
    error = ModelError("bad_answer")
    _log_failure(error, "ToolRoundLimit", started)
    raise error
