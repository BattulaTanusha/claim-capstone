import asyncio
import json
from functools import wraps

from tests.agent.fake import FakeLLM, answer, call

from atlas.agent.graph import graph_run
from atlas.agent.loop import Budget, run_agent
from atlas.agent.tools import build_tools


def run_async(test):
    @wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


class EmptyStore:
    def get_published(self, *args, **kwargs):
        return []

    def search_v2(self, *args, **kwargs):
        return []


def tools():
    return build_tools(EmptyStore())


@run_async
async def test_graph_matches_day14_loop_for_tool_round_trip():
    goal = "Calculate the minutes"
    script = [call("calculator", expression="8*60-200"), answer("280 minutes remain.")]
    loop_fake, graph_fake = FakeLLM(*script), FakeLLM(*script)

    loop_run = await run_agent(goal, loop_fake, tools())
    graph_state = await graph_run(goal, graph_fake, tools())

    assert graph_state["answer"] == loop_run.answer
    assert graph_state["stop_reason"] == loop_run.stop_reason == "final"
    assert [step["tool"] for step in graph_state["steps"]] == [
        step.tool for step in loop_run.steps
    ]
    assert graph_state["model_calls"] == loop_run.model_calls
    assert graph_state["tokens"] == loop_run.tokens
    graph_fake.assert_contract()


@run_async
async def test_failed_ticket_lookup_suppression_is_graph_state():
    class CountingStore(EmptyStore):
        calls = 0

        def get_published(self, *args, **kwargs):
            self.calls += 1
            return []

    store = CountingStore()
    repeated = call("lookup_ticket", ticket_id="T-9999")
    fake = FakeLLM(
        repeated,
        repeated,
        answer("Ticket T-9999 could not be retrieved."),
    )

    state = await graph_run("Look up T-9999", fake, build_tools(store))

    assert state["stop_reason"] == "final"
    assert store.calls == 1
    assert len(state["failed_ticket_lookups"]) == 1
    assert "already failed" in state["steps"][1]["observation"]
    json.dumps(state)


@run_async
async def test_graph_honors_budget_and_existing_bounded_retry_count():
    repeated = call("calculator", expression="1+1")
    limited = await graph_run(
        "Repeat", FakeLLM(*([repeated] * 5)), tools(), Budget(max_steps=2)
    )
    assert limited["stop_reason"] == "max_steps"
    assert "step limit" in limited["answer"]

    class BrokenLLM:
        calls = 0

        async def chat(self, messages, schemas):
            self.calls += 1
            raise RuntimeError("provider unavailable")

    broken = BrokenLLM()
    failed = await graph_run(
        "Provider failure", broken, tools(), Budget(retries=2)
    )
    assert broken.calls == 2
    assert failed["stop_reason"] == "llm_error"
