"""Nylas webhooks: signature verification (HMAC-SHA256 over the raw body) and reading
the stored notifications back.

Logging rule: exception types only. Only ids, the event type and the received time are
stored; never subjects, senders, bodies or addresses.
"""

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select

from app.config import Settings
from app.database.models import ProcessedWebhook, utc_now
from app.database.session import get_sessionmaker

logger = logging.getLogger(__name__)

RECENT_NOTIFICATION_HOURS = 24
RECENT_NOTIFICATION_LIMIT = 5


@dataclass(frozen=True)
class EmailNotification:
    message_id: str
    event_type: str
    received_at: datetime


def is_valid_signature(raw_body: bytes, signature: str | None, secret: str) -> bool:
    """True if `signature` (hex, from x-nylas-signature) matches HMAC-SHA256(secret, raw_body)."""
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    # Compare as bytes: compare_digest raises TypeError on non-ASCII str input,
    # and header values can contain arbitrary characters.
    return hmac.compare_digest(expected.encode(), signature.lower().encode("utf-8", "surrogateescape"))


def recent_email_notifications(settings: Settings) -> list[EmailNotification]:
    """The newest stored message.created notifications from the last
    RECENT_NOTIFICATION_HOURS, newest first, at most RECENT_NOTIFICATION_LIMIT.

    Never raises: without DATABASE_URL, or if the database fails, returns [].
    """
    if not settings.database_url:
        return []
    since = utc_now() - timedelta(hours=RECENT_NOTIFICATION_HOURS)
    query = (
        select(ProcessedWebhook.message_id, ProcessedWebhook.event_type, ProcessedWebhook.received_at)
        .where(
            ProcessedWebhook.event_type == "message.created",
            ProcessedWebhook.message_id.is_not(None),
            ProcessedWebhook.received_at >= since,
        )
        .order_by(ProcessedWebhook.received_at.desc())
        .limit(RECENT_NOTIFICATION_LIMIT)
    )
    try:
        with get_sessionmaker()() as db:
            rows = db.execute(query).all()
    except Exception as exc:  # noqa: BLE001 - the page must never fail because of the database
        # Type only: messages can contain the host, user or URL.
        logger.warning("Could not read webhook notifications: %s", type(exc).__name__)
        return []
    return [EmailNotification(message_id=m, event_type=t, received_at=r) for m, t, r in rows]
