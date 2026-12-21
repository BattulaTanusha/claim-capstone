"""Validated request and response contracts for the Atlas API."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from atlas.llm.schemas import TicketSummary
from atlas.llm.telemetry import RequestTelemetry

EndpointPath = Annotated[str, Field(min_length=2, max_length=512)]


class IngestRequest(BaseModel):
    """Select one or more paths on the configured upstream REST service."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    endpoints: list[EndpointPath] = Field(
        default_factory=lambda: ["/tickets"],
        min_length=1,
        max_length=20,
        description="Paths on ATLAS_API_BASE_URL to ingest.",
    )
    max_reject_rate: float | None = Field(default=None, ge=0, le=1)

    @field_validator("endpoints")
    @classmethod
    def validate_endpoints(cls, endpoints: list[str]) -> list[str]:
        for endpoint in endpoints:
            if (
                not endpoint.startswith("/")
                or endpoint.startswith("//")
                or "\\" in endpoint
                or "?" in endpoint
                or "#" in endpoint
                or any(part in {".", ".."} for part in endpoint.split("/"))
            ):
                raise ValueError(
                    "endpoints must be absolute paths on the configured upstream"
                )
        return endpoints


class HealthResponse(BaseModel):
    status: Literal["ok"]


class CorpusDocumentResponse(BaseModel):
    id: str
    source: Literal["markdown", "csv", "api"]
    kind: Literal["document", "ticket"]
    title: str
    text: str
    created_at: str | None
    metadata: dict[str, str]


class RejectedRecordResponse(BaseModel):
    source: str
    record_id: str | None
    reason: str


class IngestResponse(BaseModel):
    records_stored: int
    rejected: list[RejectedRecordResponse]
    duplicate_ids: int
    reject_rate: float
    complete: bool
    retries: int
    failed_pages: dict[str, int | str]
    quality_gate_passed: bool


class DocumentListResponse(BaseModel):
    items: list[CorpusDocumentResponse]
    total: int
    limit: int
    offset: int


class SummarizeIn(BaseModel):
    """Summarize either supplied ticket text or an ingested document."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    document_id: str | None = Field(default=None, min_length=1, max_length=256)
    text: str | None = Field(default=None, min_length=10, max_length=8000)

    @model_validator(mode="after")
    def require_one_source(self) -> "SummarizeIn":
        if (self.document_id is None) == (self.text is None):
            raise ValueError("send exactly one of document_id or text")
        return self


class SummarizeOut(BaseModel):
    summary: TicketSummary
    telemetry: RequestTelemetry


class ChatStreamIn(BaseModel):
    """Question submitted to the token-streaming chat endpoint."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=3, max_length=500)
    session_id: UUID
    document_id: str | None = Field(default=None, min_length=1, max_length=256)
    owner: str | None = Field(default=None, min_length=1, max_length=100)
    category: str | None = Field(default=None, min_length=1, max_length=100)


class ChatSessionOut(BaseModel):
    session_id: UUID


__all__ = [
    "ChatStreamIn",
    "ChatSessionOut",
    "CorpusDocumentResponse",
    "DocumentListResponse",
    "HealthResponse",
    "IngestRequest",
    "IngestResponse",
    "RejectedRecordResponse",
    "SummarizeIn",
    "SummarizeOut",
]
