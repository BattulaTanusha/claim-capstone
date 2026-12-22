import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import claimsense.worker as worker
from langgraph.types import Command


def test_worker_traces_pause_and_resume_as_correlated_passes(monkeypatch):
    phases = []
    graph_inputs = []
    finish_states = []
    jobs = [
        {
            "job_id": "opaque-job-uuid",
            "claim_id": "CLM-001",
            "thread_id": "opaque-thread-uuid",
            "requested_by": "handler",
            "work_type": "triage",
        },
        {
            "job_id": "opaque-job-uuid",
            "claim_id": "CLM-001",
            "thread_id": "opaque-thread-uuid",
            "requested_by": "handler",
            "work_type": "resume",
        },
    ]

    async def claim_job(*args):
        return jobs.pop(0)

    async def fake_heartbeat(job_id, stopped, redis):
        await stopped.wait()

    class FakeSaver:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def setup(self):
            return None

    class FakeSaverFactory:
        @staticmethod
        def from_conn_string(connection_string):
            return FakeSaver()

    class FakeGraph:
        def __init__(self, result):
            self.result = result

        async def astream(self, initial, config, stream_mode):
            graph_inputs.append(initial)
            node = "approval_gate" if self.result["status"] == "awaiting_approval" else "act"
            yield {node: {}}

        async def aget_state(self, config):
            return SimpleNamespace(values={"result": self.result}, next=())

    graph_results = [
        {"claim_id": "CLM-001", "thread_id": "opaque-thread-uuid", "status": "awaiting_approval"},
        {"claim_id": "CLM-001", "thread_id": "opaque-thread-uuid", "status": "recorded"},
    ]

    def fake_build_graph(checkpointer):
        return FakeGraph(graph_results.pop(0))

    @contextmanager
    def fake_trace_context(phase, execution_id):
        phases.append((phase, execution_id))
        yield

    async def fake_approval(job_id):
        return {"approve": True, "reviewer": "handler"}

    async def fake_finish_job(job_id, state, result, message):
        finish_states.append(state)

    async def noop(*args, **kwargs):
        return None

    def noop_sync(*args, **kwargs):
        return None

    async def not_cancelled(job_id):
        return False

    monkeypatch.setattr(worker, "claim_job", claim_job)
    monkeypatch.setattr(worker, "_heartbeat", fake_heartbeat)
    monkeypatch.setattr(worker, "AsyncPostgresSaver", FakeSaverFactory)
    monkeypatch.setattr(worker, "database_url", lambda: "postgresql://test")
    monkeypatch.setattr(worker, "build_graph", fake_build_graph)
    monkeypatch.setattr(worker, "worker_trace_context", fake_trace_context)
    monkeypatch.setattr(worker, "_persist_graph_event", noop)
    monkeypatch.setattr(worker, "approval_for_job", fake_approval)
    monkeypatch.setattr(worker, "finish_job", fake_finish_job)
    monkeypatch.setattr(worker, "record_decision", noop)
    monkeypatch.setattr(worker, "record_requested_documents", noop)
    monkeypatch.setattr(worker, "record_graph_run", noop_sync)
    monkeypatch.setattr(worker, "is_cancel_requested", not_cancelled)
    monkeypatch.setattr(worker, "retry_or_dead_letter", noop)

    class FakeRedis:
        async def set(self, *args, **kwargs):
            return True

    async def run():
        semaphore = asyncio.Semaphore(1)
        await worker.process_message(FakeRedis(), "opaque-job-uuid", semaphore)
        await worker.process_message(FakeRedis(), "opaque-job-uuid", semaphore)

    asyncio.run(run())

    assert phases == [
        ("initial", "opaque-job-uuid"),
        ("resume", "opaque-job-uuid"),
    ]
    assert finish_states == ["AWAITING_APPROVAL", "COMPLETED"]
    assert isinstance(graph_inputs[0], dict)
    assert isinstance(graph_inputs[1], Command)
