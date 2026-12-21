import asyncio
import json
import logging
from functools import wraps

from pydantic import BaseModel
from tests.agent.fake import FakeLLM, answer, call, malformed

from atlas.agent.loop import Budget, run_agent
from atlas.agent.tools import Tool, build_tools, dispatch, safe_calculate
from atlas.agent.types import Call
from atlas.ingest.schemas import CorpusRecord
from atlas.rag.chunk import Chunk, chunk
from atlas.rag.store import Hit
from atlas.rag.store import Store
from atlas.rag.settings import RAGSettings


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


class FixtureStore:
    def __init__(self):
        self.calls = []
        self.metadata_calls = []
        self.hits = [
            Hit(
                Chunk("vpn:0", "Allow UDP 500 and 4500.", {
                    "doc_id": "kb:vpn", "title": "VPN rekey", "kind": "document",
                }),
                0.9,
            ),
            Hit(
                Chunk("ticket:1042:0", "Ticket ID: 1042 | Priority: P2 | Status: open\nVPN drops every 10 minutes", {
                    "doc_id": "ticket:1042", "title": "VPN drops every 10 minutes",
                    "kind": "ticket", "priority": "P2", "status": "open",
                    "owner": "it-ops", "rag_status": "published",
                    "created_at": "2026-12-01T10:00:00+00:00", "sla_h": "8",
                }),
                0.95,
            ),
        ]

    def search_v2(self, query, *, k=4, filters=None, **options):
        self.calls.append((query, k, filters, options))
        kind = (filters or {}).get("kind")
        matching = [hit for hit in self.hits if not kind or hit.chunk.metadata["kind"] == kind]
        return matching[:k]

    def get_published(self, filters):
        self.metadata_calls.append(filters)
        return [
            hit.chunk for hit in self.hits
            if all(
                hit.chunk.metadata.get(key) in value
                if isinstance(value, list)
                else hit.chunk.metadata.get(key) == value
                for key, value in filters.items()
            )
            and hit.chunk.metadata.get("rag_status") == "published"
        ]


def tools():
    return build_tools(EmptyStore())


@run_async
async def test_one_tool_round_trip_and_final_answer():
    fake = FakeLLM(call("calculator", expression="8*60-200"), answer("280 minutes remain."))
    run = await run_agent("Calculate the minutes", fake, tools())
    assert run.stop_reason == "final"
    assert len(run.steps) == 1 and run.steps[0].observation == "280"
    assert run.answer == "280 minutes remain."
    assert fake.seen[1][-1]["tool_call_id"] == fake.seen[1][-2]["tool_calls"][0]["id"]
    fake.assert_contract()


@run_async
async def test_multiple_tool_calls_are_answered_once_each():
    first = call("calculator", expression="8*60-200")
    first.calls.append(call("calculator", expression="20+22").calls[0])
    fake = FakeLLM(first, answer("280 and 42"))
    run = await run_agent("Calculate two values", fake, tools())
    assert run.stop_reason == "final" and len(run.steps) == 2
    tool_messages = [message for message in fake.seen[1] if message.get("role") == "tool"]
    assert len(tool_messages) == 2
    assert len({message["tool_call_id"] for message in tool_messages}) == 2
    assert [step.n for step in run.steps] == [1, 2]
    fake.assert_contract()


@run_async
async def test_malformed_and_unknown_calls_become_observations():
    malformed_run = await run_agent(
        "Calculate", FakeLLM(malformed("calculator", '{"expression": 1/0}'), answer("done")), tools()
    )
    unknown_run = await run_agent(
        "Lookup", FakeLLM(call("made_up", id="x"), answer("done")), tools()
    )
    assert not malformed_run.steps[0].ok
    assert "Bad arguments" in malformed_run.steps[0].observation
    assert "calculator" in unknown_run.steps[0].observation


@run_async
async def test_calculator_safety_and_validation():
    assert safe_calculate("8*60 - (3*60 + 20)") == 280
    for expression in (
        "1/0", "__import__('os').system('whoami')", "9**9**9", "",
        "1e999", "9999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999",
    ):
        result = await dispatch(
            Call("tool-1", "calculator", __import__("json").dumps({"expression": expression})),
            tools(),
        )
        assert not result.ok


