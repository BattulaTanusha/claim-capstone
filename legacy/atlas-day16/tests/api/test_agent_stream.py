import asyncio
import json
from functools import wraps
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from fastapi.testclient import TestClient
from starlette.datastructures import Headers
from tests.agent.fake import FakeLLM, answer, call

from atlas.agent.loop import Budget
from atlas.api.app import create_app
from atlas.chains.history import SessionHistoryStore
from atlas.ingest import IngestSettings
from atlas.llm.settings import LLMSettings
from atlas.rag.settings import RAGSettings

TOKEN = "agent-test-token"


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


def make_app(tmp_path: Path, fake=None, rag_settings: RAGSettings | None = None):
    fake = fake or FakeLLM(call("calculator", expression="8*60-200"), answer("280 minutes remain."))
    return create_app(
        IngestSettings(),
        llm_client=fake,
        llm_settings=LLMSettings(model="fake"),
        telemetry_path=tmp_path / "telemetry.jsonl",
        bearer_token=TOKEN,
        rag_store=EmptyStore(),
        rag_settings=rag_settings,
        history_store=SessionHistoryStore(tmp_path / "history.sqlite3"),
        agent_checkpoint_db=tmp_path / "agent-checkpoints.sqlite3",
    )


def parse_events(body: str) -> list[tuple[str, dict[str, object]]]:
    events = []
    for frame in body.strip().split("\n\n"):
        lines = frame.splitlines()
        if lines and lines[0].startswith("event: "):
            events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events


