import asyncio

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