"""POST /ask: route the question, then the gate (in code) decides what happens.

1. route(question): one structured call -> request_type, confidence_score, description.
2. The gate: a score below CONFIDENCE_THRESHOLD -> no action, ask to rephrase;
   "other" -> a fixed out-of-scope text; "question_about_day" -> answer_question() with
   the DESCRIPTION (not the original question), today's plan, build_facts(), the past
   plans retrieval.retrieve() found (their dates are listed under the answer as sources,
   by the code) and the read tools; "add_task" -> propose_task() with the DESCRIPTION: a proposal only. The page
   shows it with Approve (a form posting to POST /tasks, validated like a task typed by
   hand) and Discard (POST /ask/discard, creates nothing). The model never writes.
An empty or too long question makes no model call. Model errors show the client's fixed
texts; no model text is ever shown in an error. Runs in the thread pool, like POST /plan.
Logging: request type, score (2 decimals), action and elapsed seconds; never the
question, the description, the answer or the proposed title.
"""

import logging
import time
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from app.ai_models.answer import answer_question
from app.ai_models.client import ERROR_MESSAGES as MODEL_ERRORS
from app.ai_models.client import ModelError
from app.ai_models.propose_task import propose_task
from app.ai_models.retrieval import retrieve
from app.ai_models.router import route
from app.api.forms import form_fields
from app.api.routes import optional_grant_id, templates
from app.config import Settings, get_settings
from app.services.briefing import build_briefing
from app.services.facts import build_facts
from app.services.nylas_service import today

logger = logging.getLogger(__name__)
router = APIRouter()

QUESTION_MAX = 500
EMPTY_QUESTION = "Please type a question."
TOO_LONG = f"Questions can have at most {QUESTION_MAX} characters."
NOT_SURE = "I was not sure what you meant. Please rephrase your question."
OUT_OF_SCOPE = (
    "Sorry, I can only answer questions about your day: today's plan, the weather, "
    "your appointments and tasks, the number of new emails and the news, or add a task."
)


def handle_question(settings: Settings, grant_id: str | None, question: str) -> dict[str, Any]:
    """Blocking (model calls, briefing). Returns the template fields for ask.html."""
    started = time.monotonic()
    result: dict[str, Any] = {
        "description": None, "answer": None, "notice": None, "error": None,
        "proposal_title": None, "proposal_due": None, "sources": [],
    }
    try:
        routed = route(question)
        result["description"] = routed.description
        if routed.confidence_score < settings.confidence_threshold:
            action, result["notice"] = "low_confidence", NOT_SURE
        elif routed.request_type == "other":
            action, result["notice"] = "out_of_scope", OUT_OF_SCOPE
        elif routed.request_type == "add_task":
            proposal = propose_task(routed.description, today(ZoneInfo(settings.timezone)))
            result["proposal_title"] = proposal.title
            result["proposal_due"] = proposal.due_date.isoformat() if proposal.due_date else ""
            action = "proposed"
        else:
            briefing = build_briefing(settings, grant_id=grant_id)
            given = retrieve(settings, routed.description)
            result["answer"] = answer_question(
                routed.description, briefing, build_facts(briefing), [past.text for past in given]
            )
            result["sources"] = [past.plan_date.isoformat() for past in given]  # exactly what the model got
            action = "answered"
    except ModelError as error:
        result["error"] = MODEL_ERRORS[error.code]  # fixed text; already logged by the client
        logger.info("ask: action=model_error code=%s elapsed=%.1fs", error.code, time.monotonic() - started)
        return result
    logger.info(
        "ask: type=%s score=%.2f action=%s elapsed=%.1fs",
        routed.request_type, routed.confidence_score, action, time.monotonic() - started,
    )
    return result


@router.post("/ask", response_class=HTMLResponse)
async def ask_question(request: Request, settings: Settings = Depends(get_settings)) -> HTMLResponse:
    question = (await form_fields(request)).get("question", "").strip()
    context: dict[str, Any] = {"question": question}
    status = 200
    if not question:
        context["error"], status = EMPTY_QUESTION, 400
    elif len(question) > QUESTION_MAX:
        context["error"], status = TOO_LONG, 400
    else:
        context |= await run_in_threadpool(handle_question, settings, optional_grant_id(request, settings), question)
    return templates.TemplateResponse(request, "ask.html", context, status_code=status)


@router.post("/ask/discard")
async def discard_proposal() -> RedirectResponse:
    """Discard of a proposed task: creates nothing, back to the start page (303)."""
    logger.info("ask: action=discarded")
    return RedirectResponse("/", status_code=303)