@run_async
async def test_kb_search_returns_citations_and_applies_owner_filter(caplog):
    store = FixtureStore()
    rag_settings = RAGSettings(
        use_reranker=False,
        reranker_model="test/cross-encoder",
    )
    toolset = build_tools(
        store, owner_scopes=("it-ops",), rag_settings=rag_settings,
    )
    with caplog.at_level(logging.INFO):
        result = await dispatch(
            Call("kb", "search_kb", json.dumps({"query": "VPN drops", "k": 2})),
            toolset,
        )
    assert result.ok
    assert "[1] kb:vpn | VPN rekey" in result.text
    assert "Allow UDP 500 and 4500" in result.text
    assert store.calls[0][2] == {"kind": "document", "owner": ["it-ops"]}
    assert store.calls[0][3] == {
        "rerank_enabled": False,
        "reranker_model": "test/cross-encoder",
    }
    assert "agent search_kb completed" in caplog.text
    assert "outcome=ok" in caplog.text
    assert "VPN drops" not in caplog.text


@run_async
async def test_ticket_lookup_returns_fields_and_missing_record_is_observation():
    store = FixtureStore()
    result = await dispatch(
        Call("ticket", "lookup_ticket", '{"ticket_id":"T-1042"}'),
        build_tools(store, owner_scopes=("it-ops",)),
    )
    assert result.ok
    for expected in ("Priority: P2", "Status: open", "VPN drops every 10 minutes",
                     "Opened: 2026-12-01T10:00:00+00:00", "SLA: 8"):
        assert expected in result.text
    assert store.metadata_calls[0] == {
        "kind": "ticket", "doc_id": "ticket:1042", "owner": ["it-ops"],
    }

    missing = await dispatch(
        Call("missing", "lookup_ticket", '{"ticket_id":"T-9999"}'),
        build_tools(EmptyStore()),
    )
    assert not missing.ok and missing.text == "Ticket T-9999 was not found."


def _indexed_ticket_store(path, *, owner="it-ops", published=True, embedder=None):
    if embedder is None:
        embedder = lambda texts: [[1.0, 0.0] for _ in texts]
    store = Store(str(path), embedder=embedder)
    record = CorpusRecord(
        id="ticket:1042",
        source="csv",
        kind="ticket",
        title="MFA code not arriving",
        text="MFA code not arriving",
        metadata={
            "category": "hardware",
            "priority": "low",
            "status": "open",
            "tags": "mfa,sso",
            "owner": owner,
        },
    )
    chunks = chunk(record)
    if not published:
        chunks[0].metadata["rag_status"] = "draft"
    store.upsert(chunks)
    return store


@run_async
async def test_exact_ticket_lookup_uses_published_metadata_without_semantic_search(
    tmp_path, monkeypatch
):
    embed_calls = []

    def embedder(texts):
        embed_calls.append(texts)
        return [[1.0, 0.0] for _ in texts]

    store = _indexed_ticket_store(tmp_path / "exact", embedder=embedder)
    upsert_embed_calls = len(embed_calls)

    def unexpected(*args, **kwargs):
        raise AssertionError("semantic retrieval must not run for exact ticket lookup")

    monkeypatch.setattr(store, "search_v2", unexpected)
    monkeypatch.setattr(store, "_search_bm25", unexpected)
    monkeypatch.setattr(store, "_rerank", unexpected)
    result = await dispatch(
        Call("ticket", "lookup_ticket", '{"ticket_id":"T-1042"}'),
        build_tools(store, owner_scopes=("it-ops",)),
    )

    assert result.ok
    assert "MFA code not arriving" in result.text
    assert "Category: hardware" in result.text
    assert "Priority: low" in result.text
    assert "Status: open" in result.text
    assert "Tags: mfa,sso" in result.text
    assert len(embed_calls) == upsert_embed_calls
    assert store._bm25 is None and store._cross_encoder is None


