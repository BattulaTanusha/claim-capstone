"""Shared ClaimSense API contracts. Keep these stable across components."""
from typing import Literal
from pydantic import BaseModel, Field

Decision = Literal["COVERED", "NOT_COVERED", "NEEDS_INFO", "REFER_SIU"]

class ClauseHit(BaseModel):
    clause_id: str
    title: str
    text: str
    score: float = 0.0

class TriageResult(BaseModel):
    claim_id: str
    decision: Decision
    payout_amount: int = 0
    primary_clause: str
    cited_clauses: list[str] = Field(default_factory=list)
    clause_evidence: list[ClauseHit] = Field(default_factory=list)
    missing_documents: list[str] = Field(default_factory=list)
    fraud_indicators: list[Literal["a", "b", "c"]] = Field(default_factory=list)
    rationale: str
    status: Literal["awaiting_approval", "recorded", "rejected", "referred", "info_requested", "halted"] = "awaiting_approval"
    payout_breakdown: dict[str, int | float | str] = Field(default_factory=dict)
    guard_codes: list[str] = Field(default_factory=list)
    thread_id: str
    tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    stop_reason: str | None = None
    steps: int = 0

class ApprovalIn(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=1000)
    payout_override: int | None = Field(default=None, ge=0)
    expected_version: str | None = Field(default=None, min_length=64, max_length=64)

class GuardResult(BaseModel):
    allowed: bool
    text: str
    codes: list[str] = Field(default_factory=list)
