import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
import uuid

from claimsense import worker


def test_worker_does_not_ack_message_when_database_lease_blocks_claim(monkeypatch):
    class FakeRedis:
        acknowledgements = []
        async def xack(self, *args):
            self.acknowledgements.append(args)

    async def blocked_claim(redis, job_id, semaphore):
        return False

    monkeypatch.setattr(worker, "process_message", blocked_claim)
    redis = FakeRedis()
    asyncio.run(worker._handle_message(redis, "17-0", {"job_id":"job-1"}, asyncio.Semaphore(1)))
    assert redis.acknowledgements == []


def test_worker_acks_message_after_successful_processing(monkeypatch):
    class FakeRedis:
        acknowledgements = []
        async def xack(self, *args):
            self.acknowledgements.append(args)

    async def processed(redis, job_id, semaphore):
        return True

    monkeypatch.setattr(worker, "process_message", processed)
    redis = FakeRedis()
    asyncio.run(worker._handle_message(redis, "17-0", {"job_id":"job-1"}, asyncio.Semaphore(1)))
    assert redis.acknowledgements == [(worker.STREAM_KEY, worker.GROUP, "17-0")]


def test_optional_enqueue_failure_does_not_change_approval_pause(monkeypatch):
    async def run():
        job_id = str(uuid.uuid4())
        result = {
            "claim_id": "CLM-00000001",
            "decision": "COVERED",
            "payout_amount": 12000,
            "status": "awaiting_approval",
        }
        order = []

        class FakeRedis:
            async def set(self, *args, **kwargs):
                return True

        class FakeSaver:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def setup(self):
                return None

        class FakeGraph:
            async def astream(self, *args, **kwargs):
                yield {"approval_gate": {}}

            async def aget_state(self, config):
                return SimpleNamespace(values={"result": result}, next=())

        async def claim_job(*args):
            return {
                "job_id": job_id,
                "claim_id": result["claim_id"],
                "thread_id": "thread-1",
                "work_type": "triage",
                "requested_by": "handler",
            }

        async def finish_job(*args):
            order.append(("finish", args[1]))

        async def enqueue(*args):
            order.append(("enqueue", args))
            raise RuntimeError("specialist queue unavailable")

        async def no_op(*args, **kwargs):
            return None

        monkeypatch.setattr(
            worker.AsyncPostgresSaver,
            "from_conn_string",
            staticmethod(lambda _: FakeSaver()),
        )
        monkeypatch.setattr(worker, "database_url", lambda: "postgresql://test")
        monkeypatch.setattr(worker, "build_graph", lambda _: FakeGraph())
        monkeypatch.setattr(worker, "claim_job", claim_job)
        monkeypatch.setattr(worker, "finish_job", finish_job)
        monkeypatch.setattr(worker, "queue_intelligence_tasks", enqueue)
        monkeypatch.setattr(worker, "record_decision", no_op)
        monkeypatch.setattr(worker, "append_event", no_op)
        monkeypatch.setattr(worker, "is_cancel_requested", lambda *_: asyncio.sleep(0, result=False))
        monkeypatch.setattr(worker, "worker_trace_context", lambda *_: nullcontext())

        processed = await worker.process_message(FakeRedis(), job_id, asyncio.Semaphore(1))

        assert processed
        assert order[0] == ("finish", "AWAITING_APPROVAL")
        assert order[1][0] == "enqueue"
        assert order[1][1][0] == result["claim_id"]

    asyncio.run(run())