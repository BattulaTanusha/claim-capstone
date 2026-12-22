import json

from claimsense.intelligence.leakage import verify_leakage
from claimsense.intelligence.relationships import discover_relationships


def _claim(product, claim_type, **fields):
    return {
        "claim_id": "CLM-20260001",
        "product": product,
        "claim_type": claim_type,
        **fields,
    }


def test_motor_leakage_calculation_is_independent_and_matches_expected_settlement():
    result = verify_leakage(
        _claim(
            "MOTOR",
            "collision",
            estimate={"parts": 100_000, "labour": 20_000},
            vehicle={"age_years": 2},
        ),
        {"sum_insured": 200_000, "deductible": 0},
        "COVERED",
        102_500,
    )

    assert result.status == "completed"
    assert result.independently_calculated_payout == 102_500
    assert result.variance_amount == 0
    assert result.variance_type == "none"


def test_leakage_variance_sign_identifies_underpayment_and_overpayment():
    claim = _claim(
        "MOTOR",
        "collision",
        estimate={"parts": 100_000, "labour": 20_000},
        vehicle={"age_years": 2},
    )
    policy = {"sum_insured": 200_000}

    underpayment = verify_leakage(claim, policy, "COVERED", 100_000)
    overpayment = verify_leakage(claim, policy, "COVERED", 105_000)

    assert underpayment.variance_amount == 2_500
    assert underpayment.variance_type == "potential_underpayment"
    assert overpayment.variance_amount == -2_500
    assert overpayment.variance_type == "potential_overpayment"


def test_motor_depreciation_boundaries_and_home_sub_limit():
    cases = ((0.99, 117_500), (1, 102_500), (3, 87_500), (5, 67_500))
    for age, expected in cases:
        result = verify_leakage(
            _claim(
                "MOTOR",
                "collision",
                estimate={"parts": 100_000, "labour": 20_000},
                vehicle={"age_years": age},
            ),
            {"sum_insured": 200_000},
            "COVERED",
            expected,
        )
        assert result.independently_calculated_payout == expected

    home = verify_leakage(
        _claim(
            "HOME",
            "burst_pipe",
            items=[
                {"category": "jewellery", "amount": 90_000},
                {"category": "electronics", "amount": 30_000},
            ],
        ),
        {"sum_insured": 200_000},
        "COVERED",
        75_000,
    )
    assert home.independently_calculated_payout == 75_000


def test_travel_leakage_calculation_covers_caps_deductibles_and_delay_threshold():
    cancellation = verify_leakage(
        _claim("TRAVEL", "trip_cancellation", claimed_amount=250_000),
        {"sum_insured": 200_000},
        "COVERED",
        198_000,
    )
    baggage = verify_leakage(
        _claim("TRAVEL", "baggage_delay", trip={"baggage_delay_hours": 12}),
        {"sum_insured": 200_000},
        "COVERED",
        5_000,
    )
    assert cancellation.independently_calculated_payout == 198_000
    assert baggage.independently_calculated_payout == 5_000


def test_leakage_does_not_compare_noncovered_or_guess_missing_fields():
    noncovered = verify_leakage(
        _claim("MOTOR", "theft"),
        {"sum_insured": 200_000},
        "NOT_COVERED",
        0,
    )
    insufficient = verify_leakage(
        _claim("MOTOR", "collision"),
        {"sum_insured": 200_000},
        "COVERED",
        100,
    )
    assert noncovered.status == "not_applicable"
    assert noncovered.variance_amount is None
    assert insufficient.status == "insufficient_data"
    assert insufficient.independently_calculated_payout is None


def test_relationships_use_exact_structured_matches_without_returning_identifiers():
    result = discover_relationships(
        _claim(
            "MOTOR",
            "collision",
            customer_id="C-1",
            policy_number="POL-1",
            incident_date="2026-03-01",
            vehicle={"registration": "MH 01 AB 1234"},
        ),
        [
            {
                "claim_id": "CLM-20260002",
                "customer_id": "C-1",
                "policy_number": "POL-1",
                "product": "MOTOR",
                "claim_type": "minor_damage",
                "incident_date": "2026-02-28",
                "vehicle": {"registration": "mh01ab1234"},
                "customer_name": "Sensitive Name",
                "email": "sensitive@example.invalid",
                "phone": "+910000000000",
                "pan": "ABCDE1234F",
                "aadhaar": "000000000000",
            },
            {
                "claim_id": "CLM-20260003",
                "customer_id": "C-2",
                "policy_number": "POL-2",
                "product": "MOTOR",
                "claim_type": "windshield_damage",
                "incident_date": "2026-03-01",
                "vehicle": {"registration": "MH01AB9999"},
            },
        ],
        [
            {
                "claim_id": "H-1",
                "customer_id": "C-1",
                "date": "2025-12-01",
                "claim_type": "historical_motor",
            }
        ],
    )

    assert result.status == "completed"
    assert [item.related_claim_id for item in result.relationships] == [
        "CLM-20260002",
        "H-1",
    ]
    assert set(result.relationships[0].matched_fields) == {
        "customer_id",
        "policy_number",
        "vehicle.registration",
    }
    assert result.relationships[0].product == "MOTOR"
    assert result.relationships[0].claim_type == "minor_damage"
    assert result.relationships[0].incident_date == "2026-02-28"
    assert result.relationships[0].unmatched_fields == []
    assert "same_customer_history" in result.relationships[1].relationship_types
    assert result.relationships[1].is_historical is True
    assert result.relationships[1].claim_type == "historical_motor"
    serialized = json.dumps(result.model_dump(mode="json"))
    assert "MH01AB1234" not in serialized
    assert "Sensitive Name" not in serialized
    assert "sensitive@example.invalid" not in serialized
    assert "+910000000000" not in serialized
    assert "ABCDE1234F" not in serialized
    assert "000000000000" not in serialized
    assert "C-1" not in serialized


def test_relationships_include_unmatched_field_evidence():
    result = discover_relationships(
        _claim(
            "MOTOR",
            "collision",
            customer_id="C-1",
            policy_number="POL-1",
            incident_date="2026-03-01",
            vehicle={"registration": "MH 01 AB 1234"},
        ),
        [
            {
                "claim_id": "CLM-20260002",
                "customer_id": "C-2",
                "policy_number": "POL-2",
                "product": "MOTOR",
                "claim_type": "windshield_damage",
                "incident_date": "2026-02-28",
                "vehicle": {"registration": "MH01AB1234"},
            }
        ],
        [],
    )

    related = result.relationships[0]
    assert related.related_claim_id == "CLM-20260002"
    assert related.matched_fields == ["vehicle.registration"]
    assert related.checked_fields == ["customer_id", "policy_number", "vehicle.registration"]
    assert related.unmatched_fields == ["customer_id", "policy_number"]


def test_temporal_proximity_alone_is_not_a_relationship_and_results_are_capped():
    target = _claim(
        "MOTOR",
        "collision",
        customer_id="C-1",
        policy_number="POL-1",
        incident_date="2026-03-01",
        vehicle={"registration": "MH01AB1234"},
    )
    related = [
        {
            "claim_id": f"CLM-{index:08d}",
            "customer_id": f"OTHER-{index}",
            "policy_number": f"OTHER-POL-{index}",
            "product": "HOME",
            "incident_date": "2026-03-01",
        }
        for index in range(12)
    ]

    none = discover_relationships(target, related, [])
    assert none.status == "no_relationships"
    assert none.relationships == []

    for candidate in related:
        candidate["customer_id"] = "C-1"
    capped = discover_relationships(target, related, [])
    assert len(capped.relationships) == 10
