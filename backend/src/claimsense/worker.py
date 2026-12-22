"""Redis Streams worker for durable, checkpointed triage jobs."""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from prometheus_client import start_http_server
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from claimsense.agent.graph import build_graph
from claimsense.database import close_pool, database_url
from claimsense.intelligence.jobs import queue_intelligence_tasks
from claimsense.jobs import (
    DEAD_LETTER_KEY,
    STREAM_KEY,
    append_event,
    approval_for_job,
    claim_job,
    dispatch_pending,
    finish_job,
    heartbeat,
    is_cancel_requested,
    retry_or_dead_letter,
)
from claimsense.observability import REGISTRY, record_graph_run, worker_trace_context
from claimsense.repositories import record_decision, record_requested_documents

GROUP = "claimsense-workers"
WORKER_ID = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
LEASE_SECONDS = int(os.getenv("WORKER_LEASE_SECONDS", "60"))
MAX_ATTEMPTS = int(os.getenv("WORKER_MAX_ATTEMPTS", "3"))
MAX_CONCURRENCY = max(1, int(os.getenv("WORKER_CONCURRENCY", "1")))


async def _heartbeat(job_id: str, stopped: asyncio.Event, redis: Redis) -> None:
    while not stopped.is_set():
        await redis.set(f"claimsense:worker:{WORKER_ID}", "active", ex=30)
        try:
            await asyncio.wait_for(stopped.wait(), timeout=max(1, LEASE_SECONDS // 3))
        except TimeoutError:
            if not await heartbeat(job_id, WORKER_ID, LEASE_SECONDS):
                return


async def _persist_graph_event(job_id: str, event_type: str, message: str, *, node: str | None = None,
                               payload: dict[str, Any] | None = None) -> None:
    await append_event(job_id, event_type, message, node=node, status="RUNNING", payload=payload)


async def process_message(redis: Redis, job_id: str, semaphore: asyncio.Semaphore) -> bool:
    async with semaphore:
        job = await claim_job(job_id, WORKER_ID, LEASE_SECONDS)
        if job is None:
            return False
        stopped = asyncio.Event()
        heartbeat_task = asyncio.create_task(_heartbeat(job_id, stopped, redis))
        flow_started = time.perf_counter()
        flow_outcome = "error"
        try:
            async with AsyncPostgresSaver.from_conn_string(database_url()) as checkpointer:
                await checkpointer.setup()
                graph = build_graph(checkpointer)
                config = {"configurable": {"thread_id": job["thread_id"]}}
                if job["work_type"] == "resume":
                    initial: Any = Command(resume=await approval_for_job(job_id))
                else:
                    initial = {"claim_id": job["claim_id"], "thread_id": job["thread_id"]}
                phase = "resume" if job["work_type"] == "resume" else "initial"
                with worker_trace_context(phase, str(job["job_id"])):
                    stream = graph.astream(initial, config=config, stream_mode="updates").__aiter__()
                    while True:
                        try:
                            update = await anext(stream)
                        except StopAsyncIteration:
                            break
                        for node, value in update.items():
                            labels = {
                                "load_claim": "Claim and policy loaded",
                                "screen_input": "Claimant evidence screened",
                                "fraud_check": "Fraud indicators computed",
                                "retrieve_clauses": "Policy clauses retrieved",
                                "assess": "Coverage and settlement assessed",
                                "validate_output": "Recommendation validated",
                                "approval_gate": "Waiting for handler approval",
                                "act": "Approved or follow-up action recorded",
                            }
                            await _persist_graph_event(job_id, "status", labels.get(node, "Triage stage completed"), node=node)
                            if node == "screen_input":
                                for code in value.get("guard_codes", []):
                                    await append_event(job_id, "guard", "Claimant evidence screening completed",
                                                       node=node, status="RUNNING", payload={"code": code})
                            if node == "retrieve_clauses":
                                for clause in value.get("clauses", []):
                                    await append_event(job_id, "evidence", "Policy clause retrieved", node=node,
                                                       status="RUNNING", payload={"clause_id": clause["clause_id"], "title": clause["title"]})
                        snapshot = await graph.aget_state(config)
                        if await is_cancel_requested(job_id) and snapshot.next:
                            await stream.aclose()
                            await finish_job(job_id, "CANCELLED", None, "Job cancelled at a safe graph boundary")
                            flow_outcome = "cancelled"
                            return True
                    snapshot = await graph.aget_state(config)
                result = snapshot.values.get("result")
                if not result:
                    raise RuntimeError("Triage graph completed without a result")
                result = dict(result, job_id=job_id)
                await record_decision(result, job["requested_by"])
                if result.get("status") == "info_requested":
                    await record_requested_documents(result["claim_id"], result.get("missing_documents", []))
                if result.get("status") == "awaiting_approval":
                    await finish_job(job_id, "AWAITING_APPROVAL", result, "Recommendation is waiting for handler approval")
                    flow_outcome = "awaiting_approval"
                else:
                    await finish_job(job_id, "COMPLETED", result, "Triage job completed")
                    flow_outcome = "completed"
                try:
                    await queue_intelligence_tasks(
                        result["claim_id"],
                        result,
                        str(job["job_id"]),
                    )
                except Exception as error:
                    # Specialists are optional; their scheduling must never fail core triage.
                    logging.getLogger(__name__).warning(
                        "Could not enqueue optional intelligence tasks (%s)",
                        type(error).__name__,
                    )
        except Exception as exc:
            await retry_or_dead_letter(job_id, WORKER_ID, type(exc).__name__, MAX_ATTEMPTS, redis)
        finally:
            record_graph_run(flow_outcome, time.perf_counter() - flow_started)
            stopped.set()
            await heartbeat_task
        return True


async def _ensure_group(redis: Redis) -> None:
    try:
        await redis.xgroup_create(STREAM_KEY, GROUP, id="0-0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def _handle_message(redis: Redis, message_id: str, fields: dict[str, str],
                          semaphore: asyncio.Semaphore) -> None:
    job_id = fields.get("job_id")
    if job_id and await process_message(redis, job_id, semaphore):
        await redis.xack(STREAM_KEY, GROUP, message_id)


async def run_worker() -> None:
    redis = Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    metrics_server, _ = start_http_server(
        int(os.getenv("PROMETHEUS_PORT", "9000")),
        addr="0.0.0.0",
        registry=REGISTRY,
    )
    try:
        await redis.ping()
        await _ensure_group(redis)
        while True:
            try:
                await redis.set(f"claimsense:worker:{WORKER_ID}", "active", ex=30)
                await dispatch_pending(redis)
                claimed = await redis.xautoclaim(STREAM_KEY, GROUP, WORKER_ID,
                                                  min_idle_time=LEASE_SECONDS * 1000, start_id="0-0", count=10)
                messages = claimed[1]
                if not messages:
                    batches = await redis.xreadgroup(GROUP, WORKER_ID, {STREAM_KEY: ">"}, count=10, block=1000)
                    messages = batches[0][1] if batches else []
                for message_id, fields in messages:
                    await _handle_message(redis, message_id, fields, semaphore)
            except Exception:
                await asyncio.sleep(1)
    finally:
        await redis.aclose()
        await close_pool()
        metrics_server.shutdown()
        metrics_server.server_close()


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()