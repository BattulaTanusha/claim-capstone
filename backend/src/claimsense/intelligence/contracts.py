from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

AgentType = Literal["leakage", "relationship"]
JobStatus = Literal[
    "queued",
    "running",
    "completed",
    "not_applicable",
    "insufficient_data",
    "no_relationships",
    "failed",
    "timed_out",
]


class LeakageCheck(BaseModel):
    name: str
    expected_amount: int
    primary_amount: int | None
    passed: bool | None
    explanation: str


class LeakageResult(BaseModel):
    claim_id: str
    status: Literal["completed", "not_applicable", "insufficient_data", "failed"]
    primary_payout: int | None
    independently_calculated_payout: int | None
    variance_amount: int | None
    variance_type: Literal[
        "none",
        "potential_overpayment",
        "potential_underpayment",
        "not_comparable",
    ]
    checks: list[LeakageCheck] = Field(default_factory=list)
    rule_version: str = "leakage-v1"
    explanation: str
    generated_at: datetime


class ClaimRelationship(BaseModel):
    related_claim_id: str
    product: str | None = None
    claim_type: str | None = None
    incident_date: str | None = None
    is_historical: bool = False
    relationship_types: list[str]
    matched_fields: list[str]
    checked_fields: list[str] = Field(default_factory=list)
    unmatched_fields: list[str] = Field(default_factory=list)
    time_gap_days: int | None
    explanation: str


class RelationshipResult(BaseModel):
    claim_id: str
    status: Literal[
        "completed",
        "no_relationships",
        "insufficient_data",
        "failed",
    ]
    relationships: list[ClaimRelationship] = Field(default_factory=list, max_length=10)
    rule_version: str = "relationship-v1"
    generated_at: datetime


class IntelligenceTaskMessage(BaseModel):
    task_id: UUID
    agent_type: AgentType
    correlation_id: str
    schema_version: Literal["1"]
