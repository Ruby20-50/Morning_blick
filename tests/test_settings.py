"""Settings read from the environment (never from the real .env in tests)."""

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.main import create_app


@pytest.fixture
def env(monkeypatch):
    def set_env(**values):
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        return get_settings

    yield set_env
    get_settings.cache_clear()


def test_done_task_hours_default_and_empty_value_use_24(env, monkeypatch):
    monkeypatch.delenv("DONE_TASK_HOURS", raising=False)
    assert env()().done_task_hours == 24
    assert env(DONE_TASK_HOURS="")().done_task_hours == 24  # key present, no value


def test_done_task_hours_zero_is_allowed(env):
    assert env(DONE_TASK_HOURS="0")().done_task_hours == 0


def test_negative_done_task_hours_is_rejected_with_a_clear_message(env):
    with pytest.raises(ValidationError, match="DONE_TASK_HOURS must be 0 or more"):
        env(DONE_TASK_HOURS="-1")()
    with pytest.raises(ValidationError, match="DONE_TASK_HOURS must be 0 or more"):
        Settings(done_task_hours=-5)


def test_negative_done_task_hours_stops_startup(env):
    env(DONE_TASK_HOURS="-3")
    with pytest.raises(ValidationError, match="DONE_TASK_HOURS"):
        create_app()


def test_model_settings_defaults_and_empty_values(env, monkeypatch):
    for key in ["MODEL_NAME", "OLLAMA_URL", "MODEL_TIMEOUT"]:
        monkeypatch.delenv(key, raising=False)
    settings = env()()
    assert (settings.model_name, settings.ollama_url, settings.model_timeout) == (
        None, "http://localhost:11434", 120.0)
    settings = env(MODEL_NAME="", OLLAMA_URL="", MODEL_TIMEOUT="")()  # keys present, no values
    assert (settings.model_name, settings.ollama_url, settings.model_timeout) == (
        None, "http://localhost:11434", 120.0)


def test_model_settings_from_environment(env):
    settings = env(MODEL_NAME=" tiny-model ", OLLAMA_URL="http://127.0.0.1:11500/", MODEL_TIMEOUT="300")()
    assert (settings.model_name, settings.ollama_url, settings.model_timeout) == (
        "tiny-model", "http://127.0.0.1:11500", 300.0)


# --- rule 5: .env.example, settings.py, docker-compose.yml and README stay in sync ---

ROOT = Path(__file__).resolve().parent.parent


def example_keys() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE))


def app_keys() -> set[str]:
    return set(re.findall(r'os\.getenv\("([A-Z0-9_]+)"', (ROOT / "app/config/settings.py").read_text(encoding="utf-8")))


def compose_keys() -> set[str]:
    return set(re.findall(r"\$\{([A-Z0-9_]+)", (ROOT / "docker-compose.yml").read_text(encoding="utf-8")))


def test_every_env_example_key_is_read_somewhere():
    assert example_keys() - (app_keys() | compose_keys()) == set()


def test_every_key_read_is_in_env_example():
    assert (app_keys() | compose_keys()) - example_keys() == set()


def test_every_app_key_is_in_the_readme_config_table():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    table = readme.split("## Configuration (`.env`)")[1].split("\n## ")[0]
    assert {key for key in app_keys() if f"`{key}`" not in table} == set()


# --- RETENTION_DAYS ---------------------------------------------------------------

def test_retention_days_default_empty_and_value(env, monkeypatch):
    monkeypatch.delenv("RETENTION_DAYS", raising=False)
    assert env()().retention_days == 14
    assert env(RETENTION_DAYS="")().retention_days == 14  # key present, no value
    assert env(RETENTION_DAYS="30")().retention_days == 30


@pytest.mark.parametrize("value", ["0", "-1"])
def test_retention_days_below_one_stops_startup(env, value):
    env(RETENTION_DAYS=value)
    with pytest.raises(ValidationError, match=f"RETENTION_DAYS must be 1 or more .*got {value}"):
        create_app()


# --- CONFIDENCE_THRESHOLD -----------------------------------------------------------

def test_confidence_threshold_default_empty_and_value(env, monkeypatch):
    monkeypatch.delenv("CONFIDENCE_THRESHOLD", raising=False)
    assert env()().confidence_threshold == 0.7
    assert env(CONFIDENCE_THRESHOLD="")().confidence_threshold == 0.7  # key present, no value
    assert env(CONFIDENCE_THRESHOLD="0")().confidence_threshold == 0.0
    assert env(CONFIDENCE_THRESHOLD="1")().confidence_threshold == 1.0
    assert env(CONFIDENCE_THRESHOLD="0.85")().confidence_threshold == 0.85


@pytest.mark.parametrize("value", ["-0.1", "1.5", "nan"])
def test_confidence_threshold_outside_0_to_1_stops_startup(env, value):
    env(CONFIDENCE_THRESHOLD=value)
    with pytest.raises(ValidationError, match="CONFIDENCE_THRESHOLD must be between 0 and 1"):
        create_app()
