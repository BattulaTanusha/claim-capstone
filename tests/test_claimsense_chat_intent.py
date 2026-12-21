from claimsense.agent.chat_intent import route_chat_intent


def test_routes_core_chat_intents_and_requires_triage_confirmation():
    assert route_chat_intent("What deductible applies?", "CLM-20260001").intent == "POLICY_QUESTION"
    assert route_chat_intent("What is my claim status?", "CLM-20260001").intent == "CLAIM_INFORMATION"
    triage = route_chat_intent("Start triage for my claim.", "CLM-20260001")
    assert triage.intent == "START_TRIAGE"
    assert triage.confirmation_required
    assert route_chat_intent("Approve the payout", "CLM-20260001").intent == "ACTION_REQUEST"


def test_ambiguous_request_and_missing_claim_require_clarification():
    assert route_chat_intent("Can you help me?").intent == "CLARIFICATION_REQUIRED"
    triage = route_chat_intent("Start triage for my claim.")
    assert triage.intent == "CLARIFICATION_REQUIRED"
    assert triage.required_missing_information == ["claim_id"]


def test_payout_calculation_question_routes_to_read_only_claim_information():
    intent = route_chat_intent("how is the payout calcualted", "CLM-20260001")
    assert intent.intent == "CLAIM_INFORMATION"
    assert intent.requested_action == "explain_payout_calculation"
    assert not intent.confirmation_required