"""PostgreSQL repositories for normalized ClaimSense application data."""
from __future__ import annotations

import json
from datetime import date
from typing import Any

import asyncpg

from claimsense.database import get_pool
from claimsense.privacy import decrypt_json, decrypt_text, encrypt_text


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _claim(row: asyncpg.Record) -> dict:
    claim = {
        "claim_id": row["claim_id"], "policy_number": row["policy_number"],
        "customer_id": row["customer_id"], "product": row["product"],
        "claim_type": row["claim_type"], "incident_date": _iso(row["incident_date"]),
        "reported_date": _iso(row["reported_date"]), "status": row["status"],
        "created_at": _iso(row["created_at"]), "updated_at": _iso(row["updated_at"]),
        "claimed_amount": float(row["claimed_amount"]),
        "claimant_statement": decrypt_text(row["claimant_statement_ciphertext"], f"claim:{row['claim_id']}:statement"),
        "documents_received": list(row["documents_received"] or []),
    }
    claim.update(decrypt_json(row["details_ciphertext"], f"claim:{row['claim_id']}:details"))
    return claim


def _policy(row: asyncpg.Record) -> dict:
    return {
        "policy_number": row["policy_number"], "customer_id": row["customer_id"],
        "product": row["product"], "inception_date": _iso(row["inception_date"]),
        "expiry_date": _iso(row["expiry_date"]), "sum_insured": float(row["sum_insured"]),
        "deductible": float(row["deductible"]), "currency": row["currency"].strip(),
    }


async def get_customer(customer_id: str) -> dict:
    pool = await get_pool()
    row = await pool.fetchrow("SELECT * FROM customers WHERE customer_id=$1", customer_id)
    if row is None:
        raise KeyError(customer_id)
    return {"customer_id": customer_id, **{
        field: decrypt_text(row[f"{field}_ciphertext"], f"customer:{customer_id}:{field}")
        for field in ("name", "city", "email", "phone", "pan", "aadhaar")
    }}


async def list_open_claims() -> list[dict]:
    pool = await get_pool()
    rows = await pool.fetch("""SELECT c.*,
        c.created_at AS received_at,
        ARRAY(SELECT d.document_type FROM claim_documents d
            WHERE d.claim_id=c.claim_id AND d.document_status='received' ORDER BY d.document_type) AS documents_received,
        latest_decision.decision AS latest_decision,
        COALESCE(a.approval_status, 'not_reviewed') AS approval_status,
        latest_job.completed_at AS processed_at,
        COALESCE(latest_job.result->'fraud_indicators', '[]'::jsonb) AS fraud_indicators,
        latest_leakage.result->>'variance_type' AS leakage_type
        FROM claims c
        LEFT JOIN LATERAL (
            SELECT d.decision, d.thread_id
            FROM claim_decisions d
            WHERE d.claim_id=c.claim_id
            ORDER BY d.updated_at DESC, d.created_at DESC LIMIT 1
        ) latest_decision ON TRUE
        LEFT JOIN claim_approvals a ON a.thread_id=latest_decision.thread_id
        LEFT JOIN LATERAL (
            SELECT j.completed_at, j.result
            FROM triage_jobs j
            WHERE j.claim_id=c.claim_id AND j.result IS NOT NULL
            ORDER BY j.updated_at DESC LIMIT 1
        ) latest_job ON TRUE
        LEFT JOIN LATERAL (
            SELECT r.result
            FROM claim_intelligence_jobs j
            JOIN claim_leakage_results r USING (task_id)
            WHERE j.claim_id=c.claim_id AND j.agent_type='leakage'
            ORDER BY j.requested_at DESC LIMIT 1
        ) latest_leakage ON TRUE
        WHERE lower(c.status) IN ('open', 'submitted', 'under_review')
          AND COALESCE(a.approval_status, 'not_reviewed') <> 'approved'
        ORDER BY c.claim_id""")
    claims = []
    for row in rows:
        claim = _claim(row)
        indicators = row["fraud_indicators"]
        if isinstance(indicators, str):
            indicators = json.loads(indicators)
        claim.update({
            "received_at": _iso(row["received_at"]),
            "latest_decision": row["latest_decision"],
            "approval_status": row["approval_status"],
            "processed_at": _iso(row["processed_at"]),
            "fraud_indicators": indicators if isinstance(indicators, list) else [],
            "leakage_type": row["leakage_type"],
        })
        claims.append(claim)
    return claims


async def get_claim(claim_id: str) -> dict:
    pool = await get_pool()
    row = await pool.fetchrow("""SELECT c.*, ARRAY(SELECT d.document_type FROM claim_documents d
        WHERE d.claim_id=c.claim_id AND d.document_status='received' ORDER BY d.document_type) AS documents_received
        FROM claims c WHERE c.claim_id=$1""", claim_id)
    if row is None:
        raise KeyError(claim_id)
    return _claim(row)


async def get_policy(policy_number: str) -> dict:
    pool = await get_pool()
    row = await pool.fetchrow("SELECT * FROM policies WHERE policy_number=$1", policy_number)
    if row is None:
        raise KeyError(policy_number)
    return _policy(row)


async def get_claim_history(customer_id: str, before_date: str | None = None) -> list[dict]:
    pool = await get_pool()
    if isinstance(before_date, str):
        before_date = date.fromisoformat(before_date)
    rows = await pool.fetch("""SELECT * FROM claim_history WHERE customer_id=$1
        AND ($2::date IS NULL OR claim_date < $2::date) ORDER BY claim_date""", customer_id, before_date)
    return [{"customer_id": row["customer_id"], "claim_id": row["historical_claim_id"],
             "date": _iso(row["claim_date"]), "type": row["claim_type"], "amount": float(row["amount"]),
             "status": row["status"]} for row in rows]