@run_async
async def test_exact_ticket_lookup_does_not_return_unpublished_ticket(tmp_path):
    store = _indexed_ticket_store(tmp_path / "unpublished", published=False)
    result = await dispatch(
        Call("ticket", "lookup_ticket", '{"ticket_id":"T-1042"}'),
        build_tools(store),
    )
    assert not result.ok
    assert result.text == "Ticket T-1042 was not found."


@run_async
async def test_exact_ticket_lookup_preserves_owner_scope(tmp_path):
    store = _indexed_ticket_store(tmp_path / "owner", owner="finance")
    result = await dispatch(
        Call("ticket", "lookup_ticket", '{"ticket_id":"T-1042"}'),
        build_tools(store, owner_scopes=("it-ops",)),
    )
    assert not result.ok
    assert result.text == "Ticket T-1042 was not found."


@run_async
async def test_agent_searches_kb_with_successfully_retrieved_issue_details():
    store = FixtureStore()
    fake = FakeLLM(
        call("lookup_ticket", ticket_id="T-1042"),
        call("search_kb", query="VPN drops every 10 minutes"),
        answer("Use the VPN rekey guidance."),
    )
    run = await run_agent(
        "Explain ticket T-1042 and find relevant guidance.",
        fake,
        build_tools(store),
    )

    assert run.stop_reason == "final"
    assert store.calls[0][0] == "VPN drops every 10 minutes"
    assert any(
        message.get("role") == "tool"
        and "VPN drops every 10 minutes" in str(message.get("content"))
        for message in fake.seen[1]
    )


@run_async
async def test_failed_ticket_lookup_is_not_executed_again():
    class CountingStore(EmptyStore):
        calls = 0

        def get_published(self, *args, **kwargs):
            self.calls += 1
            return []

    store = CountingStore()
    repeated = call("lookup_ticket", ticket_id="T-9999")
    fake = FakeLLM(repeated, repeated, answer("Ticket T-9999 could not be retrieved."))
    run = await run_agent(
        "Look up ticket T-9999.", fake, build_tools(store),
    )

    assert run.stop_reason == "final"
    assert store.calls == 1
    assert len(run.steps) == 2
    assert not run.steps[0].ok and "was not found" in run.steps[0].observation
    assert not run.steps[1].ok and "already failed" in run.steps[1].observation
    assert any(
        message.get("role") == "tool"
        and "already failed" in str(message.get("content"))
        for message in fake.seen[2]
    )
    fake.assert_contract()


@run_async
async def test_invalid_tool_schema_args_and_malformed_json_are_observations():
    toolset = build_tools(EmptyStore())
    invalid = await dispatch(
        Call("invalid", "lookup_ticket", '{"ticket_id":"1042"}'), toolset
    )
    malformed = await dispatch(
        Call("malformed", "lookup_ticket", '{"ticket_id": T-1042'), toolset
    )
    assert not invalid.ok and "Bad arguments" in invalid.text
    assert not malformed.ok and "Bad arguments" in malformed.text


@run_async
async def test_repeat_and_step_budgets_emit_final_stop_event():
    events = []

    async def emit(name, payload):
        events.append((name, payload))

    repeated = call("calculator", expression="2+2")
    run = await run_agent(
        "Repeat", FakeLLM(*([repeated] * 5)), tools(), emit=emit,
    )
    assert run.stop_reason == "repeated_call"
    assert events[-1][0] == "stop" and events[-1][1]["reason"] == "repeated_call"
    assert run.steps[2].observation.startswith("You already made this exact tool request")
    assert run.model_calls == 4

    events.clear()
    limited = await run_agent(
        "Loop", FakeLLM(*([call("calculator", expression="1+1")] * 8)),
        tools(), Budget(max_steps=2), emit=emit,
    )
    assert limited.stop_reason == "max_steps"
    assert events[-2][0] == "answer" and events[-1][0] == "stop"

    multi_repeat = call("calculator", expression="2+2")
    multi_repeat.calls.append(call("calculator", expression="3+3").calls[0])
    stopping_reply = call("calculator", expression="2+2")
    stopping_reply.calls.append(call("calculator", expression="4+4").calls[0])
    repeated_fake = FakeLLM(multi_repeat, multi_repeat, multi_repeat, stopping_reply)
    stopped = await run_agent("Repeat with pending calls", repeated_fake, tools())
    assert stopped.stop_reason == "repeated_call"
    repeated_fake.assert_contract()


