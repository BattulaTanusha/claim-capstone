"""Structured output models returned by the support-ticket summarizer."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["person", "product", "system", "customer"]
    value: str = Field(min_length=1, max_length=200)


class TicketSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["low", "medium", "high", "critical"]
    category: Literal["access", "network", "billing", "bug", "other"]
    entities: list[Entity] = Field(max_length=30)
    summary: str = Field(min_length=1, max_length=500)
