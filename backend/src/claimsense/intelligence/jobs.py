from __future__ import annotations

import json
import os
import uuid
from hashlib import sha256
from typing import Any

from claimsense.database import get_pool

LEAKAGE_STREAM = "claimsense:intelligence:leakage"
RELATIONSHIP_STREAM = "claimsense:intelligence:relationship"
DEAD_LETTER_STREAM = "claimsense:intelligence:dead"
STREAM_BY_AGENT = {
    "leakage": LEAKAGE_STREAM,
    "relationship": RELATIONSHIP_STREAM,
}
RESULT_TABLE_BY_AGENT = {
    "leakage": "claim_leakage_results",
    "relationship": "claim_relationship_results",
}


def intelligence_enabled(agent_type: str) -> bool:
    variable = {
        "leakage": "ENABLE_LEAKAGE_AGENT",
        "relationship": "ENABLE_RELATIONSHIP_AGENT",
    }.get(agent_type)
    if variable is None:
        raise ValueError(f"Unknown intelligence agent: {agent_type}")
    return os.getenv(variable, "").strip().lower() in {"1", "true", "yes"}


def enabled_agents() -> dict[str, bool]:
    return {agent: intelligence_enabled(agent) for agent in STREAM_BY_AGENT}


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


async def queue_intelligence_tasks(
    claim_id: str,
    primary_result: dict[str, Any],
    correlation_id: str,
) -> dict[str, Any]:
    enabled = enabled_agents()
    if not any(enabled.values()):
        return await get_intelligence_status(claim_id, enabled=enabled)

    pool = await get_pool()
    version_row = await pool.fetchrow(
        """SELECT c.updated_at AS claim_updated_at, p.updated_at AS policy_updated_at
           FROM claims c JOIN policies p USING(policy_number) WHERE c.claim_id=$1""",
        claim_id,
    )
    if version_row is None:
        raise KeyError(claim_id)
    version_input = {
        "claim_updated_at": version_row["claim_updated_at"].isoformat(),
        "policy_updated_at": version_row["policy_updated_at"].isoformat(),
        "decision": primary_result.get("decision"),
        "payout_amount": primary_result.get("payout_amount"),
    }
    input_version = sha256(
        json.dumps(version_input, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    decision = primary_result.get("decision")
    if decision not in {"COVERED", "NOT_COVERED", "NEEDS_INFO", "REFER_SIU"}:
        raise ValueError("Core triage result has an invalid decision")
    payout = primary_result.get("payout_amount")
    if payout is not None:
        payout = int(payout)
        if payout < 0:
            raise ValueError("Core triage result has an invalid payout")

    async with pool.acquire() as connection, connection.transaction():
        for agent_type, is_enabled in enabled.items():
            if not is_enabled:
                continue
            task_id = uuid.uuid4()
            inserted = await connection.fetchval(
                """INSERT INTO claim_intelligence_jobs
                   (task_id,claim_id,agent_type,input_version,correlation_id,
                    primary_decision,primary_payout,status)
                   VALUES($1,$2,$3,$4,$5,$6,$7,'queued')
                   ON CONFLICT(claim_id,agent_type,input_version) DO NOTHING
                   RETURNING task_id""",
                task_id,
                claim_id,
                agent_type,
                input_version,
                correlation_id,
                decision,
                payout,
            )
            if inserted is not None:
                message_id = uuid.uuid4()
                message = {
                    "task_id": str(task_id),
                    "agent_type": agent_type,
                    "correlation_id": correlation_id,
                    "schema_version": "1",
                }
                await connection.execute(
                    """INSERT INTO claim_intelligence_outbox_messages
                       (message_id,task_id,agent_type,stream_name,payload)
                       VALUES($1,$2,$3,$4,$5::jsonb)""",
                    message_id,
                    task_id,
                    agent_type,
                    STREAM_BY_AGENT[agent_type],
                    json.dumps(message),
                )
    return await get_intelligence_status(claim_id, enabled=enabled)


async def latest_core_result(claim_id: str) -> tuple[str, dict[str, Any]] | None:
    pool = await get_pool()
    row = await pool.fetchrow(
        """SELECT job_id,result FROM triage_jobs
           WHERE claim_id=$1 AND result IS NOT NULL
           ORDER BY updated_at DESC LIMIT 1""",
        claim_id,
    )
    if row is None:
        return None
    result = _json(row["result"])
    return str(row["job_id"]), result


async def get_intelligence_status(
    claim_id: str,
    *,
    enabled: dict[str, bool] | None = None,
) -> dict[str, Any]:
    pool = await get_pool()
    if not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM claims WHERE claim_id=$1)", claim_id):
        raise KeyError(claim_id)
    enabled = enabled or enabled_agents()
    core_triage_available = await latest_core_result(claim_id) is not None
    agents: dict[str, dict[str, Any]] = {}
    for agent_type, result_table in RESULT_TABLE_BY_AGENT.items():
        row = None
        if enabled[agent_type]:
            row = await pool.fetchrow(
                f"""SELECT j.task_id,j.status,j.error_code,j.requested_at,j.completed_at,r.result
                    FROM claim_intelligence_jobs j
                    LEFT JOIN {result_table} r USING(task_id)
                    WHERE j.claim_id=$1 AND j.agent_type=$2
                    ORDER BY j.requested_at DESC LIMIT 1""",
                claim_id,
                agent_type,
            )
        agents[agent_type] = (
            {
                "task_id": str(row["task_id"]),
                "status": row["status"],
                "error_code": row["error_code"],
                "requested_at": row["requested_at"].isoformat(),
                "completed_at": row["completed_at"].isoformat() if row["completed_at"] else None,
                "result": _json(row["result"]) if row["result"] is not None else None,
            }
            if row
            else {
                "task_id": None,
                "status": "pending" if enabled[agent_type] else "disabled",
                "error_code": None,
                "requested_at": None,
                "completed_at": None,
                "result": None,
            }
        )
    return {
        "claim_id": claim_id,
        "enabled": enabled,
        "core_triage_available": core_triage_available,
        "agents": agents,
    }


async def dispatch_pending(redis: Any, agent_type: str, batch_size: int = 20) -> int:
    pool = await get_pool()
    published = 0
    async with pool.acquire() as connection, connection.transaction():
        rows = await connection.fetch(
            """SELECT message_id,stream_name,payload FROM claim_intelligence_outbox_messages
               WHERE agent_type=$1 AND status='pending' AND available_at<=now()
               ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT $2""",
            agent_type,
            batch_size,
        )
        for row in rows:
            message = _json(row["payload"])
            await redis.xadd(row["stream_name"], {"payload": json.dumps(message)})
            await connection.execute(
                """UPDATE claim_intelligence_outbox_messages
                   SET status='published',published_at=now(),attempts=attempts+1
                   WHERE message_id=$1""",
                row["message_id"],
            )
            published += 1
    return published


async def claim_task(
    task_id: str,
    agent_type: str,
    stale_after_seconds: int,
    max_attempts: int,
) -> dict[str, Any] | None:
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        row = await connection.fetchrow(
            "SELECT * FROM claim_intelligence_jobs WHERE task_id=$1 FOR UPDATE",
            uuid.UUID(task_id),
        )
        if row is None or row["agent_type"] != agent_type:
            return None
        if row["status"] != "queued":
            stale = (
                row["status"] == "running"
                and row["started_at"] is not None
                and await connection.fetchval(
                    "SELECT $1::timestamptz < now()-($2 * interval '1 second')",
                    row["started_at"],
                    stale_after_seconds,
                )
            )
            if not stale:
                return None
            if row["attempts"] >= max_attempts:
                await connection.execute(
                    """UPDATE claim_intelligence_jobs
                       SET status='timed_out',completed_at=now(),
                           error_code='worker_lost_after_retries'
                       WHERE task_id=$1""",
                    uuid.UUID(task_id),
                )
                await connection.execute(
                    """INSERT INTO claim_intelligence_outbox_messages
                       (message_id,task_id,agent_type,stream_name,payload)
                       VALUES($1,$2,$3,$4,$5::jsonb)""",
                    uuid.uuid4(),
                    uuid.UUID(task_id),
                    agent_type,
                    DEAD_LETTER_STREAM,
                    json.dumps(
                        {
                            "task_id": task_id,
                            "agent_type": agent_type,
                            "error_code": "worker_lost_after_retries",
                            "status": "timed_out",
                        }
                    ),
                )
                return None
        row = await connection.fetchrow(
            """UPDATE claim_intelligence_jobs
               SET status='running',attempts=attempts+1,started_at=now(),error_code=NULL
               WHERE task_id=$1 RETURNING *""",
            uuid.UUID(task_id),
        )
        return dict(row)


async def load_task_inputs(task_id: str, agent_type: str) -> dict[str, Any]:
    from claimsense.privacy import decrypt_json

    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction(readonly=True):
        task = await connection.fetchrow(
            """SELECT task_id,claim_id,primary_decision,primary_payout,correlation_id
               FROM claim_intelligence_jobs
               WHERE task_id=$1 AND agent_type=$2""",
            uuid.UUID(task_id),
            agent_type,
        )
        if task is None:
            raise KeyError(task_id)
        claim = await connection.fetchrow(
            """SELECT claim_id,policy_number,customer_id,product,claim_type,
                      incident_date,claimed_amount,details_ciphertext
               FROM claims WHERE claim_id=$1""",
            task["claim_id"],
        )
        if claim is None:
            raise KeyError(task["claim_id"])
        policy = await connection.fetchrow(
            """SELECT sum_insured,deductible FROM policies WHERE policy_number=$1""",
            claim["policy_number"],
        )
        if policy is None:
            raise KeyError(claim["policy_number"])
        details = decrypt_json(
            claim["details_ciphertext"],
            f"claim:{claim['claim_id']}:details",
        )
        claim_data: dict[str, Any] = {
            "claim_id": claim["claim_id"],
            "policy_number": claim["policy_number"],
            "customer_id": claim["customer_id"],
            "product": claim["product"],
            "claim_type": claim["claim_type"],
            "incident_date": claim["incident_date"].isoformat(),
            "claimed_amount": int(claim["claimed_amount"]),
        }
        for key in ("estimate", "items", "vehicle", "trip"):
            value = details.get(key)
            if key == "estimate" and isinstance(value, dict):
                claim_data[key] = {field: value.get(field) for field in ("parts", "labour")}
            elif key == "items" and isinstance(value, list):
                claim_data[key] = [
                    {field: item.get(field) for field in ("category", "amount")}
                    for item in value
                    if isinstance(item, dict)
                ]
            elif key == "vehicle" and isinstance(value, dict):
                claim_data[key] = {
                    field: value.get(field) for field in ("registration", "age_years")
                }
            elif key == "trip" and isinstance(value, dict):
                claim_data[key] = {"baggage_delay_hours": value.get("baggage_delay_hours")}

        inputs: dict[str, Any] = {
            "task_id": str(task["task_id"]),
            "claim": claim_data,
            "policy": {
                "sum_insured": int(policy["sum_insured"]),
                "deductible": int(policy["deductible"]),
            },
            "primary_decision": task["primary_decision"],
            "primary_payout": task["primary_payout"],
        }
        if agent_type == "relationship":
            rows = await connection.fetch(
                """SELECT claim_id,policy_number,customer_id,product,claim_type,incident_date,details_ciphertext
                   FROM claims
                   WHERE claim_id<>$1 AND (customer_id=$2 OR policy_number=$3 OR product='MOTOR')""",
                claim["claim_id"],
                claim["customer_id"],
                claim["policy_number"],
            )
            related_claims = []
            for row in rows:
                other_details = decrypt_json(
                    row["details_ciphertext"],
                    f"claim:{row['claim_id']}:details",
                )
                other_vehicle = other_details.get("vehicle")
                related_claims.append(
                    {
                        "claim_id": row["claim_id"],
                        "customer_id": row["customer_id"],
                        "policy_number": row["policy_number"],
                        "product": row["product"],
                        "claim_type": row["claim_type"],
                        "incident_date": row["incident_date"].isoformat(),
                        "vehicle": {
                            "registration": other_vehicle.get("registration")
                            if isinstance(other_vehicle, dict)
                            else None
                        },
                    }
                )
            history = await connection.fetch(
                """SELECT historical_claim_id,claim_date,claim_type
                   FROM claim_history WHERE customer_id=$1""",
                claim["customer_id"],
            )
            inputs["related_claims"] = related_claims
            inputs["history"] = [
                {
                    "claim_id": row["historical_claim_id"],
                    "customer_id": claim["customer_id"],
                    "date": row["claim_date"].isoformat(),
                    "claim_type": row["claim_type"],
                }
                for row in history
            ]
        return inputs


async def persist_result(task_id: str, agent_type: str, status: str, result: dict[str, Any]) -> None:
    pool = await get_pool()
    result_table = RESULT_TABLE_BY_AGENT[agent_type]
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute(
            f"""INSERT INTO {result_table}(task_id,result) VALUES($1,$2::jsonb)
                ON CONFLICT(task_id) DO UPDATE SET result=EXCLUDED.result,created_at=now()""",
            uuid.UUID(task_id),
            json.dumps(result),
        )
        await connection.execute(
            """UPDATE claim_intelligence_jobs
               SET status=$2,completed_at=now(),error_code=NULL
               WHERE task_id=$1""",
            uuid.UUID(task_id),
            status,
        )


async def retry_or_finish(
    task: dict[str, Any],
    error_code: str,
    max_attempts: int,
    *,
    timed_out: bool = False,
) -> str:
    pool = await get_pool()
    terminal_status = "timed_out" if timed_out else "failed"
    async with pool.acquire() as connection, connection.transaction():
        row = await connection.fetchrow(
            "SELECT attempts FROM claim_intelligence_jobs WHERE task_id=$1 FOR UPDATE",
            task["task_id"],
        )
        if row is None:
            return "missing"
        if row["attempts"] < max_attempts:
            delay = min(60, 2 ** max(0, row["attempts"] - 1))
            payload = {
                "task_id": str(task["task_id"]),
                "agent_type": task["agent_type"],
                "correlation_id": task["correlation_id"],
                "schema_version": "1",
            }
            await connection.execute(
                """UPDATE claim_intelligence_jobs
                   SET status='queued',started_at=NULL,error_code=$2
                   WHERE task_id=$1""",
                task["task_id"],
                error_code,
            )
            await connection.execute(
                """INSERT INTO claim_intelligence_outbox_messages
                   (message_id,task_id,agent_type,stream_name,payload,available_at)
                   VALUES($1,$2,$3,$4,$5::jsonb,now()+($6 * interval '1 second'))""",
                uuid.uuid4(),
                task["task_id"],
                task["agent_type"],
                STREAM_BY_AGENT[task["agent_type"]],
                json.dumps(payload),
                delay,
            )
            return "queued"
        await connection.execute(
            """UPDATE claim_intelligence_jobs
               SET status=$2,completed_at=now(),error_code=$3 WHERE task_id=$1""",
            task["task_id"],
            terminal_status,
            error_code,
        )
        await connection.execute(
            """INSERT INTO claim_intelligence_outbox_messages
               (message_id,task_id,agent_type,stream_name,payload)
               VALUES($1,$2,$3,$4,$5::jsonb)""",
            uuid.uuid4(),
            task["task_id"],
            task["agent_type"],
            DEAD_LETTER_STREAM,
            json.dumps(
                {
                    "task_id": str(task["task_id"]),
                    "agent_type": task["agent_type"],
                    "error_code": error_code,
                    "status": terminal_status,
                }
            ),
        )
    return terminal_status