async def record_decision(result: dict, actor_id: str = "claimsense") -> None:
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute("""INSERT INTO claim_decisions
            (decision_id, claim_id, thread_id, decision, payout_amount, primary_clause, cited_clauses,
             missing_documents, payout_breakdown, rationale, decision_status, guard_codes)
            VALUES (gen_random_uuid(), $1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9,$10,$11)
            ON CONFLICT (thread_id) DO UPDATE SET decision=$3,payout_amount=$4,primary_clause=$5,
            cited_clauses=$6,missing_documents=$7,payout_breakdown=$8::jsonb,rationale=$9,
            decision_status=$10,guard_codes=$11,updated_at=now()""",
            result["claim_id"], result["thread_id"], result["decision"], result.get("payout_amount", 0),
            result.get("primary_clause", ""), result.get("cited_clauses", []), result.get("missing_documents", []),
            json.dumps(result.get("payout_breakdown", {})), result.get("rationale", ""), result.get("status", ""), result.get("guard_codes", []))
        event_key = f"decision:{result['thread_id']}"
        await connection.execute("""INSERT INTO audit_logs
            (audit_id,event_key,actor_id,event_type,entity_type,entity_id,details)
            VALUES (gen_random_uuid(),$1,$2,'decision_recorded','claim',$3,$4::jsonb)
            ON CONFLICT (event_key) DO NOTHING""", event_key, actor_id, result["claim_id"], json.dumps({"thread_id": result["thread_id"], "decision": result.get("decision")}))
        if result.get("status") == "awaiting_approval":
            await connection.execute("""INSERT INTO claim_approvals
                (approval_id,decision_id,claim_id,thread_id,approval_status,reviewer_note_ciphertext,requested_by)
                SELECT gen_random_uuid(),decision_id,claim_id,thread_id,'pending',$3,$2
                FROM claim_decisions WHERE thread_id=$1
                ON CONFLICT (thread_id) DO NOTHING""", result["thread_id"], actor_id,
                encrypt_text("", f"approval:{result['thread_id']}:note"))


async def record_approval(thread_id: str, claim_id: str, approval: dict) -> None:
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        decision_id = await connection.fetchval("SELECT decision_id FROM claim_decisions WHERE thread_id=$1", thread_id)
        if decision_id is None:
            return
        status = "approved" if approval["approve"] else "rejected"
        await connection.execute("""INSERT INTO claim_approvals
            (approval_id,decision_id,claim_id,thread_id,approval_status,reviewer_id,reviewer_note_ciphertext,payout_override,requested_by,responded_at)
            VALUES (gen_random_uuid(),$1,$2,$3,$4,$5,$6,$7,$5,now())
            ON CONFLICT (thread_id) DO UPDATE SET approval_status=$4,reviewer_id=$5,reviewer_note_ciphertext=$6,
            payout_override=$7,responded_at=now(),updated_at=now()""",
            decision_id, claim_id, thread_id, status, approval["reviewer"],
            encrypt_text(approval.get("note", ""), f"approval:{thread_id}:note"), approval.get("payout_override"))
        await connection.execute("""INSERT INTO audit_logs
            (audit_id,event_key,actor_id,event_type,entity_type,entity_id,details)
            VALUES (gen_random_uuid(),$1,$2,$3,'claim',$4,$5::jsonb) ON CONFLICT (event_key) DO NOTHING""",
            f"approval:{thread_id}", approval["reviewer"], f"approval_{status}", claim_id,
            json.dumps({"thread_id": thread_id, "payout_override": approval.get("payout_override")}))


async def record_requested_documents(claim_id: str, document_types: list[str]) -> None:
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        for document_type in document_types:
            await connection.execute("""INSERT INTO claim_documents
                (claim_document_id,claim_id,document_type,document_status)
                VALUES (gen_random_uuid(),$1,$2,'requested')
                ON CONFLICT (claim_id,document_type) DO UPDATE SET
                document_status='requested',updated_at=now()""", claim_id, document_type)
            await connection.execute("""INSERT INTO audit_logs
                (audit_id,event_key,actor_id,event_type,entity_type,entity_id,details)
                VALUES (gen_random_uuid(),$1,'claimsense','documents_requested','claim',$2,$3::jsonb)
                ON CONFLICT (event_key) DO NOTHING""", f"documents:{claim_id}:{document_type}", claim_id,
                json.dumps({"document_type": document_type}))


async def get_claim_decisions(claim_id: str) -> list[dict]:
    pool = await get_pool()
    rows = await pool.fetch("""SELECT d.*, a.approval_status, a.reviewer_id, a.reviewer_note_ciphertext
        FROM claim_decisions d LEFT JOIN claim_approvals a USING (thread_id)
        WHERE d.claim_id=$1 ORDER BY d.created_at DESC""", claim_id)
    return [{"decision": row["decision"], "payout_amount": float(row["payout_amount"]),
             "primary_clause": row["primary_clause"], "approved_by": row["reviewer_id"],
             "reviewer_note": decrypt_text(row["reviewer_note_ciphertext"], f"approval:{row['thread_id']}:note") if row["reviewer_note_ciphertext"] else None,
             "approval_status": row["approval_status"],
             "processing_status": row["decision_status"],
             "rationale": row["rationale"],
             "missing_documents": list(row["missing_documents"] or []),
             "payout_breakdown": json.loads(row["payout_breakdown"]) if isinstance(row["payout_breakdown"], str) else row["payout_breakdown"],
             "thread_id": row["thread_id"]} for row in rows]