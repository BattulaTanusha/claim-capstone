from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from claimsense.database import get_pool

_KPI_QUERY = """
WITH scoped_claims AS (
    SELECT claim_id
    FROM claims
    WHERE created_at >= $1 AND created_at < $2
)
SELECT
    count(*)::int AS total_claims,
    count(*) FILTER (WHERE d.decision = 'COVERED')::int AS covered,
    count(*) FILTER (WHERE d.decision = 'NEEDS_INFO')::int AS needs_info,
    count(*) FILTER (WHERE d.decision = 'REFER_SIU')::int AS siu_referrals,
    count(*) FILTER (WHERE d.decision = 'NOT_COVERED')::int AS not_covered
FROM scoped_claims c
LEFT JOIN LATERAL (
    SELECT decision
    FROM claim_decisions
    WHERE claim_id = c.claim_id
    ORDER BY updated_at DESC, created_at DESC
    LIMIT 1
) d ON TRUE
"""

_APPROVAL_QUERY = """
WITH scoped_claims AS (
    SELECT claim_id
    FROM claims
    WHERE created_at >= $1 AND created_at < $2
)
SELECT
    count(*) FILTER (WHERE a.approval_status = 'approved')::int AS approved,
    count(*) FILTER (WHERE a.approval_status = 'pending')::int AS pending_approval,
    count(*) FILTER (WHERE a.approval_status = 'rejected')::int AS rejected,
    count(*) FILTER (WHERE d.decision = 'NEEDS_INFO')::int AS awaiting_information
FROM scoped_claims c
LEFT JOIN LATERAL (
    SELECT decision, thread_id
    FROM claim_decisions
    WHERE claim_id = c.claim_id
    ORDER BY updated_at DESC, created_at DESC
    LIMIT 1
) d ON TRUE
LEFT JOIN claim_approvals a ON a.thread_id = d.thread_id
"""

_SETTLEMENT_QUERY = """
WITH scoped_claims AS (
    SELECT claim_id, product, claimed_amount
    FROM claims
    WHERE created_at >= $1 AND created_at < $2
)
SELECT
    c.product,
    COALESCE(sum(c.claimed_amount), 0)::float8 AS claimed_amount,
    COALESCE(
        sum(CASE WHEN a.approval_status = 'approved'
            THEN COALESCE(a.payout_override, d.payout_amount)
            ELSE 0 END),
        0
    )::float8 AS approved_settlement_amount
FROM scoped_claims c
LEFT JOIN LATERAL (
    SELECT decision_id, thread_id, payout_amount
    FROM claim_decisions
    WHERE claim_id = c.claim_id
    ORDER BY updated_at DESC, created_at DESC
    LIMIT 1
) d ON TRUE
LEFT JOIN claim_approvals a ON a.thread_id = d.thread_id
GROUP BY c.product
ORDER BY c.product
"""

_DAILY_QUERY = """
WITH days AS (
    SELECT generate_series($3::date, $4::date, interval '1 day')::date AS day
),
received AS (
    SELECT (created_at AT TIME ZONE $5)::date AS day, count(*)::int AS total
    FROM claims
    WHERE created_at >= $1 AND created_at < $2
    GROUP BY 1
),
completed AS (
    SELECT (completed_at AT TIME ZONE $5)::date AS day,
           count(DISTINCT claim_id)::int AS total
    FROM triage_jobs
    WHERE completed_at >= $1 AND completed_at < $2
      AND state IN ('COMPLETED', 'AWAITING_APPROVAL')
    GROUP BY 1
)
SELECT days.day, COALESCE(received.total, 0)::int AS received,
       COALESCE(completed.total, 0)::int AS completed
FROM days
LEFT JOIN received USING (day)
LEFT JOIN completed USING (day)
ORDER BY days.day
"""

