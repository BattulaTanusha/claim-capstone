"""LangGraph implementation of the existing bounded Atlas agent."""

import asyncio
import time
import uuid
from collections import Counter
from typing import Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from atlas.agent.loop import Budget, ChatAgent, _chat_with_retry
from atlas.agent.state import AgentState, initial_state
from atlas.agent.tools import Tool, dispatch
from atlas.agent.types import Call, Observation, Reply


class ThreadAlreadyExistsError(ValueError):
    """A new run cannot overwrite a thread with existing checkpoint state."""


class UnknownThreadError(LookupError):
    """The requested thread has no checkpoint to resume."""


class CompletedThreadError(ValueError):
    """A completed thread cannot be resumed or reused for another goal."""


class AgentContext(TypedDict, total=False):
    tools: dict[str, Tool]


def _assistant_message(reply: Reply) -> dict[str, object]:
    return {
        "role": "assistant",
        "content": reply.text,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.raw_args},
            }
            for call in reply.calls
        ],
    }


def _to_call(raw: dict[str, Any]) -> Call:
    return Call(
        raw["id"], raw["function"]["name"], raw["function"]["arguments"]
    )


def stop_reason(state: AgentState, budget: Budget) -> str | None:
    if state["model_calls"] >= budget.max_steps:
        return "max_steps"
    if state["tokens"] >= budget.max_tokens:
        return "max_tokens"
    if state["seconds"] >= budget.max_seconds:
        return "max_seconds"
    if state["failures"] >= budget.max_tool_failures:
        return "tool_failed"
    repeats = Counter(step["key"] for step in state["steps"])
    if max(repeats.values(), default=0) > budget.max_repeats + 1:
        return "repeated_call"
    return None


def _after_agent(state: AgentState) -> str:
    if state["stop_reason"] and state["stop_reason"] != "final":
        return "halt"
    if state["stop_reason"] == "final":
        return "done"
    return "tools" if state["messages"][-1].get("tool_calls") else "done"


def _after_tools(state: AgentState) -> str:
    return "halt" if state["stop_reason"] else "agent"


def _partial_answer(state: AgentState) -> str:
    reason = state["stop_reason"] or "llm_error"
    messages = {
        "max_steps": "I could not finish within the step limit.",
        "max_tokens": "I stopped to stay within the token limit.",
        "max_seconds": "I ran out of time.",
        "repeated_call": "I stopped after the same tool request repeated.",
        "tool_failed": "I stopped because several tool calls failed.",
        "llm_error": "The model service is unavailable. Please try again shortly.",
        "cancelled": "Stopped.",
    }
    found = [step["observation"].splitlines()[0] for step in state["steps"] if step["ok"]]
    summary = "\n" + "\n".join(f"- {item}" for item in found[-3:]) if found else ""
    return messages.get(reason, "The agent stopped before completing the request.") + summary


