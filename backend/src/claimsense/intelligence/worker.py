from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import time
import uuid
from typing import Any

from prometheus_client import start_http_server
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from claimsense.database import close_pool
from claimsense.intelligence.contracts import IntelligenceTaskMessage
from claimsense.intelligence.jobs import (
    DEAD_LETTER_STREAM,
    LEAKAGE_STREAM,
    RELATIONSHIP_STREAM,
    claim_task,
    dispatch_pending,
    load_task_inputs,
    persist_result,
    retry_or_finish,
)
from claimsense.intelligence.leakage import verify_leakage
from claimsense.intelligence.relationships import discover_relationships
from claimsense.observability import (
    INTELLIGENCE_TASK_DURATION,
    INTELLIGENCE_TASKS,
    LEAKAGE_VARIANCE_ABS_INR,
    LEAKAGE_VARIANCE_COUNT,
    REGISTRY,
    RELATIONSHIP_MATCHES_PER_CLAIM,
)

logger = logging.getLogger(__name__)
STREAM_BY_AGENT = {
    "leakage": LEAKAGE_STREAM,
    "relationship": RELATIONSHIP_STREAM,
}
TASK_TIMEOUT_SECONDS = max(1, int(os.getenv("INTELLIGENCE_TASK_TIMEOUT_SECONDS", "8")))
MAX_ATTEMPTS = max(1, int(os.getenv("INTELLIGENCE_MAX_ATTEMPTS", "2")))
STALE_AFTER_SECONDS = TASK_TIMEOUT_SECONDS + 30
WORKER_ID = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"


def _enabled(agent_type: str) -> bool:
    name = "ENABLE_LEAKAGE_AGENT" if agent_type == "leakage" else "ENABLE_RELATIONSHIP_AGENT"
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes"}


def _record_result(agent_type: str, status: str, duration: float, result: dict[str, Any] | None) -> None:
    INTELLIGENCE_TASKS.labels(agent=agent_type, status=status).inc()
    INTELLIGENCE_TASK_DURATION.labels(agent=agent_type).observe(duration)
    if agent_type == "leakage" and result and result.get("status") == "completed":
        variance = result.get("variance_amount")
        LEAKAGE_VARIANCE_COUNT.labels(
            variance_type=str(result.get("variance_type", "not_comparable"))
        ).inc()
        if isinstance(variance, (int, float)):
            LEAKAGE_VARIANCE_ABS_INR.observe(abs(variance))
    if agent_type == "relationship" and result:
        RELATIONSHIP_MATCHES_PER_CLAIM.observe(len(result.get("relationships", [])))


def _calculate(agent_type: str, inputs: dict[str, Any]) -> dict[str, Any]:
    if agent_type == "leakage":
        result = verify_leakage(
            inputs["claim"],
            inputs["policy"],
            inputs["primary_decision"],
            inputs["primary_payout"],
        )
    else:
        result = discover_relationships(
            inputs["claim"],
            inputs["related_claims"],
            inputs["history"],
        )
    return result.model_dump(mode="json")


async def _calculate_with_timeout(agent_type: str, task_id: str) -> dict[str, Any]:
    async def calculate() -> dict[str, Any]:
        inputs = await load_task_inputs(task_id, agent_type)
        return await asyncio.to_thread(_calculate, agent_type, inputs)

    return await asyncio.wait_for(calculate(), timeout=TASK_TIMEOUT_SECONDS)


