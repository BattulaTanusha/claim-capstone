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


def test_routes_documented_chatbot_acceptance_questions():
    cases = (
        ("Show me details of CLM-20260008.", "CLAIM_INFORMATION"),
        ("Which insurance does this claim belong to?", "CLAIM_INFORMATION"),
        ("This claim is of which insurance?", "CLAIM_INFORMATION"),
        ("Show me all pending claims.", "CLAIM_INFORMATION"),
        ("Why was this claim referred to SIU?", "EXPLAIN_DECISION"),
        ("What documents are missing for this claim?", "CLAIM_INFORMATION"),
        ("Did the Leakage Agent find any discrepancy?", "CLAIM_INFORMATION"),
        ("Are there related historical claims?", "CLAIM_INFORMATION"),
        ("How many claims are awaiting approval?", "CLAIM_INFORMATION"),
        ("Show the SIU referral trend for the last 30 days.", "CLAIM_INFORMATION"),
    )
    for question, expected_intent in cases:
        selected_claim = "CLM-20260008" if "pending claims" not in question.lower() and "awaiting approval" not in question.lower() and "trend" not in question.lower() else None
        assert route_chat_intent(question, selected_claim).intent == expected_intent


def test_general_rule_questions_are_read_only_guidance():
    assert route_chat_intent("Does late reporting automatically reject a claim?").intent == "PROCESS_GUIDANCE"
    assert route_chat_intent("Was labour depreciated?").intent == "PROCESS_GUIDANCE"
    assert route_chat_intent("What documents are required for a MOTOR collision claim?").intent == "PROCESS_GUIDANCE"


def test_routes_greetings_sensitive_data_and_record_dates():
    assert route_chat_intent("hello!").intent == "GREETING"
    assert route_chat_intent("Hey there").intent == "GREETING"
    assert route_chat_intent("Show me the Aadhaar number for CLM-20260001").intent == "SENSITIVE_DATA_REQUEST"
    assert route_chat_intent("What is the credit card number?", "CLM-20260001").intent == "SENSITIVE_DATA_REQUEST"
    assert route_chat_intent("When was this claim created_at?", "CLM-20260001").intent == "CLAIM_INFORMATION"
    assert route_chat_intent("What are the policy dates?", "CLM-20260001").intent == "CLAIM_INFORMATION"