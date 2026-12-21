"""Bounded ReAct loop; model messages never execute tools themselves."""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from atlas.agent.tools import Tool, dispatch
from atlas.agent.types import AgentRun, Call, Observation, Reply

SYSTEM = (
    "You are Atlas, an IT help-desk agent. Use tools for ticket and KB facts; never guess. "
    "When the user provides a ticket ID, call lookup_ticket first. After a successful lookup, "
    "search the KB using the ticket's actual issue details; do not use a generic troubleshooting "
    "query when those details are available. If lookup fails, explain that the ticket could not "
    "be retrieved and do not repeat the same failed lookup. Never invent ticket details or SLA "
    "information. "
    "Use the calculator for calculations. Cite KB results using their [n] markers. "
    "Answer briefly when you have enough evidence."
)
NUDGE = "You already made this exact tool request. Try a different action or answer now."


class ChatAgent(Protocol):
    async def chat(self, messages: Sequence[dict[str, object]],
                   tools: list[dict[str, object]]) -> Reply: ...


class OpenAILLM:
    """Tool-call adapter for the app's existing OpenAI-compatible client."""

    def __init__(self, client: object, model: str) -> None:
        self.client = client
        self.model = model

    async def chat(self, messages: Sequence[dict[str, object]],
                   tools: list[dict[str, object]]) -> Reply:
        response = await self.client.chat.completions.create(
            model=self.model,
            messages=list(messages),
            tools=tools,
            temperature=0,
        )
        if not response.choices:
            raise RuntimeError("The provider returned no completion choices.")
        message = response.choices[0].message
        calls = [
            Call(call.id, call.function.name, call.function.arguments)
            for call in (message.tool_calls or [])
        ]
        usage = response.usage
        return Reply(
            message.content,
            calls,
            (usage.total_tokens if usage is not None else 0),
        )


@dataclass(frozen=True, slots=True)
class Budget:
    max_steps: int = 8
    max_tokens: int = 20_000
    max_seconds: float = 30.0
    max_repeats: int = 2
    max_tool_failures: int = 5
    tool_timeout: float = 10.0
    retries: int = 3

    def exceeded(self, run: AgentRun) -> str | None:
        if run.model_calls >= self.max_steps:
            return "max_steps"
        if run.tokens >= self.max_tokens:
            return "max_tokens"
        if time.monotonic() - run.t0 >= self.max_seconds:
            return "max_seconds"
        if run.fails_in_a_row >= self.max_tool_failures:
            return "tool_failed"
        return None


EventEmitter = Callable[[str, dict[str, object]], Awaitable[None]]


async def _emit(emit: EventEmitter | None, name: str,
                payload: dict[str, object]) -> None:
    if emit is not None:
        try:
            await emit(name, payload)
        except Exception:
            pass


async def _stopped(run: AgentRun, reason: str,
                   emit: EventEmitter | None) -> AgentRun:
    result = run.stop(reason)
    await _emit(emit, "answer", {"text": result.answer or ""})
    await _emit(emit, "stop", {
        "reason": result.stop_reason or reason,
        "steps": len(result.steps), "tokens": result.tokens,
    })
    return result


async def _chat_with_retry(llm: ChatAgent, messages: list[dict[str, object]],
                           schemas: list[dict[str, object]], retries: int) -> Reply:
    failure: Exception | None = None
    for attempt in range(retries):
        try:
            return await llm.chat(messages, schemas)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failure = error
            if attempt + 1 < retries:
                await asyncio.sleep(min(0.1 * (2 ** attempt), 0.5))
    raise RuntimeError("Model provider failed after retries.") from failure


