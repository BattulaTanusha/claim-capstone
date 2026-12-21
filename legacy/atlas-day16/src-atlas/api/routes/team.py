"""Authenticated SSE routes for supervisor team workflows and approvals."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Path, Request, status
from fastapi.responses import StreamingResponse
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import BaseModel, Field, model_validator

from atlas.agent.tools import build_tools
from atlas.agents.team import TeamState, build_team, initial_team_state
from atlas.api.chat_auth import authenticate_chat_request
from atlas.api.routes.agent import _event, _interrupt_values
from atlas.rag.store import Store

router = APIRouter(tags=["team"])
logger = logging.getLogger(__name__)
_THREAD_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class TeamStartIn(BaseModel):
    goal: str = Field(min_length=3, max_length=500)
    thread_id: str | None = Field(default=None, pattern=_THREAD_ID_PATTERN)


class TeamResumeIn(BaseModel):
    decision: Literal["approve", "edit_and_approve", "reject"]
    draft: str | None = Field(default=None, min_length=10, max_length=800)
    reason: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def require_edit_draft(self) -> "TeamResumeIn":
        if self.decision == "edit_and_approve" and self.draft is None:
            raise ValueError("An edited draft is required for edit-and-approve.")
        return self


def _client_thread_id(value: str) -> str:
    if not value or len(value) > 64 or not value.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid thread ID")
    return value


def _thread_config(
    request: Request, principal: object, client_thread_id: str
) -> tuple[RunnableConfig, str]:
    user_id = getattr(principal, "user_id", None)
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "A valid bearer token is required")
    internal_thread_id = f"team:{user_id}:{client_thread_id}"
    budget = request.app.state.agent_budget
    config: RunnableConfig = {
        "configurable": {
            "thread_id": internal_thread_id,
            "client_thread_id": client_thread_id,
        },
        "recursion_limit": 3 * budget.max_steps + 8,
    }
    return config, internal_thread_id


async def _build_request_graph(
    request: Request, principal: object
) -> CompiledStateGraph[TeamState, Any, TeamState, TeamState]:
    llm = request.app.state.team_llm
    saver = request.app.state.agent_saver
    if llm is None or saver is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The team model or checkpoint store is not configured",
        )

    store: Store | None = request.app.state.rag_store
    if store is None:
        try:
            store = await asyncio.to_thread(Store)
            request.app.state.rag_store = store
        except Exception as error:
            logger.exception("Could not initialize team retrieval store")
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "The retrieval service is unavailable",
            ) from error

    owner_scopes = getattr(principal, "owner_scopes", None)
    tools = build_tools(
        store,
        owner_scopes,
        request.app.state.rag_settings,
    )
    return build_team(
        llm,
        tools,
        request.app.state.agent_budget,
        checkpointer=saver,
        crm=request.app.state.team_crm,
    )


def _pending_approval(
    snapshot: object, client_thread_id: str
) -> dict[str, object] | None:
    if tuple(getattr(snapshot, "next", ())) != ("approval_gate",):
        return None
    values = getattr(snapshot, "values", {})
    pending = values.get("pending_write") if isinstance(values, dict) else None
    if (
        not isinstance(values, dict)
        or values.get("workflow_status") != "awaiting_approval"
        or values.get("approved") is not None
        or not isinstance(pending, dict)
        or pending.get("action_type") != "crm.create_note"
    ):
        return None

    for interruption in _interrupt_values(snapshot):
        if not isinstance(interruption, dict):
            continue
        payload = interruption
        if (
            payload.get("action_type") != "crm.create_note"
            or payload.get("thread_id") != client_thread_id
            or payload.get("ticket_id") != pending.get("ticket_id")
            or payload.get("action_summary") != pending.get("action_summary")
            or payload.get("draft") != values.get("draft")
            or not isinstance(payload.get("supporting_evidence"), list)
        ):
            continue
        return payload
    return None


async def _team_events(
    graph: Any,
    inputs: object,
    config: RunnableConfig,
    client_thread_id: str,
    resumed: bool,
) -> AsyncGenerator[tuple[str, dict[str, object]], None]:
    yield "thread", {"thread_id": client_thread_id, "resumed": resumed}
    interrupt_emitted = False
    async for event in graph.astream(
        inputs,
        config,
        stream_mode="updates",
        version="v2",
        durability="sync",
    ):
        for node, update in event["data"].items():
            if node == "__interrupt__":
                pauses = update if isinstance(update, list) else [update]
                for pause in pauses:
                    value = getattr(pause, "value", pause)
                    if isinstance(value, dict):
                        payload = dict(value)
                        payload["thread_id"] = client_thread_id
                        yield "interrupt", {
                            "thread_id": client_thread_id,
                            "payload": payload,
                        }
                        interrupt_emitted = True
                continue

            update = update or {}
            yield "node", {"node": node, "keys": list(update)}
            for note in update.get("notes", []):
                if isinstance(note, dict):
                    yield "note", {
                        "by": note.get("by", "team"),
                        "text": note.get("text", ""),
                    }

    snapshot = await graph.aget_state(config)
    pending = _pending_approval(snapshot, client_thread_id)
    if pending is not None:
        if not interrupt_emitted:
            yield "interrupt", {
                "thread_id": client_thread_id,
                "payload": pending,
            }
        return

    if snapshot.next:
        yield "error", {"message": "The team stopped before reaching a decision."}
        return

    values = snapshot.values
    yield "stop", {
        "reason": values.get("stop_reason") or values.get("workflow_status", "final"),
        "answer": values.get("answer") or "",
        "tokens": values.get("tokens", 0),
        "hops": values.get("hops", 0),
        "agent_tokens": values.get("agent_tokens", {}),
        "agent_runs": values.get("agent_runs", {}),
        "status": values.get("workflow_status", "complete"),
    }


async def _stream_response(
    request: Request,
    graph: Any,
    config: RunnableConfig,
    internal_thread_id: str,
    client_thread_id: str,
    inputs: object,
    resumed: bool,
) -> StreamingResponse:
    active_key = f"team:{internal_thread_id}"
    active_runs = request.app.state.agent_active_runs
    active_lock = request.app.state.agent_active_runs_lock
    queue: asyncio.Queue[tuple[str, dict[str, object]] | None] = asyncio.Queue()

    async def produce() -> None:
        try:
            async for name, payload in _team_events(
                graph, inputs, config, client_thread_id, resumed
            ):
                await queue.put((name, payload))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Team workflow failed while streaming")
            await queue.put(("error", {
                "message": "The team workflow could not be completed.",
            }))
        finally:
            await queue.put(None)

    async with active_lock:
        if active_key in active_runs:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "The team workflow is already running",
            )
        try:
            snapshot = await graph.aget_state(config)
        except Exception as error:
            logger.exception("Could not verify team checkpoint state")
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "The team checkpoint store is unavailable",
            ) from error
        if resumed:
            if not snapshot.values:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND,
                    "Team thread was not found",
                )
            if _pending_approval(snapshot, client_thread_id) is None:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "No approval is pending",
                )
        elif snapshot.values:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Team thread already exists; choose a new thread ID",
            )
        task = asyncio.create_task(produce())
        active_runs[active_key] = task

    async def events() -> AsyncGenerator[str, None]:
        disconnected = False
        try:
            while True:
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        disconnected = True
                        task.cancel()
                        break
                    continue
                if frame is None:
                    break
                name, payload = frame
                yield _event(name, payload)

            try:
                await task
            except asyncio.CancelledError:
                if not disconnected:
                    raise
                logger.info("Team stream disconnected; checkpoints are retained")
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                logger.info("Team stream cancelled; checkpoints are retained")
            raise
        finally:
            async with active_lock:
                if active_runs.get(active_key) is task:
                    active_runs.pop(active_key, None)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/team/stream",
    response_class=StreamingResponse,
    responses={
        200: {"description": "Team SSE stream, ending at approval or completion"},
        401: {"description": "A valid bearer token is required"},
        409: {"description": "The requested team thread already exists"},
        503: {"description": "The team model or retrieval service is unavailable"},
    },
)
async def start_team(body: TeamStartIn, request: Request) -> StreamingResponse:
    principal = authenticate_chat_request(request)
    client_thread_id = _client_thread_id(body.thread_id or uuid4().hex)
    config, internal_thread_id = _thread_config(
        request, principal, client_thread_id
    )
    graph = await _build_request_graph(request, principal)
    return await _stream_response(
        request,
        graph,
        config,
        internal_thread_id,
        client_thread_id,
        initial_team_state(body.goal),
        False,
    )


@router.get(
    "/team/{thread_id}/pending",
    responses={
        200: {"description": "The authenticated user's pending approval"},
        401: {"description": "A valid bearer token is required"},
        404: {"description": "Team thread was not found"},
        409: {"description": "No approval is currently pending"},
    },
)
async def get_pending_approval(
    request: Request,
    thread_id: str = Path(pattern=_THREAD_ID_PATTERN),
) -> dict[str, object]:
    principal = authenticate_chat_request(request)
    client_thread_id = _client_thread_id(thread_id)
    config, internal_thread_id = _thread_config(
        request, principal, client_thread_id
    )
    graph = await _build_request_graph(request, principal)
    active_key = f"team:{internal_thread_id}"
    async with request.app.state.agent_active_runs_lock:
        if active_key in request.app.state.agent_active_runs:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "The team workflow is currently running",
            )
    try:
        snapshot = await graph.aget_state(config)
    except Exception as error:
        logger.exception("Could not load team checkpoint state")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The team checkpoint store is unavailable",
        ) from error
    if not snapshot.values:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Team thread was not found")
    pending = _pending_approval(snapshot, client_thread_id)
    if pending is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No approval is pending")
    return {
        "thread_id": client_thread_id,
        "status": "awaiting_approval",
        "payload": pending,
    }


@router.get(
    "/team/{thread_id}/status",
    responses={
        200: {"description": "The authenticated user's workflow status"},
        401: {"description": "A valid bearer token is required"},
        404: {"description": "Team thread was not found"},
    },
)
async def get_team_status(
    request: Request,
    thread_id: str = Path(pattern=_THREAD_ID_PATTERN),
) -> dict[str, object]:
    principal = authenticate_chat_request(request)
    client_thread_id = _client_thread_id(thread_id)
    config, internal_thread_id = _thread_config(
        request, principal, client_thread_id
    )
    graph = await _build_request_graph(request, principal)
    active_key = f"team:{internal_thread_id}"
    async with request.app.state.agent_active_runs_lock:
        if active_key in request.app.state.agent_active_runs:
            return {
                "thread_id": client_thread_id,
                "status": "running",
            }
        try:
            snapshot = await graph.aget_state(config)
        except Exception as error:
            logger.exception("Could not load team checkpoint status")
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "The team checkpoint store is unavailable",
            ) from error

    values = snapshot.values
    if not values:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Team thread was not found")

    workflow_status = values.get("workflow_status")
    stop_reason = values.get("stop_reason")
    pending = _pending_approval(snapshot, client_thread_id)
    if pending is not None:
        status_value = "awaiting_approval"
    elif workflow_status == "rejected":
        status_value = "rejected"
    elif workflow_status == "written":
        status_value = "completed"
    elif workflow_status == "failed" or stop_reason in {
        "llm_error",
        "draft_missing",
    }:
        status_value = "failed"
    elif not snapshot.next:
        status_value = "completed"
    else:
        status_value = "interrupted"

    return {
        "thread_id": client_thread_id,
        "status": status_value,
        "notes": values.get("notes", []),
        "answer": values.get("answer"),
        "stop_reason": stop_reason,
        "rejection_reason": values.get("rejection_reason"),
        "hops": values.get("hops", 0),
        "tokens": values.get("tokens", 0),
    }


@router.post(
    "/team/{thread_id}/resume",
    response_class=StreamingResponse,
    responses={
        200: {"description": "Resumed team SSE stream"},
        401: {"description": "A valid bearer token is required"},
        404: {"description": "Team thread was not found"},
        409: {"description": "No approval is pending or the thread is running"},
    },
)
async def resume_team(
    body: TeamResumeIn,
    request: Request,
    thread_id: str = Path(pattern=_THREAD_ID_PATTERN),
) -> StreamingResponse:
    principal = authenticate_chat_request(request)
    client_thread_id = _client_thread_id(thread_id)
    config, internal_thread_id = _thread_config(
        request, principal, client_thread_id
    )
    graph = await _build_request_graph(request, principal)
    decision = body.model_dump(exclude_none=True)
    return await _stream_response(
        request,
        graph,
        config,
        internal_thread_id,
        client_thread_id,
        Command(resume=decision),
        True,
    )
