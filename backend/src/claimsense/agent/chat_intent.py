"""Deterministic intent routing for authenticated ClaimSense chat."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

ChatIntentName = Literal[
    "POLICY_QUESTION",
    "CLAIM_INFORMATION",
    "PROCESS_GUIDANCE",
    "GREETING",
    "SENSITIVE_DATA_REQUEST",
    "START_TRIAGE",
    "EXPLAIN_DECISION",
    "ACTION_REQUEST",
    "CLARIFICATION_REQUIRED",
]


class ChatIntent(BaseModel):
    intent: ChatIntentName
    confidence: float = Field(ge=0, le=1)
    selected_claim_id: str | None = None
    requested_action: str | None = None
    required_missing_information: list[str] = Field(default_factory=list)
    confirmation_required: bool = False


_CLAIM_ID = re.compile(r"\bCLM-\d{8}\b", re.IGNORECASE)
_GREETING = re.compile(
    r"(?:hi|hey|hello|howdy|good morning|good afternoon|good evening)"
    r"(?:[.!?,]?\s+(?:there|assistant|claimsense))?[.!?,\s]*",
    re.IGNORECASE,
)
_SENSITIVE_DATA = re.compile(
    r"\b(aadhaar|aadhar|pan|credit card|debit card|card number|cvv|"
    r"bank account|account number|phone number|mobile number|email address)\b",
    re.IGNORECASE,
)
_TRIAGE = re.compile(
    r"\b(start|run|begin|perform|execute|reassess)\b.{0,60}\b(triage|assessment)\b"
    r"|\b(triage|assess)\s+(this|the|my)\s+claim\b",
    re.IGNORECASE,
)
_ACTION = re.compile(
    r"\b(approve|reject|deny|pay|issue payout|request documents|send payment|create follow-up)\b",
    re.IGNORECASE,
)
_DECISION = re.compile(
    r"\b(why|explain|reason)\b.{0,80}\b(decision|recommended|rejected|denied|approved|covered|declined|referred to siu|needs[_ ]info)\b"
    r"|\b(decision|recommendation)\b",
    re.I,
)
_CLAIM_INFO = re.compile(
    r"\b(status|claim amount|claimed amount|submission date|submitted|uploaded|documents received|documents_received|received documents|claim details|details of|which product|what product|which insurance|what insurance|insurance product|type of insurance|missing documents|documents? (?:are )?missing|documents required|can this claim be settled|settled now|previous claims|historical claims|fraud indicators|flagged for potential overpayment|leakage agent|related claims|relationship|evidence supports the relationship|action is recommended|suggested action|approved payout|approval status|recommended payout|current status|product does this claim|customer have|customer has|referred to siu|siu referral|fraud indicators triggered|needs[_ ]info|difference between claimed|difference between the claimed|created_at|created at|creation date|created|updated_at|updated at|last updated|policy dates?|policy inception|policy expiry|policy start|policy end|incident_date|incident date|reported_date|reported date|claim type|columns?|fields?|inception_date|expiry_date)\b",
    re.IGNORECASE,
)
_PAYOUT_EXPLANATION = re.compile(
    r"\b(payout|settlement)\b.{0,50}\b(calc\w*|work\w* out|determin\w*)\b"
    r"|\bhow\b.{0,40}\b(payout|settlement)\b.{0,50}\b(calc\w*|work\w*|determin\w*)\b"
    r"|\b(depreciation|labou?r depreciated|deductible.{0,20}applied)\b",
    re.IGNORECASE,
)
_PROCESS = re.compile(r"\b(how do i|how can i|what happens|next steps|process|workflow)\b", re.I)
_POLICY = re.compile(r"\b(policy|cover|coverage|covered|deductible|exclusion|documents required|policy period)\b", re.I)
_PENDING_CLAIMS = re.compile(r"\bpending claims\b", re.I)
_DASHBOARD = re.compile(
    r"\b(claims received this week|awaiting approval|potential leakage amount|"
    r"product has the highest|highest number of claims|siu referral trend|"
    r"referrals? (in|for) the last 30 days)\b",
    re.I,
)
_GENERAL_RULE = re.compile(
    r"\b(late reporting automatically|one fraud indicator|single fraud indicator|"
    r"labou?r depreciated|depreciation applied|depreciation rate|"
    r"two fraud indicators|at least two indicators|missing documents|documents? (?:are )?required)\b",
    re.I,
)


def route_chat_intent(message: str, selected_claim_id: str | None = None) -> ChatIntent:
    claim_match = _CLAIM_ID.search(message)
    claim_id = claim_match.group(0).upper() if claim_match else selected_claim_id
    text = message.strip()

    if _SENSITIVE_DATA.search(text):
        return ChatIntent(intent="SENSITIVE_DATA_REQUEST", confidence=0.99)
    if _GREETING.fullmatch(text):
        return ChatIntent(intent="GREETING", confidence=0.99)
    if _TRIAGE.search(text):
        missing = [] if claim_id else ["claim_id"]
        return ChatIntent(
            intent="START_TRIAGE" if not missing else "CLARIFICATION_REQUIRED",
            confidence=0.98,
            selected_claim_id=claim_id,
            requested_action="start_triage",
            required_missing_information=missing,
            confirmation_required=not missing,
        )
    if _PENDING_CLAIMS.search(text):
        return ChatIntent(intent="CLAIM_INFORMATION", confidence=0.95, requested_action="list_pending_claims")
    if _DASHBOARD.search(text):
        return ChatIntent(intent="CLAIM_INFORMATION", confidence=0.92, requested_action="dashboard_insight")
    if _GENERAL_RULE.search(text):
        return ChatIntent(intent="PROCESS_GUIDANCE", confidence=0.90)
    if _ACTION.search(text):
        return ChatIntent(intent="ACTION_REQUEST", confidence=0.96, selected_claim_id=claim_id, requested_action="unsupported_action", confirmation_required=True)
    if _PAYOUT_EXPLANATION.search(text):
        return ChatIntent(
            intent="CLAIM_INFORMATION",
            confidence=0.94,
            selected_claim_id=claim_id,
            requested_action="explain_payout_calculation",
            required_missing_information=[] if claim_id else ["claim_id"],
        )
    if _DECISION.search(text):
        return ChatIntent(intent="EXPLAIN_DECISION", confidence=0.90, selected_claim_id=claim_id, required_missing_information=[] if claim_id else ["claim_id"])
    if _CLAIM_INFO.search(text):
        return ChatIntent(
            intent="CLAIM_INFORMATION",
            confidence=0.90,
            selected_claim_id=claim_id,
            requested_action="claim_detail",
            required_missing_information=[] if claim_id else ["claim_id"],
        )
    if _PROCESS.search(text):
        return ChatIntent(intent="PROCESS_GUIDANCE", confidence=0.88, selected_claim_id=claim_id)
    if _POLICY.search(text):
        return ChatIntent(intent="POLICY_QUESTION", confidence=0.90, selected_claim_id=claim_id, required_missing_information=[] if claim_id else ["claim_id"])
    if claim_id and re.search(r"\b(claim|policy)\b", text, re.IGNORECASE):
        return ChatIntent(intent="CLAIM_INFORMATION", confidence=0.75, selected_claim_id=claim_id, requested_action="claim_detail")
    return ChatIntent(intent="CLARIFICATION_REQUIRED", confidence=0.35, selected_claim_id=claim_id, required_missing_information=["intent"])