async def run_agent(
    goal: str,
    llm: ChatAgent,
    tools: dict[str, Tool],
    budget: Budget = Budget(),
    *,
    system: str = SYSTEM,
    emit: EventEmitter | None = None,
) -> AgentRun:
    run = AgentRun(goal)
    messages: list[dict[str, object]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": goal},
    ]
    failed_ticket_lookups: set[str] = set()
    try:
        schemas = [tool.schema() for tool in tools.values()]
    except Exception:
        return await _stopped(run, "llm_error", emit)

    for _ in range(budget.max_steps):
        reason = budget.exceeded(run)
        if reason:
            return await _stopped(run, reason, emit)
        try:
            remaining = budget.max_seconds - (time.monotonic() - run.t0)
            async with asyncio.timeout(remaining):
                reply = await _chat_with_retry(llm, messages, schemas, budget.retries)
        except TimeoutError:
            return await _stopped(run, "max_seconds", emit)
        except asyncio.CancelledError:
            return await _stopped(run, "cancelled", emit)
        except Exception:
            return await _stopped(run, "llm_error", emit)

        run.record(reply)
        if not reply.calls:
            result = run.finish(reply.text)
            await _emit(emit, "answer", {"text": result.answer or ""})
            await _emit(emit, "stop", {
                "reason": result.stop_reason or "final",
                "steps": len(result.steps), "tokens": result.tokens,
            })
            return result

        assistant = {
            "role": "assistant",
            "content": reply.text,
            "tool_calls": [{
                "id": call.id, "type": "function",
                "function": {"name": call.name, "arguments": call.raw_args},
            } for call in reply.calls],
        }
        messages.append(assistant)
        stop_reason: str | None = None
        time_limit_reached = False
        for call in reply.calls:
            run.repeats[call.key] += 1
            repeat_count = run.repeats[call.key]
            await _emit(emit, "thought", {
                "n": len(run.steps) + 1,
                "text": f"Using {call.name.replace('_', ' ')} to gather the requested information.",
            })
            if stop_reason == "cancelled":
                observation = Observation.fail("Agent cancelled before this tool call.")
            elif stop_reason == "repeated_call":
                observation = Observation.fail("Agent stopped after a repeated tool call.")
            elif repeat_count > budget.max_repeats + 1:
                observation = Observation.fail("Repeated identical tool request; stopping this run.")
                stop_reason = "repeated_call"
            elif repeat_count > budget.max_repeats:
                observation = Observation.fail(NUDGE)
            elif call.name == "lookup_ticket" and call.key in failed_ticket_lookups:
                observation = Observation.fail(
                    "This exact ticket lookup already failed. Do not retry it; "
                    "explain that the ticket could not be retrieved."
                )
            elif time_limit_reached:
                observation = Observation.fail("Agent time budget exceeded before this tool call.")
            else:
                try:
                    remaining = budget.max_seconds - (time.monotonic() - run.t0)
                    if remaining <= 0:
                        observation = Observation.fail("Agent time budget exceeded before this tool call.")
                        time_limit_reached = True
                    else:
                        async with asyncio.timeout(remaining):
                            observation = await dispatch(call, tools, budget.tool_timeout)
                except TimeoutError:
                    observation = Observation.fail("Agent time budget exceeded during this tool call.")
                    time_limit_reached = True
                except asyncio.CancelledError:
                    observation = Observation.fail("Agent cancelled during this tool call.")
                    stop_reason = "cancelled"
            if call.name == "lookup_ticket" and not observation.ok:
                failed_ticket_lookups.add(call.key)
            step = run.log(call, observation, reply.tokens)
            messages.append({
                "role": "tool", "tool_call_id": call.id,
                "content": observation.text[:1500],
            })
            await _emit_step(emit, step)
        if stop_reason:
            return await _stopped(run, stop_reason, emit)
        if time_limit_reached:
            return await _stopped(run, "max_seconds", emit)

    return await _stopped(run, budget.exceeded(run) or "max_steps", emit)


async def _emit_step(emit: EventEmitter | None, step: object) -> None:
    await _emit(emit, "step", {
        "n": step.n,
        "tool": step.tool,
        "args": _safe_args(step.args),
        "ok": step.ok,
        "observation": step.observation,
        "ms": step.ms,
        "tokens": step.tokens,
    })


def _safe_args(raw: str) -> object:
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw[:500]