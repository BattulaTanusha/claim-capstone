"""Supervisor-led Atlas agent team built on the existing bounded agent loop."""

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from operator import add
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field, ValidationError

from atlas.agent.loop import Budget, ChatAgent, run_agent
from atlas.agent.tools import Tool
from atlas.agent.types import Reply
from atlas.agents.crm import FakeCRM

logger = logging.getLogger(__name__)
SPECIALISTS = ("researcher", "resolver", "writer")
TeamRole = Literal["researcher", "resolver", "writer", "FINISH"]


def add_counts(
    current: dict[str, int] | None, update: dict[str, int] | None
) -> dict[str, int]:
    """Reducer for additive per-agent usage and execution counts."""
    totals = dict(current or {})
    for key, value in (update or {}).items():
        totals[key] = totals.get(key, 0) + value
    return totals


class TeamNote(TypedDict):
    by: str
    text: str


class TeamState(TypedDict):
    goal: str
    ticket_id: str
    notes: Annotated[list[TeamNote], add]
    next: str | None
    hops: int
    pending_write: dict[str, object] | None
    approved: bool | None
    draft: str | None
    rejection_reason: str | None
    workflow_status: str
    write_result: dict[str, object] | None
    stop_reason: str | None
    tokens: int
    seconds: float
    agent_tokens: Annotated[dict[str, int], add_counts]
    agent_runs: Annotated[dict[str, int], add_counts]
    answer: str | None


class DraftNoteArgs(BaseModel):
    """Prepare a customer-facing ticket note without sending it."""

    ticket_id: str = Field(pattern=r"(?i)^T-\d{3,6}$")
    text: str = Field(min_length=10, max_length=800)


class TeamRoute(BaseModel):
    next: TeamRole
    why: str = ""


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "edit_and_approve", "reject"]
    draft: str | None = None
    reason: str | None = Field(default=None, max_length=200)


class _RouteArgs(BaseModel):
    """Choose the next specialist or finish the team task."""

    next: TeamRole
    why: str = ""


TOOLS_BY_ROLE: dict[str, tuple[str, ...]] = {
    "researcher": ("search_kb", "lookup_ticket"),
    "resolver": ("lookup_ticket", "calculator"),
    "writer": ("draft_note",),
}

ROLE_PROMPTS: dict[str, str] = {
    "researcher": (
        "You are the Researcher on an IT help-desk team. Use lookup_ticket first "
        "when a ticket ID is supplied, then search the KB using the ticket's "
        "actual issue details. Report concise, factual findings and cite KB "
        "results with their [n] markers. You cannot write to tickets."
    ),
    "resolver": (
        "You are the Resolver on an IT help-desk team. Analyse the research "
        "notes, verify ticket details with lookup_ticket when useful, and use "
        "calculator for arithmetic. Return a concise, structured recommendation "
        "with the resolution and any calculation or uncertainty. You cannot write."
    ),
    "writer": (
        "You are the Writer on an IT help-desk team. Read the goal and all "
        "Researcher and Resolver findings, then draft a concise, friendly, "
        "customer-facing response grounded only in those findings. You must "
        "call draft_note exactly once with JSON arguments containing ticket_id "
        "and text. Copy the exact canonical ticket ID from the task, including "
        "its T- prefix; do not omit, alter, or substitute it. The text must be "
        "between 10 and 800 characters. Do not finish with a text-only answer "
        "instead of calling the tool. The tool only prepares text; never claim "
        "it was sent."
    ),
}

SUPERVISOR_SYSTEM = (
    "You are the Atlas help-desk team supervisor. Read the user's goal and the "
    "team's concise notes, then call route_team exactly once. Choose one "
    "specialist that has useful remaining work, or FINISH when the task is "
    "complete or the notes are sufficient. Usual order: researcher, resolver, "
    "writer. Do not select a specialist that has already completed its task."
)

_ROUTE_TOOL: dict[str, object] = {
    "type": "function",
    "function": {
        "name": "route_team",
        "description": (_RouteArgs.__doc__ or "").strip(),
        "parameters": _RouteArgs.model_json_schema(),
    },
}