async def process_message(
    redis: Redis,
    agent_type: str,
    message_id: str,
    fields: dict[str, str],
) -> bool:
    try:
        payload = json.loads(fields["payload"])
        message = IntelligenceTaskMessage.model_validate(payload)
    except (KeyError, json.JSONDecodeError, ValueError):
        logger.warning("Discarding malformed %s intelligence stream message", agent_type)
        await redis.xadd(
            DEAD_LETTER_STREAM,
            {"error_code": "invalid_message", "agent_type": agent_type},
        )
        await redis.xack(STREAM_BY_AGENT[agent_type], f"claimsense-{agent_type}-workers", message_id)
        INTELLIGENCE_TASKS.labels(agent=agent_type, status="failed").inc()
        return True

    if message.agent_type != agent_type:
        logger.warning("Discarding intelligence message from the wrong worker stream")
        await redis.xadd(
            DEAD_LETTER_STREAM,
            {"error_code": "agent_type_mismatch", "agent_type": agent_type},
        )
        await redis.xack(STREAM_BY_AGENT[agent_type], f"claimsense-{agent_type}-workers", message_id)
        INTELLIGENCE_TASKS.labels(agent=agent_type, status="failed").inc()
        return True

    task_id = str(message.task_id)
    task = await claim_task(
        task_id,
        agent_type,
        STALE_AFTER_SECONDS,
        MAX_ATTEMPTS,
    )
    if task is None:
        await redis.xack(STREAM_BY_AGENT[agent_type], f"claimsense-{agent_type}-workers", message_id)
        return True

    started = time.perf_counter()
    result: dict[str, Any] | None = None
    try:
        result = await _calculate_with_timeout(agent_type, task_id)
    except TimeoutError:
        status = await retry_or_finish(
            task,
            "task_timeout",
            MAX_ATTEMPTS,
            timed_out=True,
        )
        _record_result(agent_type, status, time.perf_counter() - started, None)
    except Exception as error:
        error_code = type(error).__name__
        logger.warning("Intelligence %s task failed (%s)", agent_type, error_code)
        status = await retry_or_finish(task, error_code, MAX_ATTEMPTS)
        _record_result(agent_type, status, time.perf_counter() - started, None)
    else:
        status = result["status"]
        await persist_result(task_id, agent_type, status, result)
        _record_result(agent_type, status, time.perf_counter() - started, result)

    await redis.xack(STREAM_BY_AGENT[agent_type], f"claimsense-{agent_type}-workers", message_id)
    return True


async def _ensure_group(redis: Redis, agent_type: str) -> None:
    try:
        await redis.xgroup_create(
            STREAM_BY_AGENT[agent_type],
            f"claimsense-{agent_type}-workers",
            id="0-0",
            mkstream=True,
        )
    except ResponseError as error:
        if "BUSYGROUP" not in str(error):
            raise


async def run_worker(agent_type: str) -> None:
    if agent_type not in STREAM_BY_AGENT:
        raise ValueError(f"Unknown intelligence agent: {agent_type}")
    redis = Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"), decode_responses=True)
    metrics_server, _ = start_http_server(
        int(os.getenv("PROMETHEUS_PORT", "9001")),
        addr="0.0.0.0",
        registry=REGISTRY,
    )
    stream = STREAM_BY_AGENT[agent_type]
    group = f"claimsense-{agent_type}-workers"
    try:
        await redis.ping()
        if _enabled(agent_type):
            await _ensure_group(redis, agent_type)
        while True:
            if not _enabled(agent_type):
                await asyncio.sleep(5)
                continue
            try:
                await dispatch_pending(redis, agent_type)
                claimed = await redis.xautoclaim(
                    stream,
                    group,
                    WORKER_ID,
                    min_idle_time=STALE_AFTER_SECONDS * 1000,
                    start_id="0-0",
                    count=10,
                )
                messages = claimed[1]
                if not messages:
                    batches = await redis.xreadgroup(
                        group,
                        WORKER_ID,
                        {stream: ">"},
                        count=10,
                        block=1000,
                    )
                    messages = batches[0][1] if batches else []
                for message_id, fields in messages:
                    await process_message(redis, agent_type, message_id, fields)
            except Exception as error:
                logger.warning(
                    "Intelligence %s worker loop failed (%s)",
                    agent_type,
                    type(error).__name__,
                )
                await asyncio.sleep(1)
    finally:
        await redis.aclose()
        await close_pool()
        metrics_server.shutdown()
        metrics_server.server_close()


def main() -> None:
    import sys

    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m claimsense.intelligence.worker <leakage|relationship>")
    asyncio.run(run_worker(sys.argv[1]))


if __name__ == "__main__":
    main()
