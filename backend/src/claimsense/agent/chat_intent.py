"""Deterministic intent routing for authenticated ClaimSense chat."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

ChatIntentName = Literal[
    "POLICY_QUESTION",
    "CLAIM_INFORMATION",
    "PROCESS_GUIDANCE",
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
_TRIAGE = re.compile(
    r"\b(start|run|begin|perform|execute|reassess)\b.{0,60}\b(triage|assessment)\b"
    r"|\b(triage|assess)\s+(this|the|my)\s+claim\b",
    re.IGNORECASE,
)
_ACTION = re.compile(
    r"\b(approve|reject|deny|pay|issue payout|request documents|send payment|create follow-up)\b",
    re.IGNORECASE,
)
_DECISION = re.compile(r"\b(why|explain|reason)\b.{0,60}\b(decision|recommended|rejected|denied|approved)\b|\b(decision|recommendation)\b", re.I)
_CLAIM_INFO = re.compile(
    r"\b(status|claim amount|claimed amount|submission date|submitted|uploaded|documents received|claim details)\b",
    re.IGNORECASE,
)
_PAYOUT_EXPLANATION = re.compile(
    r"\b(payout|settlement)\b.{0,50}\b(calc\w*|work\w* out|determin\w*)\b"
    r"|\bhow\b.{0,40}\b(payout|settlement)\b.{0,50}\b(calc\w*|work\w*|determin\w*)\b",
    re.IGNORECASE,
)
_PROCESS = re.compile(r"\b(how do i|how can i|what happens|next steps|process|workflow)\b", re.I)
_POLICY = re.compile(r"\b(policy|cover|coverage|covered|deductible|exclusion|documents required|policy period)\b", re.I)


def route_chat_intent(message: str, selected_claim_id: str | None = None) -> ChatIntent:
    claim_match = _CLAIM_ID.search(message)
    claim_id = claim_match.group(0).upper() if claim_match else selected_claim_id
    text = message.strip()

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
        return ChatIntent(intent="CLAIM_INFORMATION", confidence=0.90, selected_claim_id=claim_id, required_missing_information=[] if claim_id else ["claim_id"])
    if _PROCESS.search(text):
        return ChatIntent(intent="PROCESS_GUIDANCE", confidence=0.88, selected_claim_id=claim_id)
    if _POLICY.search(text):
        return ChatIntent(intent="POLICY_QUESTION", confidence=0.90, selected_claim_id=claim_id, required_missing_information=[] if claim_id else ["claim_id"])
    return ChatIntent(intent="CLARIFICATION_REQUIRED", confidence=0.35, selected_claim_id=claim_id, required_missing_information=["intent"])