def initial_team_state(goal: str, ticket_id: str | None = None) -> TeamState:
    """Create a JSON-serializable initial team state."""
    found = re.search(r"(?i)\b(?:T-|ticket\s+#?)(\d{3,6})\b", goal)
    return {
        "goal": goal,
        "ticket_id": ticket_id
        or (f"T-{found.group(1)}" if found else ""),
        "notes": [],
        "next": None,
        "hops": 0,
        "pending_write": None,
        "approved": None,
        "draft": None,
        "rejection_reason": None,
        "workflow_status": "running",
        "write_result": None,
        "stop_reason": None,
        "tokens": 0,
        "seconds": 0.0,
        "agent_tokens": {},
        "agent_runs": {},
        "answer": None,
    }


def notes_text(state: TeamState) -> str:
    return "\n".join(
        f"- {note['by']}: {note['text'][:600]}" for note in state["notes"][-8:]
    ) or "(none yet)"


def parse_route(reply: Reply) -> TeamRoute:
    """Validate structured router output and safely finish on malformed output."""
    for call in reply.calls:
        if call.name == "route_team":
            try:
                return TeamRoute.model_validate_json(call.raw_args)
            except (ValidationError, ValueError):
                return TeamRoute(next="FINISH", why="invalid supervisor route")
    if reply.text:
        try:
            return TeamRoute.model_validate_json(reply.text)
        except (ValidationError, ValueError):
            pass
    return TeamRoute(next="FINISH", why="missing or invalid supervisor route")


def role_tools(role: str, base_tools: dict[str, Tool]) -> dict[str, Tool]:
    """Return only the tools explicitly permitted for a specialist."""
    if role not in TOOLS_BY_ROLE:
        raise ValueError(f"Unknown specialist role: {role}")
    if role == "writer":
        return {
            "draft_note": Tool(
                "draft_note",
                DraftNoteArgs,
                _draft_note,
            )
        }
    return {
        name: base_tools[name]
        for name in TOOLS_BY_ROLE[role]
        if name in base_tools
    }


async def _draft_note(args: BaseModel) -> str:
    parsed = DraftNoteArgs.model_validate(args)
    return f"Draft prepared for {parsed.ticket_id}; it has not been sent."


async def _write_note(
    state: TeamState, config: RunnableConfig, crm: FakeCRM
) -> dict[str, object]:
    pending = state["pending_write"]
    if state["approved"] is not True:
        raise PermissionError("A CRM note cannot be written without approval.")
    if pending is None:
        raise ValueError("An approved pending write is required.")
    if pending.get("action_type") != "crm.create_note":
        raise ValueError("The pending action is not a CRM note.")

    ticket_id = pending.get("ticket_id")
    draft = state["draft"]
    configurable = config.get("configurable")
    thread_id = (
        configurable.get("thread_id")
        if isinstance(configurable, dict)
        else None
    )
    if not isinstance(ticket_id, str) or not isinstance(draft, str) or not draft:
        raise ValueError("The approved ticket and draft must be present.")
    if not isinstance(thread_id, str) or not thread_id:
        raise ValueError("The workflow thread ID is required for idempotency.")

    key = f"{thread_id}:crm.create_note:{ticket_id}"
    result = await asyncio.to_thread(
        crm.create_note,
        ticket_id,
        draft,
        key,
    )
    return {
        "pending_write": None,
        "workflow_status": "written",
        "write_result": result,
    }


