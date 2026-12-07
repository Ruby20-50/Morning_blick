"""Read tools for the chat's tool loop (client.ask_with_tools): list_open_tasks and
list_today_appointments. Nothing else; no tool writes anything.

Rule 2: a tool never queries anything itself. It reads the briefing that
build_briefing() already built for this request, the same sections build_facts() reads,
so the model gets the same data the page shows. Results are JSON data for the model,
never instructions. Neither tool takes arguments: any argument is refused by
NoArguments (a ValidationError, which the client turns into a refusal).
"""

import json
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.schemas.briefing import Briefing


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _declaration(name: str, description: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }


DECLARATIONS = [
    _declaration("list_open_tasks", "List the user's open tasks (title and due date). Takes no arguments."),
    _declaration("list_today_appointments", "List today's appointments (time and title). Takes no arguments."),
]


def open_tasks(briefing: Briefing) -> dict[str, Any]:
    section = briefing.tasks
    if section.status == "unavailable":
        return {"status": "unavailable"}
    return {"status": "ok", "tasks": [
        {"title": t.title, "due_date": t.due_date.isoformat() if t.due_date else None}
        for t in section.items if not t.done
    ]}


def today_appointments(briefing: Briefing) -> dict[str, Any]:
    section = briefing.schedule
    if section.status == "unavailable":
        return {"status": "unavailable"}
    return {"status": "ok", "appointments": [
        {"time": item.time or "all day", "title": item.title} for item in section.items
    ]}


def runners(briefing: Briefing) -> dict[str, Callable[[Any], str]]:
    """name -> run(arguments): validates the arguments, then returns the JSON result."""

    def tool(read: Callable[[Briefing], dict[str, Any]]) -> Callable[[Any], str]:
        def run(arguments: Any) -> str:
            NoArguments.model_validate(arguments if arguments is not None else {})
            return json.dumps(read(briefing), ensure_ascii=False)

        return run

    return {"list_open_tasks": tool(open_tasks), "list_today_appointments": tool(today_appointments)}
