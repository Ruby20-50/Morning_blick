"""The failure log line of run_providers: key=value, no exception text."""

import logging
import re
import time

import pytest
from nylas.models.errors import NylasApiError, NylasApiErrorResponse, NylasApiErrorResponseData, NylasSdkTimeoutError

from app.schemas.briefing import NewsSection, WeatherSection
from app.services import briefing

FAKE_SECRET = "sk-FAKE-SECRET-123"
LINE = re.compile(
    r"briefing provider failed: provider=(?P<provider>\w+) error=(?P<error>\w+) "
    r"status=(?P<status>\d+|-) elapsed=(?P<elapsed>\d+\.\d)s"
)


def nylas_api_error(status: int) -> NylasApiError:
    data = NylasApiErrorResponseData(type="unauthorized", message=f"invalid key {FAKE_SECRET}")
    return NylasApiError(NylasApiErrorResponse(request_id="req-1", error=data), status_code=status)


def run_failing(exc: BaseException, caplog, timeout: float = 2.0) -> dict[str, str]:
    def fail():
        raise exc

    providers = {"weather": (fail, WeatherSection), "news": (lambda: NewsSection.from_items([]), NewsSection)}
    with caplog.at_level(logging.WARNING, logger="app.services.briefing"):
        results = briefing.run_providers(providers, timeout)
    assert results["weather"].status == "unavailable"  # page behaviour unchanged
    assert results["news"].status == "empty"
    [match] = [m.groupdict() for m in LINE.finditer(caplog.text)]  # exactly one line, for the failed provider
    return match


def test_nylas_api_error_logs_its_status_but_not_its_message(caplog):
    line = run_failing(nylas_api_error(401), caplog)
    assert line["provider"] == "weather" and line["error"] == "NylasApiError" and line["status"] == "401"
    assert FAKE_SECRET not in caplog.text and "invalid key" not in caplog.text and "req-1" not in caplog.text


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError(f"failed for https://example.com/?key={FAKE_SECRET}"),
        ValueError(FAKE_SECRET),
        NylasSdkTimeoutError(url=f"https://api.us.nylas.com/v3/grants/{FAKE_SECRET}/messages", timeout=5),
    ],
    ids=["runtime", "value", "nylas-timeout"],
)
def test_other_errors_log_no_status_and_no_exception_text(caplog, exc):
    line = run_failing(exc, caplog)
    assert line["error"] == type(exc).__name__ and line["status"] == "-"
    assert FAKE_SECRET not in caplog.text and "https://" not in caplog.text


def test_elapsed_is_present_and_numeric(caplog):
    line = run_failing(RuntimeError("x"), caplog)
    assert float(line["elapsed"]) >= 0.0


def test_deadline_overrun_logs_timeout_without_status(caplog):
    def slow():
        time.sleep(0.5)
        return WeatherSection.from_items(["late"])

    with caplog.at_level(logging.WARNING, logger="app.services.briefing"):
        results = briefing.run_providers({"weather": (slow, WeatherSection)}, timeout=0.1)
    assert results["weather"].status == "unavailable"
    [line] = [m.groupdict() for m in LINE.finditer(caplog.text)]
    assert line["error"] == "TimeoutError" and line["status"] == "-"
    float(line["elapsed"])


def test_successful_providers_log_nothing(caplog):
    with caplog.at_level(logging.WARNING, logger="app.services.briefing"):
        briefing.run_providers({"news": (lambda: NewsSection.from_items([]), NewsSection)}, 2.0)
    assert "briefing provider failed" not in caplog.text