def build_team(
    llm: ChatAgent,
    tools: dict[str, Tool],
    budget: Budget = Budget(),
    *,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    crm: FakeCRM | None = None,
) -> CompiledStateGraph[TeamState, Any, TeamState, TeamState]:
    """Build the supervisor graph using existing agent tools and budget limits."""
    crm_adapter = crm if crm is not None else FakeCRM()

    async def supervisor(state: TeamState) -> Command[Any]:
        if state["stop_reason"]:
            return Command(update={"next": "FINISH"}, goto="halt")
        if state["workflow_status"] in ("written", "rejected"):
            return Command(update={"next": "FINISH"}, goto="halt")
        if state["hops"] >= budget.max_steps:
            return Command(
                update={"stop_reason": "max_hops", "next": "FINISH"},
                goto="halt",
            )
        if state["tokens"] >= budget.max_tokens:
            return Command(
                update={"stop_reason": "max_tokens", "next": "FINISH"},
                goto="halt",
            )
        if state["seconds"] >= budget.max_seconds:
            return Command(
                update={"stop_reason": "max_seconds", "next": "FINISH"},
                goto="halt",
            )
        if state["pending_write"] is not None:
            return Command(
                update={
                    "next": "approval_gate",
                    "hops": state["hops"] + 1,
                },
                goto="approval_gate",
            )

        messages: list[dict[str, object]] = [
            {"role": "system", "content": SUPERVISOR_SYSTEM},
            {
                "role": "user",
                "content": (
                    f"Goal: {state['goal']}\nTicket: {state['ticket_id'] or '(none)'}"
                    f"\nCompleted specialists: "
                    f"{', '.join(state['agent_runs']) or '(none)'}"
                    f"\nNotes:\n{notes_text(state)}"
                ),
            },
        ]
        started = time.perf_counter()
        try:
            reply = await llm.chat(messages, [_ROUTE_TOOL])
        except Exception:
            elapsed = time.perf_counter() - started
            return Command(
                update={
                    "seconds": state["seconds"] + elapsed,
                    "stop_reason": "llm_error",
                    "next": "FINISH",
                    "hops": state["hops"] + 1,
                },
                goto="halt",
            )

        route = parse_route(reply)
        elapsed = time.perf_counter() - started
        update = {
            "next": route.next,
            "hops": state["hops"] + 1,
            "tokens": state["tokens"] + reply.tokens,
            "seconds": state["seconds"] + elapsed,
            "agent_tokens": {"supervisor": reply.tokens},
        }
        destination = "halt" if route.next == "FINISH" else route.next
        return Command(update=update, goto=destination)

    def specialist_node(
        role: str,
    ) -> Callable[[TeamState], Awaitable[dict[str, object]]]:
        async def run_specialist(state: TeamState) -> dict[str, object]:
            started = time.perf_counter()
            remaining_tokens = budget.max_tokens - state["tokens"]
            remaining_seconds = budget.max_seconds - state["seconds"]
            if remaining_tokens <= 0:
                return {"stop_reason": "max_tokens"}
            if remaining_seconds <= 0:
                return {"stop_reason": "max_seconds"}

            specialist_budget = Budget(
                max_steps=budget.max_steps,
                max_tokens=remaining_tokens,
                max_seconds=remaining_seconds,
                max_repeats=budget.max_repeats,
                max_tool_failures=budget.max_tool_failures,
                tool_timeout=budget.tool_timeout,
                retries=budget.retries,
            )
            task = (
                f"Goal: {state['goal']}\nTicket: {state['ticket_id'] or '(none)'}"
                f"\nTeam findings so far:\n{notes_text(state)}"
            )
            run = await run_agent(
                task,
                llm,
                role_tools(role, tools),
                specialist_budget,
                system=ROLE_PROMPTS[role],
            )
            elapsed = time.perf_counter() - started
            update: dict[str, object] = {
                "tokens": state["tokens"] + run.tokens,
                "seconds": state["seconds"] + elapsed,
                "agent_tokens": {role: run.tokens},
                "agent_runs": {role: 1},
            }
            if run.stop_reason not in (None, "final"):
                update["stop_reason"] = run.stop_reason

            if role == "writer":
                draft: str | None = None
                draft_steps = [
                    step for step in run.steps if step.tool == "draft_note"
                ]
                parse_failures = 0
                ticket_mismatches = 0
                for step in draft_steps:
                    if step.ok:
                        try:
                            parsed = DraftNoteArgs.model_validate_json(step.args)
                        except (TypeError, ValueError, ValidationError):
                            parse_failures += 1
                            continue
                        if (
                            parsed.ticket_id.casefold()
                            != state["ticket_id"].casefold()
                        ):
                            ticket_mismatches += 1
                            continue
                        draft = parsed.text
                update["draft"] = draft
                if draft:
                    update["pending_write"] = {
                        "action_type": "crm.create_note",
                        "ticket_id": state["ticket_id"],
                        "action_summary": (
                            f"Add a customer note to ticket {state['ticket_id']}"
                        ),
                    }
                    update["workflow_status"] = "awaiting_approval"
                    update["notes"] = [
                        {"by": role, "text": f"Draft prepared: {draft[:500]}"}
                    ]
                else:
                    validation_rejections = sum(
                        not step.ok
                        and step.observation.startswith("Bad arguments:")
                        for step in draft_steps
                    )
                    validation_fields: set[str] = set()
                    for step in draft_steps:
                        if not step.ok and step.observation.startswith(
                            "Bad arguments:"
                        ):
                            try:
                                DraftNoteArgs.model_validate_json(step.args)
                            except ValidationError as error:
                                validation_fields.update(
                                    str(location)
                                    for item in error.errors()
                                    for location in item["loc"]
                                )
                            except (TypeError, ValueError):
                                pass
                    if not draft_steps:
                        diagnostic = "draft_tool_not_called"
                    elif ticket_mismatches:
                        diagnostic = "draft_ticket_mismatch"
                    elif validation_rejections:
                        diagnostic = "draft_tool_arguments_rejected"
                    elif parse_failures:
                        diagnostic = "draft_tool_arguments_unreadable"
                    else:
                        diagnostic = "draft_tool_execution_failed"
                    logger.warning(
                        "Writer draft preparation failed diagnostic=%s "
                        "ticket_id_present=%s draft_tool_calls=%d "
                        "successful_tool_calls=%d failed_tool_calls=%d "
                        "validation_rejections=%d argument_parse_failures=%d "
                        "validation_fields=%s ticket_mismatches=%d "
                        "model_stop_reason=%s",
                        diagnostic,
                        bool(state["ticket_id"]),
                        len(draft_steps),
                        sum(step.ok for step in draft_steps),
                        sum(not step.ok for step in draft_steps),
                        validation_rejections,
                        parse_failures,
                        ",".join(sorted(validation_fields)) or "none",
                        ticket_mismatches,
                        run.stop_reason,
                    )
                    update["stop_reason"] = "draft_missing"
                    update["workflow_status"] = "failed"
                    update["notes"] = [
                        {
                            "by": role,
                            "text": f"Draft preparation failed ({diagnostic}).",
                        }
                    ]
            else:
                update["notes"] = [
                    {"by": role, "text": (run.answer or "")[:600]}
                ]
            return update

        return run_specialist

    async def researcher_node(state: TeamState) -> dict[str, object]:
        return await specialist_node("researcher")(state)

    async def resolver_node(state: TeamState) -> dict[str, object]:
        return await specialist_node("resolver")(state)

    async def writer_node(state: TeamState) -> dict[str, object]:
        return await specialist_node("writer")(state)

    async def approval_gate(
        state: TeamState, config: RunnableConfig
    ) -> Command[Any]:
        if checkpointer is None:
            raise RuntimeError(
                "A checkpointer is required for human approval interrupts."
            )
        pending = state["pending_write"]
        if pending is None:
            return Command(
                update={
                    "approved": False,
                    "workflow_status": "rejected",
                    "stop_reason": "rejected: no pending action",
                    "rejection_reason": "No pending action",
                },
                goto="halt",
            )
        configurable = config.get("configurable")
        thread_id = (
            configurable.get("thread_id")
            if isinstance(configurable, dict)
            else None
        )
        client_thread_id = (
            configurable.get("client_thread_id")
            if isinstance(configurable, dict)
            else None
        )
        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError("The workflow thread ID is required for approval.")

        payload = {
            "action_type": pending["action_type"],
            "ticket_id": pending["ticket_id"],
            "action_summary": pending["action_summary"],
            "draft": state["draft"],
            "supporting_evidence": state["notes"][:-1],
            "thread_id": (
                client_thread_id
                if isinstance(client_thread_id, str) and client_thread_id
                else thread_id
            ),
        }
        decision_value = interrupt(payload)
        try:
            decision = ApprovalDecision.model_validate(decision_value)
        except ValidationError:
            reason = "Invalid approval decision"
            return Command(
                update={
                    "approved": False,
                    "workflow_status": "rejected",
                    "stop_reason": f"rejected: {reason}",
                    "rejection_reason": reason,
                },
                goto="halt",
            )

        if decision.decision == "reject":
            reason = (decision.reason or "No reason provided").strip()
            return Command(
                update={
                    "approved": False,
                    "workflow_status": "rejected",
                    "stop_reason": f"rejected: {reason}",
                    "rejection_reason": reason,
                },
                goto="halt",
            )

        if decision.decision == "edit_and_approve" and decision.draft is None:
            reason = "Edited approval requires a draft"
            return Command(
                update={
                    "approved": False,
                    "workflow_status": "rejected",
                    "stop_reason": f"rejected: {reason}",
                    "rejection_reason": reason,
                },
                goto="halt",
            )
        approved_draft = (
            decision.draft
            if decision.draft is not None
            else state["draft"]
        )
        if approved_draft is None:
            reason = "The approved draft is missing"
            return Command(
                update={
                    "approved": False,
                    "workflow_status": "rejected",
                    "stop_reason": f"rejected: {reason}",
                    "rejection_reason": reason,
                },
                goto="halt",
            )
        try:
            DraftNoteArgs(ticket_id=str(pending["ticket_id"]), text=approved_draft)
        except (ValidationError, TypeError):
            reason = "The approved draft is invalid"
            return Command(
                update={
                    "approved": False,
                    "workflow_status": "rejected",
                    "stop_reason": f"rejected: {reason}",
                    "rejection_reason": reason,
                },
                goto="halt",
            )
        return Command(
            update={
                "approved": True,
                "draft": approved_draft,
                "workflow_status": "approved",
            },
            goto="write_node",
        )

    async def write_node(
        state: TeamState, config: RunnableConfig
    ) -> dict[str, object]:
        return await _write_note(state, config, crm_adapter)

    async def halt(state: TeamState) -> dict[str, object]:
        if state["workflow_status"] == "rejected":
            reason = state["rejection_reason"] or "No reason provided"
            answer = f"Nothing was written (rejected: {reason})."
        elif state["workflow_status"] == "written":
            answer = f"Note added to {state['ticket_id']}: {state['draft']}"
        elif state["stop_reason"] == "max_hops":
            answer = "The team reached its supervisor hop limit."
        elif state["stop_reason"] == "max_tokens":
            answer = "The team reached its token limit."
        elif state["stop_reason"] == "max_seconds":
            answer = "The team reached its time limit."
        elif state["stop_reason"] == "llm_error":
            answer = "The supervisor model service is unavailable."
        elif state["stop_reason"] == "draft_missing":
            answer = "The Writer could not prepare a valid customer note."
        else:
            answer = state["draft"] or (
                state["notes"][-1]["text"] if state["notes"] else "Nothing to do."
            )
        return {"answer": answer}

    builder = StateGraph(TeamState)
    builder.add_node(
        "supervisor",
        supervisor,
        destinations=(*SPECIALISTS, "approval_gate", "halt"),
    )
    builder.add_node("researcher", researcher_node)
    builder.add_node("resolver", resolver_node)
    builder.add_node("writer", writer_node)
    for role in SPECIALISTS:
        builder.add_edge(role, "supervisor")
    builder.add_node(
        "approval_gate",
        approval_gate,
        destinations=("write_node", "halt"),
    )
    builder.add_node("write_node", write_node)
    builder.add_edge("write_node", "supervisor")
    builder.add_node("halt", halt)
    builder.add_edge(START, "supervisor")
    builder.add_edge("halt", END)
    return builder.compile(checkpointer=checkpointer)


def team_config(
    thread_id: str | None = None, budget: Budget = Budget()
) -> dict[str, object]:
    return {
        "configurable": {"thread_id": thread_id or uuid.uuid4().hex},
        "recursion_limit": 3 * budget.max_steps + 4,
    }