_FRAUD_QUERY = """
WITH scoped_claims AS (
    SELECT claim_id
    FROM claims
    WHERE created_at >= $1 AND created_at < $2
),
latest_results AS (
    SELECT DISTINCT ON (j.claim_id) j.claim_id, j.result
    FROM triage_jobs j
    JOIN scoped_claims c USING (claim_id)
    WHERE j.result IS NOT NULL
      AND j.state IN ('COMPLETED', 'AWAITING_APPROVAL')
    ORDER BY j.claim_id, j.updated_at DESC
)
SELECT indicator.code, count(DISTINCT result.claim_id)::int AS total
FROM latest_results result
CROSS JOIN LATERAL jsonb_array_elements_text(
    CASE
        WHEN jsonb_typeof(result.result->'fraud_indicators') = 'array'
        THEN result.result->'fraud_indicators'
        ELSE '[]'::jsonb
    END
) AS indicator(code)
GROUP BY indicator.code
"""

_PRODUCT_COUNT_QUERY = """
SELECT product, count(*)::int AS total
FROM claims
WHERE created_at >= $1 AND created_at < $2
GROUP BY product
"""

_WEEKLY_RECEIVED_QUERY = """
SELECT count(*)::int
FROM claims
WHERE created_at >= $1 AND created_at < $2
"""

_CURRENT_APPROVAL_QUERY = """
WITH latest_decision AS (
    SELECT DISTINCT ON (claim_id) claim_id, thread_id
    FROM claim_decisions
    ORDER BY claim_id, updated_at DESC, created_at DESC
)
SELECT count(*) FILTER (WHERE a.approval_status = 'pending')::int AS pending_approval
FROM latest_decision d
LEFT JOIN claim_approvals a USING (thread_id)
"""

_SIU_DAILY_QUERY = """
SELECT (completed_at AT TIME ZONE $3)::date AS day,
       count(DISTINCT claim_id)::int AS total
FROM triage_jobs
WHERE completed_at >= $1 AND completed_at < $2
  AND state IN ('COMPLETED', 'AWAITING_APPROVAL')
  AND result->>'decision' = 'REFER_SIU'
GROUP BY 1
ORDER BY 1
"""

_LEAKAGE_QUERY = """
WITH scoped_claims AS (
    SELECT claim_id
    FROM claims
    WHERE created_at >= $1 AND created_at < $2
),
latest_results AS (
    SELECT DISTINCT ON (j.claim_id) j.claim_id, r.result
    FROM claim_intelligence_jobs j
    JOIN claim_leakage_results r USING (task_id)
    JOIN scoped_claims c USING (claim_id)
    WHERE j.agent_type = 'leakage'
    ORDER BY j.claim_id, j.requested_at DESC
)
SELECT
    count(*) FILTER (WHERE result->>'status' = 'completed')::int AS completed_results,
    count(*) FILTER (WHERE result->>'status' = 'completed'
        AND result->>'variance_type' = 'potential_overpayment')::int AS potential_overpayment,
    COALESCE(sum(abs((result->>'variance_amount')::numeric)) FILTER (
        WHERE result->>'status' = 'completed'
          AND result->>'variance_type' = 'potential_overpayment'
    ), 0)::float8 AS potential_overpayment_amount,
    count(*) FILTER (WHERE result->>'status' = 'completed'
        AND result->>'variance_type' = 'potential_underpayment')::int AS potential_underpayment,
    COALESCE(sum(abs((result->>'variance_amount')::numeric)) FILTER (
        WHERE result->>'status' = 'completed'
          AND result->>'variance_type' = 'potential_underpayment'
    ), 0)::float8 AS potential_underpayment_amount,
    count(*) FILTER (WHERE result->>'status' = 'completed'
        AND result->>'variance_type' NOT IN (
            'none', 'potential_overpayment', 'potential_underpayment'
        ))::int AS other
FROM latest_results
"""