def test_agent_stream_is_authenticated_and_ends_with_stop(tmp_path: Path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        denied = client.post("/agent/stream", json={"goal": "Calculate remaining SLA"})
        response = client.post(
            "/agent/stream",
            json={"goal": "Calculate remaining SLA"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    assert denied.status_code == 401
    assert response.status_code == 200
    events = parse_events(response.text)
    assert [name for name, _ in events if name in {"thought", "step", "answer", "stop"}] == [
        "thought", "step", "answer", "stop"
    ]
    assert events[0][0] == "thread"
    assert events[0][1]["thread_id"]
    step = next(payload for name, payload in events if name == "step")
    assert step["tool"] == "calculator"
    assert events[-1][1]["reason"] == "final"
    assert response.headers["cache-control"] == "no-cache, no-transform"


def test_agent_stream_rejects_invalid_goal_before_streaming(tmp_path: Path):
    with TestClient(make_app(tmp_path)) as client:
        response = client.post(
            "/agent/stream",
            json={"goal": "x"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 422


def test_agent_threads_are_authenticated_and_scoped_to_the_principal(tmp_path: Path):
    settings = RAGSettings(
        token_owner_scopes=((TOKEN, ("owner-a",)), ("another-user-token", ("owner-b",)))
    )
    app = make_app(tmp_path, FakeLLM(answer("Done.")), settings)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(app) as client:
        started = client.post(
            "/agent/stream",
            json={"goal": "Answer this request", "thread_id": "shared-client-id"},
            headers=headers,
        )
        completed_resume = client.post(
            "/agent/stream",
            json={"thread_id": "shared-client-id"},
            headers=headers,
        )
        other_user_resume = client.post(
            "/agent/stream",
            json={"thread_id": "shared-client-id"},
            headers={"Authorization": "Bearer another-user-token"},
        )

    assert started.status_code == 200
    assert completed_resume.status_code == 409
    assert other_user_resume.status_code == 404


def test_cancel_is_available_as_soon_as_the_stream_is_accepted(tmp_path: Path):
    class SlowLLM:
        async def chat(self, messages, schemas):
            await asyncio.sleep(30)
            return answer("The delayed answer.")

    app = make_app(tmp_path, SlowLLM())
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/agent/stream",
            json={"goal": "Wait for an agent response", "thread_id": "cancel-race"},
            headers=headers,
        ) as stream:
            lines = iter(stream.iter_lines())
            assert next(lines) == "event: thread"
            thread_event = json.loads(next(lines)[6:])
            cancelled = client.post(
                "/agent/cancel",
                json={"thread_id": thread_event["thread_id"]},
                headers=headers,
            )

        assert cancelled.status_code == 202
        assert cancelled.json() == {
            "thread_id": "cancel-race",
            "status": "cancelled",
            "resumable": True,
        }
    assert app.state.agent_active_runs == {}


def test_cancel_after_checkpoint_then_restart_and_resume_without_repeating_tool(tmp_path: Path):
    class SlowAfterToolLLM:
        async def chat(self, messages, schemas):
            if any(message.get("role") == "tool" for message in messages):
                await asyncio.sleep(30)
            return call("calculator", expression="2+2")

    thread_id = "cancel-checkpoint-resume"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    app = make_app(tmp_path, SlowAfterToolLLM())
    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/agent/stream",
            json={"goal": "Calculate two plus two", "thread_id": thread_id},
            headers=headers,
        ) as stream:
            lines = iter(stream.iter_lines())
            event_name = ""
            step_payload = None
            while step_payload is None:
                line = next(lines)
                if line.startswith("event: "):
                    event_name = line[7:]
                elif line.startswith("data: "):
                    payload = json.loads(line[6:])
                    if event_name == "step":
                        step_payload = payload
            assert step_payload["tool"] == "calculator"
            assert step_payload["ok"] is True
            cancelled = client.post(
                "/agent/cancel",
                json={"thread_id": thread_id},
                headers=headers,
            )
            assert cancelled.status_code == 202
            assert cancelled.json()["resumable"] is True

    restarted_app = make_app(tmp_path, FakeLLM(answer("The result is 4.")))
    with TestClient(restarted_app) as client:
        resumed = client.post(
            "/agent/stream",
            json={"thread_id": thread_id},
            headers=headers,
        )

    events = parse_events(resumed.text)
    assert resumed.status_code == 200
    assert events[0] == ("thread", {"thread_id": thread_id, "resumed": True})
    assert not any(name == "step" for name, _ in events)
    assert any(name == "answer" and payload["text"] == "The result is 4." for name, payload in events)
    assert events[-1][0] == "stop"


def test_client_disconnect_after_checkpoint_resumes_same_thread(tmp_path: Path):
    class SlowAfterToolLLM:
        waiting = Event()
        cancelled = Event()

        async def chat(self, messages, schemas):
            if any(message.get("role") == "tool" for message in messages):
                self.waiting.set()
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            return call("calculator", expression="2+2")

    llm = SlowAfterToolLLM()
    thread_id = "disconnect-resume-thread"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    app = make_app(tmp_path, llm)
    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/agent/stream",
            json={"goal": "Calculate two plus two", "thread_id": thread_id},
            headers=headers,
        ) as stream:
            lines = iter(stream.iter_lines())
            event_name = ""
            step_seen = False
            while not step_seen:
                line = next(lines)
                if line.startswith("event: "):
                    event_name = line[7:]
                elif line.startswith("data: ") and event_name == "step":
                    step_seen = json.loads(line[6:])["tool"] == "calculator"
            assert step_seen
            assert llm.waiting.wait(timeout=2)

        assert llm.cancelled.wait(timeout=2)
        assert app.state.agent_active_runs == {}

    restarted_app = make_app(tmp_path, FakeLLM(answer("The result is 4.")))
    with TestClient(restarted_app) as client:
        resumed = client.post(
            "/agent/stream",
            json={"thread_id": thread_id},
            headers=headers,
        )

    events = parse_events(resumed.text)
    assert resumed.status_code == 200
    assert events[0] == ("thread", {"thread_id": thread_id, "resumed": True})
    assert not any(name == "step" for name, _ in events)
    assert any(name == "answer" and payload["text"] == "The result is 4." for name, payload in events)
    assert events[-1][0] == "stop"


@run_async
async def test_resume_uses_existing_thread_and_request_scoped_tools(monkeypatch):
    from atlas.api.routes import agent as agent_route

    scoped_tools = {"scoped": object()}
    calls = []

    class Graph:
        state_calls = 0

        async def aget_state(self, config):
            self.state_calls += 1
            if self.state_calls == 1:
                return SimpleNamespace(
                    values={"steps": [{"tool": "lookup_ticket"}]},
                    next=("agent",),
                    tasks=(),
                )
            return SimpleNamespace(
                values={"steps": [{"tool": "lookup_ticket"}], "answer": "Resumed answer"},
                next=(),
                tasks=(),
            )

        async def astream(self, inputs, config, **kwargs):
            calls.append((inputs, config, kwargs["context"]))
            yield {
                "data": {
                    "agent": {
                        "answer": "Resumed answer",
                        "messages": [],
                        "stop_reason": "final",
                    }
                }
            }

    graph = Graph()
    state = SimpleNamespace(
        bearer_token=TOKEN,
        rag_settings=RAGSettings(),
        rag_store=object(),
        agent_graph=graph,
        agent_saver=object(),
        agent_budget=Budget(),
        agent_active_runs={},
        agent_active_runs_lock=asyncio.Lock(),
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=state),
        headers=Headers({"Authorization": f"Bearer {TOKEN}"}),
        is_disconnected=lambda: asyncio.sleep(0, result=False),
    )
    monkeypatch.setattr(agent_route, "build_tools", lambda *args: scoped_tools)

    response = await agent_route.stream_agent(
        agent_route.AgentStreamIn(thread_id="resume-me"), request
    )
    frames = [frame async for frame in response.body_iterator]
    events = parse_events("".join(frames))

    assert calls[0][0] is None
    assert calls[0][2] == {"tools": scoped_tools}
    assert events[0] == ("thread", {"thread_id": "resume-me", "resumed": True})
    assert events[-1][0] == "stop"


def test_agent_route_passes_existing_rag_settings_to_tools(monkeypatch, tmp_path: Path):
    from atlas.api.routes import agent as agent_route

    configured = RAGSettings(
        use_reranker=False,
        reranker_model="test/cross-encoder",
    )
    received = []
    monkeypatch.setattr(
        agent_route,
        "build_tools",
        lambda store, scopes, rag_settings: received.append(rag_settings) or {},
    )
    with TestClient(make_app(tmp_path, FakeLLM(answer("Done.")), configured)) as client:
        response = client.post(
            "/agent/stream",
            json={"goal": "Find relevant troubleshooting guidance"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    assert response.status_code == 200
    assert received == [configured]


def test_provider_failure_after_stream_start_ends_with_llm_error(tmp_path: Path):
    class BrokenLLM:
        async def chat(self, messages, schemas):
            raise RuntimeError("provider unavailable")

    with TestClient(make_app(tmp_path, BrokenLLM())) as client:
        response = client.post(
            "/agent/stream",
            json={"goal": "Check this support ticket"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    events = parse_events(response.text)
    assert response.status_code == 200
    assert [name for name, _ in events if name in {"answer", "stop"}] == ["answer", "stop"]
    assert events[-1][1]["reason"] == "llm_error"


def test_unexpected_agent_exception_after_start_ends_stream_safely(monkeypatch, tmp_path: Path):
    from atlas.api.routes import agent as agent_route

    async def explode(*args, **kwargs):
        if False:
            yield "unused", {}
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(agent_route, "_trace_graph", explode)
    with TestClient(make_app(tmp_path)) as client:
        response = client.post(
            "/agent/stream",
            json={"goal": "Check this support ticket"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    events = parse_events(response.text)
    assert response.status_code == 200
    assert [name for name, _ in events if name in {"answer", "stop"}] == ["answer", "stop"]
    assert events[-1][1]["reason"] == "llm_error"


def test_tool_failure_is_streamed_as_a_step(tmp_path: Path):
    fake = FakeLLM(call("lookup_ticket", ticket_id="T-9999"), answer("No ticket found."))
    with TestClient(make_app(tmp_path, fake)) as client:
        response = client.post(
            "/agent/stream",
            json={"goal": "Look up ticket T-9999"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    events = parse_events(response.text)
    step = next(payload for name, payload in events if name == "step")
    assert not step["ok"]
    assert "T-9999" in step["observation"]
    assert events[-1][0] == "stop"


def test_repeated_tool_calls_stream_corrective_observation_and_stop(tmp_path: Path):
    repeated = call("calculator", expression="2+2")
    fake = FakeLLM(*([repeated] * 5))
    with TestClient(make_app(tmp_path, fake)) as client:
        response = client.post(
            "/agent/stream",
            json={"goal": "Calculate two plus two"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    events = parse_events(response.text)
    steps = [payload for name, payload in events if name == "step"]
    assert response.status_code == 200
    assert len(steps) == 4
    assert steps[2]["observation"].startswith(
        "You already made this exact tool request"
    )
    assert events[-1] == ("stop", {"reason": "repeated_call", "steps": 4, "tokens": 40})


def test_failed_ticket_lookup_retry_is_blocked_in_stream(tmp_path: Path):
    repeated = call("lookup_ticket", ticket_id="T-9999")
    fake = FakeLLM(
        repeated,
        repeated,
        answer("Ticket T-9999 could not be retrieved."),
    )
    with TestClient(make_app(tmp_path, fake)) as client:
        response = client.post(
            "/agent/stream",
            json={"goal": "Look up ticket T-9999"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    events = parse_events(response.text)
    steps = [payload for name, payload in events if name == "step"]
    assert response.status_code == 200
    assert len(steps) == 2
    assert "was not found" in steps[0]["observation"]
    assert "already failed" in steps[1]["observation"]
    assert events[-1][0] == "stop" and events[-1][1]["reason"] == "final"


@run_async
async def test_client_disconnect_cancels_agent_and_keeps_partial_run(monkeypatch):
    from atlas.api.routes import agent as agent_route

    started = asyncio.Event()
    cancelled = asyncio.Event()

    class Graph:
        async def aget_state(self, config):
            return SimpleNamespace(values={}, next=(), tasks=())

    class DisconnectRequest:
        def __init__(self):
            self.app = SimpleNamespace(state=SimpleNamespace(
                bearer_token=TOKEN,
                rag_settings=RAGSettings(),
                rag_store=object(),
                    agent_graph=Graph(),
                    agent_saver=object(),
                    agent_budget=Budget(),
                    agent_active_runs={},
                    agent_active_runs_lock=asyncio.Lock(),
            ))
            self.headers = Headers({"Authorization": f"Bearer {TOKEN}"})
            self.checks = 0

        async def is_disconnected(self):
            self.checks += 1
            return self.checks > 1

    async def blocked_trace(*args, **kwargs):
        started.set()
        try:
            await asyncio.sleep(10)
            yield "answer", {"text": "unexpected"}
        finally:
            cancelled.set()

    monkeypatch.setattr(agent_route, "_trace_graph", blocked_trace)
    monkeypatch.setattr(agent_route, "build_tools", lambda *args: {})
    request = DisconnectRequest()
    response = await agent_route.stream_agent(agent_route.AgentStreamIn(goal="Wait for slow tool"), request)
    frames = []
    async def consume():
        async for frame in response.body_iterator:
            frames.append(frame)

    consumer = asyncio.create_task(consume())
    await started.wait()
    await consumer

    assert cancelled.is_set()
    assert request.app.state.agent_active_runs == {}
    assert frames == []