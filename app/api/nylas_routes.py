"""Nylas email, OAuth and webhook routes."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings, get_settings
from app.database.crud import mark_processed
from app.database.session import get_sessionmaker
from app.schemas.nylas_email_schema import EmailObject, EmailRequest
from app.schemas.nylas_webhook_schema import WebhookEvent
from app.services import nylas_service, nylas_webhook

logger = logging.getLogger(__name__)

router = APIRouter(tags=["nylas"])


def get_grant_id(request: Request, settings: Settings = Depends(get_settings)) -> str:
    if settings.nylas_grant_id:
        return settings.nylas_grant_id
    grant_id = request.state.session.get("grant_id")
    if grant_id:
        return grant_id
    raise HTTPException(status_code=401, detail="Not authenticated")


@router.get("/nylas/auth", response_model=None)
def nylas_auth(request: Request, settings: Settings = Depends(get_settings)) -> dict[str, str] | RedirectResponse:
    if settings.nylas_grant_id:
        return {"grant_id": settings.nylas_grant_id, "source": "env"}
    grant_id = request.state.session.get("grant_id")
    if not grant_id:
        return RedirectResponse(nylas_service.build_auth_url(settings))
    return {"grant_id": grant_id, "source": "session"}


@router.get(nylas_service.OAUTH_CALLBACK_PATH)
def oauth_exchange(request: Request, code: str = Query(...), settings: Settings = Depends(get_settings)) -> RedirectResponse:
    try:
        grant_id = nylas_service.exchange_code(code, settings)
    except Exception as exc:
        # Type only: the message or traceback can contain the code, URLs or tokens.
        logger.error("Nylas OAuth code exchange failed: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="OAuth code exchange failed")
    request.state.session["grant_id"] = grant_id
    return RedirectResponse("/nylas/auth")


@router.get("/nylas/recent-emails", response_model=list[EmailObject], response_model_by_alias=True)
def recent_emails(grant_id: str = Depends(get_grant_id)) -> list[EmailObject]:
    try:
        return nylas_service.list_recent_emails(grant_id)
    except Exception as exc:
        logger.error("Fetching recent emails failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Could not fetch emails")


@router.post("/nylas/send-email")
def send_email(
    payload: EmailRequest,
    grant_id: str = Depends(get_grant_id),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    try:
        return nylas_service.send_email(grant_id, payload, settings)
    except Exception as exc:
        logger.error("Sending email failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Could not send email")


def record_notification(event: WebhookEvent) -> bool:
    """Store the notification (ids and type only). False if it was already stored.

    A database error is logged (type only) and treated as a new notification.
    """
    message_id = None
    if event.type == "message.created":
        obj = event.data.get("object")
        if isinstance(obj, dict) and isinstance(obj.get("id"), str):
            message_id = obj["id"]
    try:
        with get_sessionmaker()() as db:
            return mark_processed(db, event.id, event_type=event.type, message_id=message_id)
    except SQLAlchemyError as exc:
        logger.warning("Could not record webhook notification %s: %s", event.id, type(exc).__name__)
        return True


@router.get("/events", response_class=PlainTextResponse)
def webhook_challenge(challenge: str = Query(...)) -> PlainTextResponse:
    # Nylas verifies a new webhook URL by expecting the challenge echoed back.
    return PlainTextResponse(challenge, status_code=200)


@router.post("/events")
async def webhook_event(request: Request, settings: Settings = Depends(get_settings)) -> dict[str, str]:
    # The signature covers the exact bytes Nylas sent, so read them before any parsing.
    raw_body = await request.body()
    secret = settings.nylas_webhook_secret
    if not secret:
        logger.warning("Rejecting webhook: NYLAS_WEBHOOK_SECRET is not configured")
        raise HTTPException(status_code=401, detail="Invalid signature")
    if not nylas_webhook.is_valid_signature(raw_body, request.headers.get("x-nylas-signature"), secret):
        logger.warning("Rejecting webhook: missing or invalid x-nylas-signature")
        raise HTTPException(status_code=401, detail="Invalid signature")

    try:
        event = WebhookEvent.model_validate_json(raw_body)
    except ValidationError:
        # Signed by Nylas but not the shape we expect: return 200 so Nylas doesn't retry.
        logger.warning("Ignoring signed webhook with a malformed payload")
        return {"status": "ok"}

    # Nylas retries deliveries, so the same notification id can arrive more than once.
    if settings.database_url and not await run_in_threadpool(record_notification, event):
        logger.info("Ignoring duplicate webhook notification %s", event.id)
        return {"status": "ok"}

    if event.type == "message.created":
        raw = event.data.get("object")
        try:
            if not isinstance(raw, dict):
                raise ValueError("data.object is missing or not an object")
            email = nylas_service.to_email_object(raw)
        except (ValidationError, ValueError):
            # Already logged field-by-field; still return 200 so Nylas doesn't retry.
            logger.warning("Ignoring message.created webhook %s with an unexpected payload", event.id)
        else:
            # Ids only: never the subject, sender, snippet or body.
            logger.info("New email id=%s thread_id=%s", email.id, email.thread_id)
    return {"status": "ok"}