async def get_dashboard_data(days: int, timezone_name: str) -> dict:
    if days not in {7, 15, 30}:
        raise ValueError("Dashboard range must be 7, 15, or 30 days")
    try:
        business_timezone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("Configured dashboard timezone is invalid") from error

    today = datetime.now(business_timezone).date()
    start_day = today - timedelta(days=days - 1)
    start_at = datetime.combine(start_day, time.min, business_timezone)
    end_at = datetime.combine(today + timedelta(days=1), time.min, business_timezone)
    week_start = today - timedelta(days=today.weekday())
    week_start_at = datetime.combine(week_start, time.min, business_timezone)
    pool = await get_pool()

    kpis = await pool.fetchrow(_KPI_QUERY, start_at, end_at)
    approval = await pool.fetchrow(_APPROVAL_QUERY, start_at, end_at)
    current_approval = await pool.fetchrow(_CURRENT_APPROVAL_QUERY)
    received_this_week = await pool.fetchval(_WEEKLY_RECEIVED_QUERY, week_start_at, end_at)
    settlements = await pool.fetch(_SETTLEMENT_QUERY, start_at, end_at)
    daily = await pool.fetch(
        _DAILY_QUERY,
        start_at,
        end_at,
        start_day,
        today,
        timezone_name,
    )
    fraud_rows = await pool.fetch(_FRAUD_QUERY, start_at, end_at)
    product_counts = await pool.fetch(_PRODUCT_COUNT_QUERY, start_at, end_at)
    siu_daily = await pool.fetch(_SIU_DAILY_QUERY, start_at, end_at, timezone_name)
    leakage = await pool.fetchrow(_LEAKAGE_QUERY, start_at, end_at)

    fraud_counts = {str(row["code"]): int(row["total"]) for row in fraud_rows}
    siu_by_day = {row["day"].isoformat(): int(row["total"]) for row in siu_daily}
    completed_leakage = int(leakage["completed_results"])
    return {
        "days": days,
        "timezone": timezone_name,
        "range": {"start": start_day.isoformat(), "end": today.isoformat()},
        "refreshed_at": datetime.now(business_timezone).isoformat(),
        "kpis": {
            "total_claims": int(kpis["total_claims"]),
            "covered": int(kpis["covered"]),
            "needs_info": int(kpis["needs_info"]),
            "siu_referrals": int(kpis["siu_referrals"]),
            "not_covered": int(kpis["not_covered"]),
        },
        "approval_status": {
            "approved": int(approval["approved"]),
            "pending_approval": int(approval["pending_approval"]),
            "current_pending_approval": int(current_approval["pending_approval"]),
            "rejected": int(approval["rejected"]),
            "awaiting_information": int(approval["awaiting_information"]),
        },
        "received_this_week": int(received_this_week),
        "settlement_by_product": [
            {
                "product": row["product"],
                "claimed_amount": float(row["claimed_amount"]),
                "approved_settlement_amount": float(row["approved_settlement_amount"]),
            }
            for row in settlements
        ],
        "claim_count_by_product": {
            str(row["product"]): int(row["total"]) for row in product_counts
        },
        "daily_trend": [
            {
                "date": row["day"].isoformat(),
                "received": int(row["received"]),
                "completed": int(row["completed"]),
                "siu_referrals": siu_by_day.get(row["day"].isoformat(), 0),
            }
            for row in daily
        ],
        "decision_distribution": {
            "covered": int(kpis["covered"]),
            "not_covered": int(kpis["not_covered"]),
            "needs_info": int(kpis["needs_info"]),
            "siu_referrals": int(kpis["siu_referrals"]),
        },
        "fraud_siu": {
            "indicators": {
                code: fraud_counts.get(code, 0)
                for code in ("a", "b", "c")
            },
            "siu_referrals": int(kpis["siu_referrals"]),
            "overlap_note": "Fraud indicator counts may overlap; they are not unique-claim totals.",
        },
        "leakage": {
            "available": completed_leakage > 0,
            "completed_results": completed_leakage,
            "potential_overpayment": int(leakage["potential_overpayment"]),
            "potential_overpayment_amount": float(leakage["potential_overpayment_amount"]),
            "potential_underpayment": int(leakage["potential_underpayment"]),
            "potential_underpayment_amount": float(leakage["potential_underpayment_amount"]),
            "other": int(leakage["other"]),
            "confirmed": None,
            "confirmation_tracking_available": False,
        },
    }
