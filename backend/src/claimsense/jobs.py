"""PostgreSQL-backed triage jobs, event history and transactional outbox."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from claimsense.database import get_pool
from claimsense.privacy import decrypt_text, encrypt_text

STREAM_KEY = "claimsense:triage:jobs"
DEAD_LETTER_KEY = "claimsense:triage:dead"


class IdempotencyConflict(ValueError):
    pass


class JobConflict(ValueError):
    pass


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def approval_version(result: dict[str, Any], job_id: str) -> str:
    payload = {key: result.get(key) for key in ("claim_id", "decision", "payout_amount", "thread_id")}
    payload["job_id"] = job_id
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def create_job(claim_id: str, requested_by: str, idempotency_key: str) -> dict[str, Any]:
    pool = await get_pool()
    job_id = uuid.uuid4()
    async with pool.acquire() as connection, connection.transaction():
        inserted = await connection.fetchval(
            """INSERT INTO triage_jobs(job_id,claim_id,requested_by,idempotency_key,thread_id,state)
               VALUES($1,$2,$3,$4,$5,'QUEUED')
               ON CONFLICT(requested_by,idempotency_key) DO NOTHING RETURNING job_id""",
            job_id, claim_id, requested_by, idempotency_key, str(job_id),
        )
        if inserted is None:
            existing = await connection.fetchrow(
                "SELECT * FROM triage_jobs WHERE requested_by=$1 AND idempotency_key=$2",
                requested_by, idempotency_key,
            )
            if existing["claim_id"] != claim_id:
                raise IdempotencyConflict("Idempotency key was already used for another claim")
            return _job(existing)
        await connection.execute(
            """INSERT INTO triage_outbox_messages(message_id,job_id,work_type,payload)
               VALUES($1,$2,'triage',$3::jsonb)""",
            uuid.uuid4(), job_id, json.dumps({"job_id": str(job_id)}),
        )
        await connection.execute(
            """INSERT INTO triage_events(job_id,event_type,status,message,payload)
               VALUES($1,'status','QUEUED','Triage job queued',$2::jsonb)""",
            job_id, json.dumps({"job_id": str(job_id)}),
        )
        row = await connection.fetchrow("SELECT * FROM triage_jobs WHERE job_id=$1", job_id)
    return _job(row)


def _job(row: Any) -> dict[str, Any]:
    result = dict(row)
    result["job_id"] = str(result["job_id"])
    result["result"] = _json(result.get("result"))
    return result


async def get_job(job_id: str) -> dict[str, Any] | None:
    pool = await get_pool()
    row = await pool.fetchrow("SELECT * FROM triage_jobs WHERE job_id=$1", uuid.UUID(job_id))
    return _job(row) if row else None


async def get_job_by_thread(thread_id: str) -> dict[str, Any] | None:
    pool = await get_pool()
    row = await pool.fetchrow("SELECT * FROM triage_jobs WHERE thread_id=$1", thread_id)
    return _job(row) if row else None


async def events_after(job_id: str, event_id: int) -> list[dict[str, Any]]:
    pool = await get_pool()
    rows = await pool.fetch(
        """SELECT event_id,event_type,node,status,message,payload,created_at
           FROM triage_events WHERE job_id=$1 AND event_id>$2 ORDER BY event_id LIMIT 250""",
        uuid.UUID(job_id), event_id,
    )
    return [{**dict(row), "event_id": int(row["event_id"]), "payload": _json(row["payload"])} for row in rows]


async def append_event(job_id: str, event_type: str, message: str, *, node: str | None = None,
                       status: str | None = None, payload: dict[str, Any] | None = None) -> None:
    pool = await get_pool()
    await pool.execute(
        """INSERT INTO triage_events(job_id,event_type,node,status,message,payload)
           VALUES($1,$2,$3,$4,$5,$6::jsonb)""",
        uuid.UUID(job_id), event_type, node, status, message, json.dumps(payload or {}),
    )


async def dispatch_pending(redis: Any, batch_size: int = 20) -> int:
    pool = await get_pool()
    published = 0
    async with pool.acquire() as connection, connection.transaction():
        rows = await connection.fetch(
            """SELECT message_id,job_id,work_type,payload FROM triage_outbox_messages
               WHERE status='pending' AND available_at<=now()
               ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT $1""",
            batch_size,
        )
        for row in rows:
            fields = {"message_id": str(row["message_id"]), "job_id": str(row["job_id"]),
                      "work_type": row["work_type"], "payload": json.dumps(_json(row["payload"]))}
            await redis.xadd(STREAM_KEY, fields)
            await connection.execute(
                "UPDATE triage_outbox_messages SET status='published',published_at=now(),attempts=attempts+1 WHERE message_id=$1",
                row["message_id"],
            )
            published += 1
    return published


async def claim_job(job_id: str, worker_id: str, lease_seconds: int) -> dict[str, Any] | None:
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        row = await connection.fetchrow("SELECT * FROM triage_jobs WHERE job_id=$1 FOR UPDATE", uuid.UUID(job_id))
        if row is None:
            return None
        state = row["state"]
        lease_expired = row["lease_expires_at"] is None or row["lease_expires_at"] <= datetime.now(timezone.utc)
        if state not in {"QUEUED", "RESUME_QUEUED"} and not (state == "RUNNING" and lease_expired):
            return None
        work_type = "resume" if state == "RESUME_QUEUED" or row["work_type"] == "resume" else "triage"
        row = await connection.fetchrow(
            """UPDATE triage_jobs SET state='RUNNING',work_type=$2,attempts=attempts+1,
               lease_owner=$3,lease_expires_at=now()+($4 * interval '1 second'),updated_at=now()
               WHERE job_id=$1 RETURNING *""",
            uuid.UUID(job_id), work_type, worker_id, lease_seconds,
        )
        return {**_job(row), "work_type": work_type}


async def heartbeat(job_id: str, worker_id: str, lease_seconds: int) -> bool:
    pool = await get_pool()
    result = await pool.execute(
        """UPDATE triage_jobs SET lease_expires_at=now()+($3 * interval '1 second'),updated_at=now()
           WHERE job_id=$1 AND lease_owner=$2 AND state='RUNNING'""",
        uuid.UUID(job_id), worker_id, lease_seconds,
    )
    return result.endswith(" 1")


async def is_cancel_requested(job_id: str) -> bool:
    pool = await get_pool()
    return bool(await pool.fetchval("SELECT cancel_requested FROM triage_jobs WHERE job_id=$1", uuid.UUID(job_id)))


async def finish_job(job_id: str, state: str, result: dict[str, Any] | None, message: str) -> None:
    pool = await get_pool()
    payload = dict(result or {})
    if result and state == "AWAITING_APPROVAL":
        payload["approval_version"] = approval_version(result, job_id)
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute(
            """UPDATE triage_jobs SET state=$2,result=$3::jsonb,error_message=NULL,lease_owner=NULL,
               lease_expires_at=NULL,updated_at=now(),completed_at=CASE WHEN $2 IN ('COMPLETED','FAILED','CANCELLED') THEN now() ELSE NULL END
               WHERE job_id=$1""",
            uuid.UUID(job_id), state, json.dumps(payload) if result else None,
        )
        event_type = "decision" if result else "status"
        await connection.execute(
            """INSERT INTO triage_events(job_id,event_type,status,message,payload)
               VALUES($1,$2,$3,$4,$5::jsonb)""",
            uuid.UUID(job_id), event_type, state, message, json.dumps(payload),
        )
        if state == "AWAITING_APPROVAL":
            await connection.execute(
                """INSERT INTO triage_events(job_id,event_type,status,message,payload)
                   VALUES($1,'approval_required',$2,'Waiting for handler approval',$3::jsonb)""",
                uuid.UUID(job_id), state, json.dumps({"approval_version": payload.get("approval_version")}),
            )
        elif state in {"COMPLETED", "FAILED", "CANCELLED"}:
            await connection.execute(
                """INSERT INTO triage_events(job_id,event_type,status,message,payload)
                   VALUES($1,'done',$2,$3,$4::jsonb)""",
                uuid.UUID(job_id), state, message,
                json.dumps({"result_status": payload.get("status"), "stop_reason": payload.get("stop_reason")}),
            )


async def queue_approval(job_id: str, requested_by: str, expected_version: str,
                         approval: dict[str, Any], idempotency_key: str) -> str:
    pool = await get_pool()
    job_uuid = uuid.UUID(job_id)
    payload_hash = sha256(json.dumps(
        {"expected_version": expected_version, "approval": approval},
        sort_keys=True, separators=(",", ":"), default=str,
    ).encode()).hexdigest()
    async with pool.acquire() as connection, connection.transaction():
        job = await connection.fetchrow("SELECT * FROM triage_jobs WHERE job_id=$1 FOR UPDATE", job_uuid)
        if job is None or job["requested_by"] != requested_by:
            raise KeyError(job_id)
        if job["approval_idempotency_key"] is not None:
            if job["approval_idempotency_key"] == idempotency_key and job["approval_payload_hash"] == payload_hash:
                return job["state"]
            if job["approval_idempotency_key"] == idempotency_key:
                raise JobConflict("Idempotency key was reused with a different approval payload")
        result = _json(job["result"])
        if job["state"] != "AWAITING_APPROVAL" or not result:
            raise JobConflict("Job is not awaiting approval")
        if result.get("approval_version") != expected_version:
            raise JobConflict("Approval payload is stale; reload the recommendation")
        override = approval.get("payout_override")
        if override is not None:
            if result.get("decision") != "COVERED" or override < 0:
                raise JobConflict("Payout override is not valid for this recommendation")
            override = int(override)
            limit = await connection.fetchval(
                """SELECT p.sum_insured FROM policies p JOIN claims c USING(policy_number)
                   WHERE c.claim_id=$1""", job["claim_id"],
            )
            if override > float(limit):
                raise JobConflict("Payout override cannot exceed the policy sum insured")
        if (not approval["approve"] or override is not None and override != result.get("payout_amount")) and not approval.get("note", "").strip():
            raise JobConflict("A rejection or payout edit requires a note")
        status = "approved" if approval["approve"] else "rejected"
        encrypted_note = encrypt_text(approval.get("note", ""), f"approval:{job['thread_id']}:note")
        updated = await connection.fetchval(
            """UPDATE claim_approvals SET approval_status=$2,reviewer_id=$3,reviewer_note_ciphertext=$4,
               payout_override=$5,responded_at=now(),updated_at=now() WHERE thread_id=$1 AND approval_status='pending'
               RETURNING approval_id""",
            job["thread_id"], status, requested_by, encrypted_note, override,
        )
        if updated is None:
            raise JobConflict("Approval was already submitted")
        await connection.execute(
                """UPDATE triage_jobs SET state='RESUME_QUEUED',work_type='resume',
                    approval_idempotency_key=$2,approval_payload_hash=$3,updated_at=now()
                    WHERE job_id=$1""", job_uuid, idempotency_key, payload_hash,
        )
        await connection.execute(
            """INSERT INTO triage_outbox_messages(message_id,job_id,work_type,payload)
               VALUES($1,$2,'resume',$3::jsonb)""",
            uuid.uuid4(), job_uuid, json.dumps({"job_id": job_id}),
        )
        await connection.execute(
            """INSERT INTO audit_logs(audit_id,event_key,actor_id,event_type,entity_type,entity_id,details)
               VALUES(gen_random_uuid(),$1,$2,$3,'claim',$4,$5::jsonb) ON CONFLICT(event_key) DO NOTHING""",
            f"approval-request:{job['thread_id']}", requested_by, f"approval_{status}_queued",
            job["claim_id"], json.dumps({"job_id": job_id, "approval_version": expected_version,
                                         "payout_override": override}),
        )
        await connection.execute(
            """INSERT INTO triage_events(job_id,event_type,status,message,payload)
               VALUES($1,'status','RESUME_QUEUED','Handler response queued',$2::jsonb)""",
            job_uuid, json.dumps({"handler_action": status}),
        )
        return "RESUME_QUEUED"


async def approval_for_job(job_id: str) -> dict[str, Any]:
    pool = await get_pool()
    row = await pool.fetchrow(
        """SELECT j.thread_id,a.approval_status,a.reviewer_id,a.reviewer_note_ciphertext,
                  a.payout_override,a.responded_at
           FROM triage_jobs j JOIN claim_approvals a USING(thread_id) WHERE j.job_id=$1""",
        uuid.UUID(job_id),
    )
    if row is None:
        raise KeyError(job_id)
    return {"approve": row["approval_status"] == "approved", "reviewer": row["reviewer_id"],
            "note": decrypt_text(row["reviewer_note_ciphertext"], f"approval:{row['thread_id']}:note"),
            "payout_override": row["payout_override"],
            "approval_timestamp": row["responded_at"].isoformat() if row["responded_at"] else None}


async def cancel_job(job_id: str, requested_by: str) -> str:
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        row = await connection.fetchrow("SELECT * FROM triage_jobs WHERE job_id=$1 FOR UPDATE", uuid.UUID(job_id))
        if row is None or row["requested_by"] != requested_by:
            raise KeyError(job_id)
        if row["state"] in {"COMPLETED", "FAILED", "CANCELLED"}:
            return row["state"]
        if row["state"] == "RUNNING":
            await connection.execute("UPDATE triage_jobs SET cancel_requested=TRUE,updated_at=now() WHERE job_id=$1", uuid.UUID(job_id))
            state = "RUNNING"
            message = "Cancellation requested; it will stop at the next safe graph boundary"
        else:
            await connection.execute("UPDATE triage_jobs SET state='CANCELLED',completed_at=now(),updated_at=now() WHERE job_id=$1", uuid.UUID(job_id))
            state = "CANCELLED"
            message = "Triage job cancelled before execution resumed"
        await connection.execute(
            "INSERT INTO triage_events(job_id,event_type,status,message) VALUES($1,'status',$2,$3)",
            uuid.UUID(job_id), state, message,
        )
        if state == "CANCELLED":
            await connection.execute(
                "INSERT INTO triage_events(job_id,event_type,status,message,payload) VALUES($1,'done','CANCELLED',$2,'{}'::jsonb)",
                uuid.UUID(job_id), message,
            )
        return state


async def retry_or_dead_letter(job_id: str, worker_id: str, error: str, max_attempts: int,
                               dead_letter_stream: Any) -> str:
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        job = await connection.fetchrow("SELECT * FROM triage_jobs WHERE job_id=$1 FOR UPDATE", uuid.UUID(job_id))
        if job is None:
            return "missing"
        if job["attempts"] >= max_attempts:
            state = "FAILED"
            safe_error = "Triage failed after the configured retry limit"
            await connection.execute(
                "UPDATE triage_jobs SET state='FAILED',error_message=$2,lease_owner=NULL,lease_expires_at=NULL,completed_at=now(),updated_at=now() WHERE job_id=$1",
                uuid.UUID(job_id), safe_error,
            )
            await connection.execute(
                "INSERT INTO triage_dead_letters(dead_letter_id,job_id,work_type,attempts,error_message) VALUES($1,$2,$3,$4,$5)",
                uuid.uuid4(), uuid.UUID(job_id), job["work_type"], job["attempts"], safe_error,
            )
            await dead_letter_stream.xadd(DEAD_LETTER_KEY, {"job_id": job_id, "attempts": str(job["attempts"]), "error": safe_error})
        else:
            state = "RESUME_QUEUED" if job["work_type"] == "resume" else "QUEUED"
            delay = min(60, 2 ** max(0, job["attempts"] - 1))
            await connection.execute(
                "UPDATE triage_jobs SET state=$2,lease_owner=NULL,lease_expires_at=NULL,updated_at=now() WHERE job_id=$1",
                uuid.UUID(job_id), state,
            )
            await connection.execute(
                """INSERT INTO triage_outbox_messages(message_id,job_id,work_type,payload,available_at)
                   VALUES($1,$2,$3,$4::jsonb,now()+($5 * interval '1 second'))""",
                uuid.uuid4(), uuid.UUID(job_id), job["work_type"], json.dumps({"job_id": job_id}), delay,
            )
        await connection.execute(
            """INSERT INTO triage_events(job_id,event_type,status,message,payload)
               VALUES($1,'error',$2,$3,$4::jsonb)""",
            uuid.UUID(job_id), state,
            "Triage attempt failed; retry scheduled" if state != "FAILED" else "Triage failed after the configured retry limit",
            json.dumps({"retryable": state != "FAILED"}),
        )
        if state == "FAILED":
            await connection.execute(
                """INSERT INTO triage_events(job_id,event_type,status,message,payload)
                   VALUES($1,'done','FAILED','Triage job failed',$2::jsonb)""",
                uuid.UUID(job_id), json.dumps({"result_status":"failed"}),
            )
    return state


async def job_metrics() -> dict[str, Any]:
    pool = await get_pool()
    rows = await pool.fetch("SELECT state,count(*) AS count FROM triage_jobs GROUP BY state")
    totals = await pool.fetchrow(
        """SELECT count(*) FILTER (WHERE result IS NOT NULL) AS triage_runs,
                  COALESCE(sum((result->>'tokens')::bigint),0) AS tokens,
                  COALESCE(sum((result->>'cost_usd')::numeric),0) AS cost_usd,
                  percentile_cont(0.50) WITHIN GROUP (ORDER BY (result->>'latency_ms')::numeric)
                      FILTER (WHERE result IS NOT NULL) AS latency_ms_p50,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY (result->>'latency_ms')::numeric)
                      FILTER (WHERE result IS NOT NULL) AS latency_ms_p95
           FROM triage_jobs"""
    )
    return {"job_states": {row["state"].lower(): row["count"] for row in rows},
            "triage_runs": totals["triage_runs"], "tokens": totals["tokens"],
            "cost_usd": float(totals["cost_usd"]), "latency_ms_p50": totals["latency_ms_p50"] or 0,
            "latency_ms_p95": totals["latency_ms_p95"] or 0}