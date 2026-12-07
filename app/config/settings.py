"""Application settings, loaded from environment variables / a .env file."""

import os
import re
from functools import lru_cache

from dotenv import load_dotenv
from pydantic import BaseModel, field_validator

load_dotenv()

# Host names the app answers to (Host header check against DNS rebinding).
DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost")


class Settings(BaseModel):
    app_name: str = "Morning Blick"
    debug: bool = False
    host: str = "127.0.0.1"
    port: int = 8000
    nylas_api_key: str | None = None
    nylas_api_uri: str = "https://api.us.nylas.com"
    nylas_client_id: str | None = None
    nylas_grant_id: str | None = None
    email: str | None = None
    server_url: str | None = None
    nylas_webhook_secret: str | None = None
    app_base_url: str = "http://localhost:8000"
    allowed_hosts: list[str] = list(DEFAULT_ALLOWED_HOSTS)
    timezone: str = "Europe/Berlin"
    # Morning briefing providers
    http_timeout: float = 5.0  # per HTTP request, seconds
    provider_timeout: float = 8.0  # per provider (may include several requests), seconds
    weather_latitude: float = 52.52  # Berlin
    weather_longitude: float = 13.41
    weather_timezone: str = "Europe/Berlin"
    cache_ttl_weather: int = 900  # seconds
    hn_story_count: int = 5
    cache_ttl_hn: int = 600
    cache_ttl_nylas: int = 60
    cache_ttl_emails: int = 60
    database_url: str | None = None  # optional; enables storing webhook notifications
    done_task_hours: int = 24  # done tasks are deleted this many hours after done_at
    retention_days: int = 14  # stored daily plans are deleted this many days after created_at
    # Local language model (Ollama). No model name means "not configured".
    model_name: str | None = None
    ollama_url: str = "http://localhost:11434"
    confidence_threshold: float = 0.7  # chat router: a lower score asks to rephrase
    model_timeout: float = 120.0  # seconds; CPU-only models are slow, the first call loads the model

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _parse_allowed_hosts(cls, value: str | list[str]) -> list[str]:
        """Comma-separated host names; empty means the default. "*" (any host) is refused."""
        if isinstance(value, str):
            value = value.split(",")
        hosts = [host.strip().lower() for host in value if host and host.strip()]
        for host in hosts:
            if "*" in host:
                raise ValueError("ALLOWED_HOSTS must list host names; '*' (any host) is not allowed")
            if "/" in host or re.search(r":\d+$", host):
                raise ValueError(f"ALLOWED_HOSTS takes host names only, without scheme or port, got {host!r}")
        return hosts or list(DEFAULT_ALLOWED_HOSTS)

    @field_validator("confidence_threshold")
    @classmethod
    def _confidence_threshold_0_to_1(cls, value: float) -> float:
        if not 0 <= value <= 1:
            raise ValueError(f"CONFIDENCE_THRESHOLD must be between 0 and 1, got {value}")
        return value

    @field_validator("retention_days")
    @classmethod
    def _retention_days_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError(f"RETENTION_DAYS must be 1 or more (days a stored plan is kept), got {value}")
        return value

    @field_validator("done_task_hours")
    @classmethod
    def _done_task_hours_not_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError(f"DONE_TASK_HOURS must be 0 or more (hours after a task is checked off), got {value}")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings(
        app_name=os.getenv("APP_NAME", "Morning Blick"),
        debug=os.getenv("DEBUG", "false").lower() in {"1", "true", "yes"},
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        nylas_api_key=os.getenv("NYLAS_API_KEY") or None,
        nylas_api_uri=os.getenv("NYLAS_API_URI") or "https://api.us.nylas.com",
        nylas_client_id=os.getenv("NYLAS_CLIENT_ID") or None,
        # Empty string in .env counts as "not set" so the OAuth flow is used.
        nylas_grant_id=os.getenv("NYLAS_GRANT_ID") or None,
        email=os.getenv("EMAIL") or None,
        server_url=os.getenv("SERVER_URL") or None,
        nylas_webhook_secret=os.getenv("NYLAS_WEBHOOK_SECRET") or None,
        app_base_url=(os.getenv("APP_BASE_URL") or "http://localhost:8000").rstrip("/"),
        allowed_hosts=os.getenv("ALLOWED_HOSTS") or "",  # empty -> DEFAULT_ALLOWED_HOSTS
        timezone=os.getenv("TIMEZONE") or "Europe/Berlin",
        http_timeout=float(os.getenv("HTTP_TIMEOUT") or 5.0),
        provider_timeout=float(os.getenv("PROVIDER_TIMEOUT") or 8.0),
        weather_latitude=float(os.getenv("WEATHER_LATITUDE") or 52.52),
        weather_longitude=float(os.getenv("WEATHER_LONGITUDE") or 13.41),
        weather_timezone=os.getenv("WEATHER_TIMEZONE") or "Europe/Berlin",
        cache_ttl_weather=int(os.getenv("CACHE_TTL_WEATHER") or 900),
        hn_story_count=int(os.getenv("HN_STORY_COUNT") or 5),
        cache_ttl_hn=int(os.getenv("CACHE_TTL_HN") or 600),
        cache_ttl_nylas=int(os.getenv("CACHE_TTL_NYLAS") or 60),
        cache_ttl_emails=int(os.getenv("CACHE_TTL_EMAILS") or 60),
        database_url=os.getenv("DATABASE_URL") or None,
        done_task_hours=int(os.getenv("DONE_TASK_HOURS") or 24),  # empty value -> 24
        retention_days=int(os.getenv("RETENTION_DAYS") or 14),  # empty value -> 14
        model_name=(os.getenv("MODEL_NAME") or "").strip() or None,
        ollama_url=(os.getenv("OLLAMA_URL") or "http://localhost:11434").rstrip("/"),
        model_timeout=float(os.getenv("MODEL_TIMEOUT") or 120),
        confidence_threshold=float(os.getenv("CONFIDENCE_THRESHOLD") or 0.7),  # empty value -> 0.7
    )
