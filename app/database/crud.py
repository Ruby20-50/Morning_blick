from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.database.models import ProcessedWebhook


def mark_processed(
    db: Session,
    notification_id: str,
    event_type: str | None = None,
    message_id: str | None = None,
) -> bool:
    """True if new, False if this notification was already handled."""
    db.add(ProcessedWebhook(notification_id=notification_id, event_type=event_type, message_id=message_id))
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False
