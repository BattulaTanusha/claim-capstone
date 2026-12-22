import asyncio
import json
import uuid

from claimsense.intelligence import jobs
from claimsense.intelligence.worker import process_message


class FakeRedis:
    def __init__(self):
        self.calls = []

    async def xack(self, *args):
        self.calls.append(("ack", args))

    async def xadd(self, *args):
        self.calls.append(("dead_letter", args))


def test_worker_persists_result_before_acknowledging(monkeypatch):
    async def run():
        task_id = str(uuid.uuid4())
        redis = FakeRedis()
        order = []

        async def claim(*args):
            return {"task_id": uuid.UUID(task_id), "attempts": 1}

        async def calculate(*args):
            return {
                "claim_id": "CLM-00000001",
                "status": "no_relationships",
                "relationships": [],
            }

        async def persist(*args):
            order.append(("persist", args))

        monkeypatch.setattr("claimsense.intelligence.worker.claim_task", claim)
        monkeypatch.setattr("claimsense.intelligence.worker._calculate_with_timeout", calculate)
        monkeypatch.setattr("claimsense.intelligence.worker.persist_result", persist)

        acknowledged = await process_message(
            redis,
            "relationship",
            "1-0",
            {
                "payload": json.dumps(
                    {
                        "task_id": task_id,
                        "agent_type": "relationship",
                        "correlation_id": "triage-1",
                        "schema_version": "1",
                    }
                )
            },
        )

        assert acknowledged
        assert order[0][0] == "persist"
        assert redis.calls[-1][0] == "ack"

    asyncio.run(run())


def test_worker_persists_retry_schedule_before_acknowledging(monkeypatch):
    async def run():
        task_id = str(uuid.uuid4())
        redis = FakeRedis()
        order = []

        async def claim(*args):
            return {
                "task_id": uuid.UUID(task_id),
                "attempts": 1,
                "agent_type": "leakage",
                "correlation_id": "triage-1",
            }

        async def calculate(*args):
            raise RuntimeError("internal detail is not returned")

        async def retry(task, error_code, max_attempts):
            order.append(("retry", error_code))
            return "queued"

        monkeypatch.setattr("claimsense.intelligence.worker.claim_task", claim)
        monkeypatch.setattr("claimsense.intelligence.worker._calculate_with_timeout", calculate)
        monkeypatch.setattr("claimsense.intelligence.worker.retry_or_finish", retry)

        assert await process_message(
            redis,
            "leakage",
            "4-0",
            {
                "payload": json.dumps(
                    {
                        "task_id": task_id,
                        "agent_type": "leakage",
                        "correlation_id": "triage-1",
                        "schema_version": "1",
                    }
                )
            },
        )
        assert order == [("retry", "RuntimeError")]
        assert redis.calls[-1][0] == "ack"

    asyncio.run(run())


def test_worker_sends_malformed_message_to_dead_letter_and_acks():
    async def run():
        redis = FakeRedis()

        invalid_json = await process_message(redis, "leakage", "2-0", {"payload": "not-json"})
        invalid_uuid = await process_message(
            redis,
            "leakage",
            "3-0",
            {
                "payload": json.dumps(
                    {
                        "task_id": "not-a-uuid",
                        "agent_type": "leakage",
                        "correlation_id": "triage-1",
                        "schema_version": "1",
                    }
                )
            },
        )
        assert invalid_json and invalid_uuid
        assert redis.calls[0][0] == "dead_letter"
        assert redis.calls[0][1][1]["error_code"] == "invalid_message"
        assert redis.calls[1][0] == "ack"
        assert redis.calls[2][0] == "dead_letter"
        assert redis.calls[3][0] == "ack"

    asyncio.run(run())


def test_stale_running_job_at_attempt_limit_is_durably_dead_lettered(monkeypatch):
    async def run():
        task_id = uuid.uuid4()

        class Transaction:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class Connection:
            def __init__(self):
                self.updates = []

            def transaction(self):
                return Transaction()

            async def fetchrow(self, query, *args):
                if query.startswith("SELECT *"):
                    return {
                        "task_id": task_id,
                        "agent_type": "leakage",
                        "status": "running",
                        "started_at": "stale",
                        "attempts": 2,
                    }
                raise AssertionError(f"Unexpected query: {query}")

            async def fetchval(self, query, *args):
                assert "timestamptz < now()" in query
                return True

            async def execute(self, query, *args):
                self.updates.append((query, args))

        class Acquire:
            def __init__(self, connection):
                self.connection = connection

            async def __aenter__(self):
                return self.connection

            async def __aexit__(self, *args):
                return False

        connection = Connection()

        class Pool:
            def acquire(self):
                return Acquire(connection)

        async def get_pool():
            return Pool()

        monkeypatch.setattr(jobs, "get_pool", get_pool)
        claimed = await jobs.claim_task(str(task_id), "leakage", 30, 2)

        assert claimed is None
        assert len(connection.updates) == 2
        assert "status='timed_out'" in connection.updates[0][0]
        assert "claim_intelligence_outbox_messages" in connection.updates[1][0]
        dead_letter = json.loads(connection.updates[1][1][-1])
        assert dead_letter["error_code"] == "worker_lost_after_retries"

    asyncio.run(run())
