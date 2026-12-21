"""Pydantic schemas used to validate untrusted ingestion data."""

import re
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from atlas.models import Priority, Status

SourceName = Literal["markdown", "csv", "api"]
RecordKind = Literal["document", "ticket"]


class CorpusRecord(BaseModel):
    """Canonical representation shared by all Atlas ingestion sources."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=1)
    source: SourceName
    kind: RecordKind
    title: str = Field(min_length=3, max_length=200)
    text: str = Field(min_length=1)
    created_at: datetime | None = None
    metadata: dict[str, str] = Field(default_factory=dict)

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class TicketInput(BaseModel):
    """Normalized and validated ticket payload from CSV or the REST API."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: int = Field(gt=0)
    title: str = Field(min_length=3, max_length=200)
    priority: Priority
    status: Status | None = None
    created_at: datetime | None = None
    closed_at: datetime | None = None
    description: str = ""
    category: str | None = None
    tags: list[str] = Field(default_factory=list)

    @field_validator("priority", mode="before")
    @classmethod
    def normalize_priority(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            return {
                "hi": "high",
                "urgent": "high",
                "med": "medium",
                "lo": "low",
            }.get(normalized, normalized)
        return value

    @field_validator("created_at", "closed_at", mode="before")
    @classmethod
    def parse_optional_datetime(cls, value: object) -> object:
        if value is None or value == "":
            return None
        if isinstance(value, str):
            normalized = value.strip()
            if not normalized:
                return None
            try:
                return datetime.fromisoformat(normalized.replace("Z", "+00:00"))
            except ValueError:
                for date_format in (
                    "%Y-%m-%d %H:%M:%S",
                    "%Y-%m-%d",
                    "%Y/%m/%d %H:%M",
                ):
                    try:
                        return datetime.strptime(normalized, date_format)
                    except ValueError:
                        continue
        return value

    @field_validator("created_at", "closed_at")
    @classmethod
    def normalize_datetime_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    @field_validator("status", mode="before")
    @classmethod
    def normalize_optional_status(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("category", mode="before")
    @classmethod
    def normalize_optional_category(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: object) -> object:
        if isinstance(value, str):
            return [
                tag.strip()
                for tag in re.split(r"[,;]", value)
                if tag.strip()
            ]
        return value

    @model_validator(mode="after")
    def validate_closed_at(self) -> "TicketInput":
        if (
            self.created_at is not None
            and self.closed_at is not None
            and self.closed_at < self.created_at
        ):
            raise ValueError("closed_at is before created_at")
        return self
