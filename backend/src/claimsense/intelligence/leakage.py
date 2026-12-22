from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from claimsense.intelligence.contracts import LeakageCheck, LeakageResult

RULE_VERSION = "leakage-v1"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _insufficient(claim_id: str, primary_payout: int | None, reason: str) -> LeakageResult:
    return LeakageResult(
        claim_id=claim_id,
        status="insufficient_data",
        primary_payout=primary_payout,
        independently_calculated_payout=None,
        variance_amount=None,
        variance_type="not_comparable",
        explanation=reason,
        generated_at=datetime.now(timezone.utc),
    )


def _independent_payout(claim: dict[str, Any], policy: dict[str, Any]) -> tuple[int, str] | None:
    product = claim.get("product")
    claim_type = claim.get("claim_type")
    cap = _number(policy.get("sum_insured"))
    if cap is None or cap < 0:
        return None

    if product == "MOTOR":
        if claim_type == "theft":
            eligible = cap
            deductible = 2500
            method = "IDV capped by the sum insured, less the motor deductible."
        else:
            estimate = claim.get("estimate")
            vehicle = claim.get("vehicle")
            if not isinstance(estimate, dict) or not isinstance(vehicle, dict):
                return None
            parts = _number(estimate.get("parts"))
            labour = _number(estimate.get("labour"))
            age = _number(vehicle.get("age_years"))
            if parts is None or labour is None or age is None or min(parts, labour, age) < 0:
                return None
            rate = 0 if age < 1 else 0.15 if age < 3 else 0.30 if age < 5 else 0.50
            eligible = min(parts - round(parts * rate) + labour, cap)
            deductible = 2500
            method = "Parts depreciation, labour exclusion from depreciation, sum-insured cap and motor deductible."
    elif product == "HOME":
        items = claim.get("items")
        if not isinstance(items, list) or not items:
            return None
        jewellery = 0.0
        other = 0.0
        for item in items:
            if not isinstance(item, dict):
                return None
            amount = _number(item.get("amount"))
            if amount is None or amount < 0:
                return None
            if item.get("category") == "jewellery":
                jewellery += amount
            else:
                other += amount
        eligible = min(other + min(jewellery, 50_000), cap)
        deductible = 5000
        method = "Jewellery sub-limit, sum-insured cap and home deductible."
    elif product == "TRAVEL":
        if claim_type == "baggage_delay":
            trip = claim.get("trip")
            hours = _number(trip.get("baggage_delay_hours")) if isinstance(trip, dict) else None
            if hours is None or hours < 12:
                return None
            eligible = 5000
            deductible = 0
            method = "Fixed baggage-delay benefit for a delay of at least 12 hours."
        elif claim_type in {"trip_cancellation", "medical_abroad"}:
            claimed_amount = _number(claim.get("claimed_amount"))
            if claimed_amount is None or claimed_amount < 0:
                return None
            eligible = min(claimed_amount, cap)
            deductible = 2000
            method = "Claimed amount capped by the sum insured, less the travel deductible."
        else:
            return None
    else:
        return None

    return max(round(eligible) - deductible, 0), method


def verify_leakage(
    claim: dict[str, Any],
    policy: dict[str, Any],
    primary_decision: str,
    primary_payout: int | None,
) -> LeakageResult:
    claim_id = str(claim.get("claim_id", ""))
    if primary_decision != "COVERED":
        return LeakageResult(
            claim_id=claim_id,
            status="not_applicable",
            primary_payout=primary_payout,
            independently_calculated_payout=None,
            variance_amount=None,
            variance_type="not_comparable",
            explanation="Payout comparison is limited to claims marked COVERED by core triage.",
            generated_at=datetime.now(timezone.utc),
        )

    calculated = _independent_payout(claim, policy)
    if calculated is None:
        return _insufficient(
            claim_id,
            primary_payout,
            "Required structured settlement fields are unavailable or unsupported.",
        )
    independently_calculated, method = calculated
    variance = (
        independently_calculated - primary_payout if primary_payout is not None else None
    )
    variance_type = (
        "not_comparable"
        if variance is None
        else "potential_underpayment"
        if variance > 0
        else "potential_overpayment"
        if variance < 0
        else "none"
    )
    check = LeakageCheck(
        name="independent_settlement",
        expected_amount=independently_calculated,
        primary_amount=primary_payout,
        passed=variance == 0 if variance is not None else None,
        explanation=method,
    )
    explanation = (
        "The independent structured calculation matches the primary payout."
        if variance == 0
        else "The independent structured calculation differs from the primary payout; handler review is required."
        if variance is not None
        else "The independent payout was calculated, but the primary payout is unavailable for comparison."
    )
    return LeakageResult(
        claim_id=claim_id,
        status="completed",
        primary_payout=primary_payout,
        independently_calculated_payout=independently_calculated,
        variance_amount=variance,
        variance_type=variance_type,
        checks=[check],
        rule_version=RULE_VERSION,
        explanation=explanation,
        generated_at=datetime.now(timezone.utc),
    )