def build_graph(
    llm: ChatAgent,
    tools: dict[str, Tool],
    budget: Budget = Budget(),
    *,
    checkpointer: BaseCheckpointSaver | None = None,
):
    schemas = [tool.schema() for tool in tools.values()]

    async def agent_node(state: AgentState) -> dict[str, object]:
        reason = stop_reason(state, budget)
        if reason:
            return {"stop_reason": reason}

        started = time.perf_counter()
        remaining = budget.max_seconds - state["seconds"]
        try:
            async with asyncio.timeout(remaining):
                reply = await _chat_with_retry(
                    llm, state["messages"], schemas, budget.retries
                )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            return {
                "seconds": state["seconds"] + time.perf_counter() - started,
                "stop_reason": "max_seconds",
            }
        except Exception:
            return {
                "seconds": state["seconds"] + time.perf_counter() - started,
                "stop_reason": "llm_error",
            }

        update: dict[str, object] = {
            "messages": [_assistant_message(reply)],
            "model_calls": state["model_calls"] + 1,
            "tokens": state["tokens"] + reply.tokens,
            "seconds": state["seconds"] + time.perf_counter() - started,
        }
        if not reply.calls:
            update.update(answer=reply.text or "", stop_reason="final")
        return update

    async def tools_node(
        state: AgentState,
        runtime: Runtime[AgentContext],
    ) -> dict[str, object]:
        active_tools = (runtime.context or {}).get("tools", tools)
        started = time.perf_counter()
        messages: list[dict[str, object]] = []
        steps: list[dict[str, object]] = []
        failed_lookups: list[str] = []
        failed_keys = set(state["failed_ticket_lookups"])
        seen = Counter(step["key"] for step in state["steps"])
        failures = state["failures"]
        reason: str | None = None

        for raw_call in state["messages"][-1].get("tool_calls", []):
            call = _to_call(raw_call)
            seen[call.key] += 1
            if seen[call.key] > budget.max_repeats + 1:
                observation = Observation.fail("Stopped: repeated call.")
                reason = "repeated_call"
            elif seen[call.key] > budget.max_repeats:
                observation = Observation.fail(
                    "You already made this exact tool request. Try a different action or answer now."
                )
            elif call.name == "lookup_ticket" and call.key in failed_keys:
                observation = Observation.fail(
                    "This exact ticket lookup already failed. Do not retry it; "
                    "explain that the ticket could not be retrieved."
                )
            else:
                remaining = budget.max_seconds - state["seconds"] - (
                    time.perf_counter() - started
                )
                if remaining <= 0:
                    observation = Observation.fail(
                        "Agent time budget exceeded before this tool call."
                    )
                    reason = "max_seconds"
                else:
                    try:
                        async with asyncio.timeout(remaining):
                            observation = await dispatch(
                                call, active_tools, budget.tool_timeout
                            )
                    except asyncio.CancelledError:
                        raise
                    except TimeoutError:
                        observation = Observation.fail(
                            "Agent time budget exceeded during this tool call."
                        )
                        reason = "max_seconds"

            if call.name == "lookup_ticket" and not observation.ok:
                if call.key not in failed_keys:
                    failed_lookups.append(call.key)
                    failed_keys.add(call.key)
            failures = 0 if observation.ok else failures + 1
            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": observation.text[:1500],
            })
            steps.append({
                "n": state["model_calls"],
                "tool": call.name,
                "args": call.raw_args,
                "observation": observation.text,
                "ok": observation.ok,
                "ms": observation.ms,
                "tokens": state["tokens"],
                "key": call.key,
            })
            if reason == "repeated_call":
                continue

        elapsed = time.perf_counter() - started
        merged: AgentState = {
            **state,
            "steps": state["steps"] + steps,
            "model_calls": state["model_calls"],
            "tokens": state["tokens"],
            "seconds": state["seconds"] + elapsed,
            "failures": failures,
        }
        reason = reason or stop_reason(merged, budget)
        update = {
            "messages": messages,
            "steps": steps,
            "seconds": merged["seconds"],
            "failures": failures,
            "failed_ticket_lookups": failed_lookups,
            "stop_reason": reason,
        }
        return update

    async def halt_node(state: AgentState) -> dict[str, object]:
        return {"answer": _partial_answer(state)}

    builder = StateGraph(AgentState, context_schema=AgentContext)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", tools_node)
    builder.add_node("halt", halt_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges(
        "agent", _after_agent, {"tools": "tools", "done": END, "halt": "halt"}
    )
    builder.add_conditional_edges(
        "tools", _after_tools, {"agent": "agent", "halt": "halt"}
    )
    builder.add_edge("halt", END)
    return builder.compile(checkpointer=checkpointer)


async def graph_run(
    goal: str | None,
    llm: ChatAgent,
    tools: dict[str, Tool],
    budget: Budget = Budget(),
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    thread_id: str | None = None,
    resume: bool = False,
    durability: str = "sync",
) -> AgentState:
    thread = thread_id or uuid.uuid4().hex
    config = {
        "configurable": {"thread_id": thread},
        "recursion_limit": 3 * budget.max_steps + 4,
    }
    graph = build_graph(llm, tools, budget, checkpointer=checkpointer)

    if resume:
        if checkpointer is None:
            raise ValueError("A checkpointer is required to resume a thread.")
        snapshot = await graph.aget_state(config)
        if not snapshot.values:
            raise UnknownThreadError(f"No saved state exists for thread {thread!r}.")
        if not snapshot.next:
            raise CompletedThreadError(f"Thread {thread!r} is already complete.")
        inputs = None
    else:
        if goal is None:
            raise ValueError("A goal is required to start a new thread.")
        if checkpointer is not None:
            snapshot = await graph.aget_state(config)
            if snapshot.values:
                raise ThreadAlreadyExistsError(
                    f"Thread {thread!r} already has saved state; choose a new thread ID."
                )
        inputs = initial_state(goal)

    if checkpointer is None:
        return await graph.ainvoke(inputs, config)
    return await graph.ainvoke(inputs, config, durability=durability)