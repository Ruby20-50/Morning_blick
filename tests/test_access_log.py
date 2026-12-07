"""uvicorn's access log: the OAuth code and state are masked; other paths unchanged."""

import logging

import pytest
from fastapi.testclient import TestClient

from app.api.access_log import ACCESS_LOGGER, OAuthCodeFilter, install_access_log_filter, mask_query_values
from app.main import create_app

FORMAT = '%s - "%s %s HTTP/%s" %d'  # the format uvicorn 0.54 uses (h11_impl / httptools_impl)


def access_record(path_with_query: str) -> logging.LogRecord:
    args = ("127.0.0.1:51000", "GET", path_with_query, "1.1", 200)
    return logging.LogRecord(ACCESS_LOGGER, logging.INFO, __file__, 1, FORMAT, args, None)


@pytest.fixture
def access_logger():
    logger = logging.getLogger(ACCESS_LOGGER)
    saved = list(logger.filters)
    yield logger
    logger.filters[:] = saved


def test_oauth_code_and_state_are_masked():
    record = access_record("/oauth/exchange?code=SECRET&state=X")
    assert OAuthCodeFilter().filter(record) is True  # the line is kept
    message = record.getMessage()
    assert message == '127.0.0.1:51000 - "GET /oauth/exchange?code=***&state=*** HTTP/1.1" 200'
    assert "SECRET" not in message and "X" not in message


def test_other_paths_are_unchanged():
    for path in ["/tasks?code=1", "/", "/oauth/exchange-other?code=SECRET", "/nylas/auth"]:
        record = access_record(path)
        before = record.getMessage()
        OAuthCodeFilter().filter(record)
        assert record.getMessage() == before


def test_records_with_another_shape_are_left_alone():
    record = logging.LogRecord(ACCESS_LOGGER, logging.INFO, __file__, 1, "plain %s", ("x",), None)
    OAuthCodeFilter().filter(record)
    assert record.getMessage() == "plain x"


@pytest.mark.parametrize(
    "raw, masked",
    [
        ("/oauth/exchange", "/oauth/exchange"),
        ("/oauth/exchange?code", "/oauth/exchange?code=***"),
        ("/oauth/exchange?code=a%3Db&&state=", "/oauth/exchange?code=***&state=***"),
        ("/oauth/exchange?error=access_denied&error_description=SECRET+TEXT",
         "/oauth/exchange?error=***&error_description=***"),
    ],
)
def test_every_query_value_is_masked(raw, masked):
    assert mask_query_values(raw) == masked


def test_filter_on_the_real_logger_installed_once(access_logger, caplog):
    install_access_log_filter()
    install_access_log_filter()
    assert sum(isinstance(f, OAuthCodeFilter) for f in access_logger.filters) == 1
    with caplog.at_level(logging.INFO, logger=ACCESS_LOGGER):
        access_logger.info(FORMAT, "127.0.0.1:51000", "GET", "/oauth/exchange?code=SECRET&state=X", "1.1", 302)
        access_logger.info(FORMAT, "127.0.0.1:51000", "GET", "/health?probe=1", "1.1", 200)
    assert "SECRET" not in caplog.text and "code=***&state=***" in caplog.text
    assert '"GET /health?probe=1 HTTP/1.1" 200' in caplog.text


def test_startup_installs_the_filter(access_logger):
    access_logger.filters[:] = [f for f in access_logger.filters if not isinstance(f, OAuthCodeFilter)]
    with TestClient(create_app()):  # runs the lifespan
        assert any(isinstance(f, OAuthCodeFilter) for f in access_logger.filters)