@run_async
async def test_token_time_and_provider_limits_return_agent_run():
    token_run = await run_agent(
        "Token cap", FakeLLM(call("calculator", expression="1+1"), tokens=25),
        tools(), Budget(max_tokens=20),
    )
    time_run = await run_agent(
        "Time cap", FakeLLM(answer("unused")), tools(), Budget(max_seconds=0.000001),
    )

    class Broken:
        async def chat(self, messages, schema):
            raise RuntimeError("provider down")

    error_run = await run_agent("provider", Broken(), tools(), Budget(retries=1))
    assert token_run.stop_reason == "max_tokens"
    assert time_run.stop_reason == "max_seconds"
    assert error_run.stop_reason == "llm_error"
    assert len(token_run.steps) == 1
    assert "2" in (token_run.answer or "")
    assert all(item.answer is not None and item.stop_reason for item in (token_run, time_run, error_run))


@run_async
async def test_tool_failure_is_logged_and_failure_streak_stops_before_next_model_call():
    class Args(BaseModel):
        value: str

    async def broken(args):
        raise RuntimeError("private implementation detail")

    broken_tool = Tool("broken", Args, broken)
    fake = FakeLLM(call("broken", value="x"), answer("unreachable"))
    run = await run_agent(
        "Call a broken tool", fake, {"broken": broken_tool},
        Budget(max_tool_failures=1),
    )
    assert run.stop_reason == "tool_failed"
    assert len(run.steps) == 1 and not run.steps[0].ok
    assert "RuntimeError" in run.steps[0].observation
    assert "private implementation detail" not in run.steps[0].observation
    fake.assert_contract()


@run_async
async def test_wall_clock_budget_interrupts_inflight_model_and_tool_calls():
    class SlowLLM:
        async def chat(self, messages, schemas):
            await asyncio.sleep(0.05)
            return answer("too late")

    slow_model_run = await run_agent(
        "Wait", SlowLLM(), tools(), Budget(max_seconds=0.005),
    )
    assert slow_model_run.stop_reason == "max_seconds"
    assert slow_model_run.model_calls == 0

    async def slow_tool(args):
        await asyncio.sleep(0.1)
        return "too late"

    class Args(BaseModel):
        value: str

    slow_tool_fake = FakeLLM(call("slow", value="x"))
    slow_tool_run = await run_agent(
        "Wait for tool", slow_tool_fake,
        {"slow": Tool("slow", Args, slow_tool)},
        Budget(max_seconds=0.03),
    )
    assert slow_tool_run.stop_reason == "max_seconds"
    assert len(slow_tool_run.steps) == 1 and not slow_tool_run.steps[0].ok
    slow_tool_fake.assert_contract()


@run_async
async def test_tool_timeout_is_an_observation():
    class Args(BaseModel):
        value: str

    async def slow(args):
        await asyncio.sleep(0.05)
        return args.value

    result = await dispatch(Call("t", "slow", '{"value":"x"}'), {
        "slow": Tool("slow", Args, slow),
    }, timeout=0.001)
    assert not result.ok and "timed out" in result.text


@run_async
async def test_provider_retries_are_bounded_and_emit_agent_run():
    class Broken:
        calls = 0

        async def chat(self, messages, schemas):
            self.calls += 1
            raise RuntimeError("provider unavailable")

    provider = Broken()
    run = await run_agent("Provider failure", provider, tools(), Budget(retries=2))
    assert provider.calls == 2
    assert run.stop_reason == "llm_error" and run.answer


@run_async
async def test_cancellation_returns_agent_run_with_cancelled_reason():
    started = asyncio.Event()

    class WaitingLLM:
        async def chat(self, messages, schemas):
            started.set()
            await asyncio.Future()

    task = asyncio.create_task(run_agent("Cancel me", WaitingLLM(), tools()))
    await started.wait()
    task.cancel()
    run = await task
    assert run.stop_reason == "cancelled"
    assert run.answer == "Stopped."