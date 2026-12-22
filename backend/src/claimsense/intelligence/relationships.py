from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any

from claimsense.intelligence.contracts import (
    ClaimRelationship,
    RelationshipResult,
)

RULE_VERSION = "relationship-v1"
TIME_WINDOWS_DAYS = (30, 90)


def _normalized_registration(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _time_gap(left: Any, right: Any) -> int | None:
    left_date, right_date = _as_date(left), _as_date(right)
    if left_date is None or right_date is None:
        return None
    return abs((left_date - right_date).days)


def discover_relationships(
    claim: dict[str, Any],
    related_claims: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> RelationshipResult:
    claim_id = str(claim.get("claim_id", ""))
    customer_id = claim.get("customer_id")
    policy_number = claim.get("policy_number")
    product = claim.get("product")
    incident_date = claim.get("incident_date")
    target_vehicle = claim.get("vehicle")
    target_registration = (
        _normalized_registration(target_vehicle.get("registration"))
        if isinstance(target_vehicle, dict)
        else ""
    )
    matches: dict[str, dict[str, Any]] = {}

    for candidate in related_claims:
        related_id = candidate.get("claim_id")
        if not isinstance(related_id, str) or not related_id or related_id == claim_id:
            continue
        matched_fields: set[str] = set()
        checked_fields: set[str] = set()
        relationship_types: set[str] = set()
        if customer_id and candidate.get("customer_id"):
            checked_fields.add("customer_id")
            if candidate["customer_id"] == customer_id:
                matched_fields.add("customer_id")
                relationship_types.add("same_customer")
        if policy_number and candidate.get("policy_number"):
            checked_fields.add("policy_number")
            if candidate["policy_number"] == policy_number:
                matched_fields.add("policy_number")
                relationship_types.add("same_policy")
        candidate_vehicle = candidate.get("vehicle")
        candidate_registration = (
            _normalized_registration(candidate_vehicle.get("registration"))
            if isinstance(candidate_vehicle, dict)
            else ""
        )
        if (
            product == "MOTOR"
            and candidate.get("product") == "MOTOR"
            and target_registration
            and candidate_registration == target_registration
        ):
            checked_fields.add("vehicle.registration")
            matched_fields.add("vehicle.registration")
            relationship_types.add("same_vehicle")
        elif (
            product == "MOTOR"
            and candidate.get("product") == "MOTOR"
            and target_registration
            and candidate_registration
        ):
            checked_fields.add("vehicle.registration")
        if not matched_fields:
            continue
        gap = _time_gap(incident_date, candidate.get("incident_date"))
        if gap is not None:
            window = next((days for days in TIME_WINDOWS_DAYS if gap <= days), None)
            if window is not None:
                relationship_types.add(f"within_{window}_days")
        matches[related_id] = {
            "matched_fields": matched_fields,
            "checked_fields": checked_fields,
            "relationship_types": relationship_types,
            "time_gap_days": gap,
            "product": candidate.get("product"),
            "claim_type": candidate.get("claim_type"),
            "incident_date": candidate.get("incident_date"),
            "is_historical": False,
        }

    for item in history:
        related_id = item.get("claim_id")
        if (
            not isinstance(related_id, str)
            or not related_id
            or related_id == claim_id
            or not customer_id
            or item.get("customer_id") != customer_id
        ):
            continue
        gap = _time_gap(incident_date, item.get("date"))
        current = matches.setdefault(
            related_id,
            {
                "matched_fields": set(),
                "checked_fields": set(),
                "relationship_types": set(),
                "time_gap_days": gap,
                "product": item.get("product"),
                "claim_type": item.get("claim_type"),
                "incident_date": item.get("date"),
                "is_historical": True,
            },
        )
        current["is_historical"] = True
        current["claim_type"] = current.get("claim_type") or item.get("claim_type")
        current["incident_date"] = current.get("incident_date") or item.get("date")
        current["checked_fields"].add("customer_id")
        current["matched_fields"].add("customer_id")
        current["relationship_types"].add("same_customer_history")
        if gap is not None:
            window = next((days for days in TIME_WINDOWS_DAYS if gap <= days), None)
            if window is not None:
                current["relationship_types"].add(f"within_{window}_days")
        if current["time_gap_days"] is None:
            current["time_gap_days"] = gap

    ordered = sorted(
        matches.items(),
        key=lambda item: (
            -len(item[1]["matched_fields"]),
            item[1]["time_gap_days"] if item[1]["time_gap_days"] is not None else 10**9,
            item[0],
        ),
    )[:10]
    relationships = [
        ClaimRelationship(
            related_claim_id=related_id,
            product=details["product"],
            claim_type=details["claim_type"],
            incident_date=(
                details["incident_date"].isoformat()
                if hasattr(details["incident_date"], "isoformat")
                else details["incident_date"]
            ),
            is_historical=details["is_historical"],
            relationship_types=sorted(details["relationship_types"]),
            matched_fields=sorted(details["matched_fields"]),
            checked_fields=sorted(details["checked_fields"]),
            unmatched_fields=sorted(
                details["checked_fields"] - details["matched_fields"]
            ),
            time_gap_days=details["time_gap_days"],
            explanation=(
                "Exact structured identifiers match. Date proximity is contextual only."
                if any(kind.startswith("within_") for kind in details["relationship_types"])
                else "Exact structured identifiers match; this is an investigation signal, not a fraud determination."
            ),
        )
        for related_id, details in ordered
    ]
    return RelationshipResult(
        claim_id=claim_id,
        status="completed" if relationships else "no_relationships",
        relationships=relationships,
        rule_version=RULE_VERSION,
        generated_at=datetime.now(timezone.utc),
    )
