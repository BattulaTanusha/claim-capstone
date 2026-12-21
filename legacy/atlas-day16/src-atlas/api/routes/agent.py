"""Authenticated SSE endpoint for bounded Atlas agent runs."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any, TypeGuard
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from atlas.agent.loop import ChatAgent, OpenAILLM
from atlas.agent.state import AgentState, initial_state
from atlas.agent.tools import build_tools
from atlas.api.chat_auth import authenticate_chat_request
from atlas.rag.store import Store

router = APIRouter(tags=["agent"])
logger = logging.getLogger(__name__)


class AgentStreamIn(BaseModel):
    goal: str | None = Field(default=None, min_length=3, max_length=500)
    thread_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_validator(mode="after")
    def require_goal_or_thread(self) -> "AgentStreamIn":
        if self.goal is None and self.thread_id is None:
            raise ValueError("A goal is required to start an agent run.")
        return self


class AgentCancelIn(BaseModel):
    thread_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


def _event(name: str, payload: dict[str, object]) -> str:
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _is_chat_agent(value: object) -> TypeGuard[ChatAgent]:
    return callable(getattr(value, "chat", None))


def resolve_agent_llm(configured_llm: object | None) -> ChatAgent | None:
    if configured_llm is None:
        return None
    if _is_chat_agent(configured_llm):
        return configured_llm
    client = getattr(configured_llm, "client", None)
    model = getattr(configured_llm, "model", None)
    if client is None or not isinstance(model, str) or not model:
        return None
    return OpenAILLM(client, model)


_SENSITIVE_KEY = re.compile(r"password|token|secret|credential|api[_-]?key|authorization", re.I)
_SENSITIVE_VALUE = re.compile(
    r"(?i)\b(password|token|secret|api[_ -]?key|authorization)\b(\s*[:=]\s*)([^\s,;]+)"
)


def _redact(value: object) -> object:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _SENSITIVE_KEY.search(str(key)) else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _SENSITIVE_VALUE.sub(r"\1\2[REDACTED]", value)
    return value


def _safe_args(raw: object) -> object:
    try:
        decoded = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        decoded = str(raw)[:500]
    return _redact(decoded)


def _interrupt_values(snapshot: object) -> list[object]:
    values = []
    for task in getattr(snapshot, "tasks", ()):
        for interruption in getattr(task, "interrupts", ()):
            values.append(getattr(interruption, "value", {}))
    return values


async def _trace_graph(
    graph: Any,
    inputs: AgentState | None,
    config: Any,
    context: Any,
    client_thread_id: str,
    resumed: bool,
    step_offset: int,
) -> AsyncIterator[tuple[str, dict[str, object]]]:
    yield "thread", {"thread_id": client_thread_id, "resumed": resumed}
    emitted_steps = step_offset
    async for event in graph.astream(
        inputs,
        config,
        context=context,
        stream_mode="updates",
        version="v2",
        durability="sync",
    ):
        for node, update in event["data"].items():
            if node == "__interrupt__":
                pauses = update if isinstance(update, list) else [update]
                for pause in pauses:
                    payload = getattr(pause, "value", pause)
                    yield "interrupt", {
                        "thread_id": client_thread_id,
                        "payload": payload if isinstance(payload, dict) else {},
                    }
                continue

            update = update or {}
            yield "node", {"node": node, "keys": list(update)}
            if node == "agent":
                messages = update.get("messages", [])
                if messages:
                    calls = messages[-1].get("tool_calls") or []
                    for tool_call in calls:
                        name = tool_call.get("function", {}).get("name", "tool")
                        yield "thought", {
                            "n": update.get("model_calls", 0),
                            "text": f"Using {str(name).replace('_', ' ')} to gather the requested information.",
                        }
            for step in update.get("steps", []):
                emitted_steps += 1
                yield "step", {
                    "n": emitted_steps,
                    "tool": step["tool"],
                    "args": _safe_args(step.get("args", "")),
                    "ok": bool(step["ok"]),
                    "observation": str(_redact(step["observation"])),
                    "ms": step["ms"],
                    "tokens": step["tokens"],
                }
            if "answer" in update and update["answer"] is not None:
                yield "answer", {"text": str(_redact(update["answer"]))}

    snapshot = await graph.aget_state(config)
    pauses = _interrupt_values(snapshot)
    if pauses:
        for payload in pauses:
            yield "interrupt", {
                "thread_id": client_thread_id,
                "payload": payload if isinstance(payload, dict) else {},
            }
        return
    if snapshot.next:
        return

    values = snapshot.values
    yield "stop", {
        "reason": values.get("stop_reason") or "final",
        "steps": len(values.get("steps", [])),
        "tokens": values.get("tokens", 0),
    }


@router.post(
    "/agent/stream",
    response_class=StreamingResponse,
    responses={
        200: {"description": "Server-Sent Events: thread, thought, node, step, answer, interrupt, and stop"},
        401: {"description": "A valid bearer token is required"},
        503: {"description": "The agent or retrieval service is not configured"},
    },
)
async def stream_agent(body: AgentStreamIn, request: Request) -> StreamingResponse:
    principal = authenticate_chat_request(request)
    graph = request.app.state.agent_graph
    saver = request.app.state.agent_saver
    if graph is None or saver is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The agent model is not configured; set OPENAI_API_KEY",
        )

    resumed = body.goal is None
    client_thread_id = body.thread_id or uuid4().hex
    internal_thread_id = f"{principal.user_id}:{client_thread_id}"
    config = {
        "configurable": {"thread_id": internal_thread_id},
        "recursion_limit": 3 * request.app.state.agent_budget.max_steps + 4,
    }
    try:
        snapshot = await graph.aget_state(config)
    except Exception as error:
        logger.exception("Could not load agent checkpoint state")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The agent checkpoint store is unavailable",
        ) from error

    if resumed:
        if not snapshot.values:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Agent thread was not found")
        if not snapshot.next:
            raise HTTPException(status.HTTP_409_CONFLICT, "Agent thread is already complete")
        if _interrupt_values(snapshot):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This graph has no interrupt-resume handler",
            )
        inputs = None
        step_offset = len(snapshot.values.get("steps", []))
    else:
        if snapshot.values:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Agent thread already exists; resume it or choose a new thread ID",
            )
        inputs = initial_state(body.goal or "")
        step_offset = 0

    store: Store | None = request.app.state.rag_store
    if store is None:
        try:
            store = await asyncio.to_thread(Store)
            request.app.state.rag_store = store
        except Exception as error:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "The retrieval service is unavailable",
            ) from error
    tools = build_tools(store, principal.owner_scopes, request.app.state.rag_settings)
    context = {"tools": tools}

    queue: asyncio.Queue[tuple[str, dict[str, object]] | None] = asyncio.Queue()

    async def produce() -> None:
        try:
            async for name, payload in _trace_graph(
                graph,
                inputs,
                config,
                context,
                client_thread_id,
                resumed,
                step_offset,
            ):
                await queue.put((name, payload))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Agent graph failed while streaming")
            await queue.put(("failure", {}))
        finally:
            await queue.put(None)

    async with request.app.state.agent_active_runs_lock:
        if internal_thread_id in request.app.state.agent_active_runs:
            raise HTTPException(status.HTTP_409_CONFLICT, "Agent thread is already running")
        task = asyncio.create_task(produce())
        request.app.state.agent_active_runs[internal_thread_id] = task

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
                if name == "failure":
                    yield _event("answer", {
                        "text": "The agent could not complete this request. Please try again.",
                    })
                    yield _event("stop", {
                        "reason": "llm_error", "steps": step_offset, "tokens": 0,
                    })
                    continue
                yield _event(name, payload)
            try:
                await task
            except asyncio.CancelledError:
                if not disconnected:
                    raise
                logger.info("Agent stream disconnected; prior checkpoints are retained")
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                logger.info("Agent stream cancelled; prior checkpoints are retained")
            raise
        finally:
            async with request.app.state.agent_active_runs_lock:
                request.app.state.agent_active_runs.pop(internal_thread_id, None)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/agent/cancel", status_code=status.HTTP_202_ACCEPTED, tags=["agent"])
async def cancel_agent(body: AgentCancelIn, request: Request) -> dict[str, object]:
    principal = authenticate_chat_request(request)
    internal_thread_id = f"{principal.user_id}:{body.thread_id}"
    async with request.app.state.agent_active_runs_lock:
        task = request.app.state.agent_active_runs.get(internal_thread_id)
        if not isinstance(task, asyncio.Task):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Active agent thread not found")
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return {"thread_id": body.thread_id, "status": "cancelled", "resumable": True}