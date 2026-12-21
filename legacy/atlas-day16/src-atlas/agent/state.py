"""JSON-serializable state for the LangGraph agent."""

import operator
from typing import Annotated, TypedDict

from atlas.agent.loop import SYSTEM


class AgentState(TypedDict):
    goal: str
    messages: Annotated[list[dict[str, object]], operator.add]
    steps: Annotated[list[dict[str, object]], operator.add]
    model_calls: int
    tokens: int
    seconds: float
    failures: int
    failed_ticket_lookups: Annotated[list[str], operator.add]
    answer: str | None
    stop_reason: str | None


def initial_state(goal: str, system: str = SYSTEM) -> AgentState:
    return {
        "goal": goal,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": goal},
        ],
        "steps": [],
        "model_calls": 0,
        "tokens": 0,
        "seconds": 0.0,
        "failures": 0,
        "failed_ticket_lookups": [],
        "answer": None,
        "stop_reason": None,
    }