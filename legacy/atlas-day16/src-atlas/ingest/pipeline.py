"""Validation and normalization for the Atlas ingestion corpus."""

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from pydantic import ValidationError

from atlas.ingest.schemas import CorpusRecord, SourceName, TicketInput
from atlas.ingest.sources import (
    IngestSource,
    SourceRejection,
)
from atlas.models import Document, InvalidDocument, InvalidTicket, Ticket

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RejectedRecord:
    source: str
    record_id: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class QualityReport:
    rows: int
    rejected: int
    by_source: dict[str, int]
    duplicate_ids: int
    reject_rate: float


@dataclass(frozen=True, slots=True)
class IngestResult:
    records: list[CorpusRecord]
    rejects: list[RejectedRecord]
    duplicate_ids: int
    failed_pages: dict[str, int | str]
    retries: int

    @property
    def complete(self) -> bool:
        return not self.failed_pages

    @property
    def reject_rate(self) -> float:
        total = len(self.records) + len(self.rejects)
        return len(self.rejects) / total if total else 0.0

    @property
    def quality_report(self) -> QualityReport:
        counts: dict[str, int] = {}
        for record in self.records:
            counts[record.source] = counts.get(record.source, 0) + 1
        return QualityReport(
            rows=len(self.records),
            rejected=len(self.rejects),
            by_source=counts,
            duplicate_ids=self.duplicate_ids,
            reject_rate=self.reject_rate,
        )


class IngestError(RuntimeError):
    """A corpus failed its data quality gate."""

    def __init__(self, result: IngestResult, max_reject_rate: float) -> None:
        self.result = result
        self.max_reject_rate = max_reject_rate
        super().__init__(
            f"reject rate {result.reject_rate:.1%} exceeds "
            f"the {max_reject_rate:.1%} limit"
        )


def _validate_record(source: SourceName, raw: Mapping[str, object]) -> CorpusRecord:
    if source == "markdown":
        document = Document(
            id=str(raw.get("id", "")),
            title=str(raw.get("title", "")),
            text=str(raw.get("text", "")),
            source=str(raw.get("source", "markdown")),
        )
        return CorpusRecord.model_validate(
            {
                "id": document.id,
                "source": source,
                "kind": "document",
                "title": document.title,
                "text": document.text,
                "created_at": raw.get("created_at"),
                "metadata": raw.get("metadata", {}),
            }
        )

    payload = TicketInput.model_validate(raw)
    ticket = Ticket(
        id=payload.id,
        title=payload.title,
        priority=payload.priority,
        status=payload.status
        or ("closed" if payload.closed_at is not None else "open"),
        tags=tuple(payload.tags),
        created_at=payload.created_at,
    )
    metadata: dict[str, str] = {
        "priority": ticket.priority,
        "status": ticket.status,
    }
    if payload.category:
        metadata["category"] = payload.category
    if ticket.tags:
        metadata["tags"] = ",".join(ticket.tags)
    if payload.closed_at is not None:
        metadata["closed_at"] = payload.closed_at.isoformat()
    return CorpusRecord(
        id=f"ticket:{ticket.id}",
        source=source,
        kind="ticket",
        title=ticket.title,
        text=payload.description or ticket.title,
        created_at=ticket.created_at,
        metadata=metadata,
    )


def run_ingestion(
    sources: Iterable[IngestSource],
    *,
    max_reject_rate: float = 0.1,
) -> IngestResult:
    """Load, validate, deduplicate, and quality-check source records."""
    if not 0 <= max_reject_rate <= 1:
        raise ValueError("maximum reject rate must be between zero and one")

    records: dict[str, CorpusRecord] = {}
    rejects: list[RejectedRecord] = []
    duplicate_ids = 0
    failed_pages: dict[str, int | str] = {}
    retry_total = 0

    for source in sources:
        if source.name not in ("markdown", "csv", "api"):
            raise ValueError(f"unsupported ingestion source: {source.name}")
        for raw in source.load():
            if isinstance(raw, SourceRejection):
                rejects.append(RejectedRecord(raw.source, raw.record_id, raw.reason))
                continue
            record_id = str(raw.get("id", "")) or None
            try:
                record = _validate_record(source.name, raw)  # type: ignore[arg-type]
            except (ValidationError, InvalidDocument, InvalidTicket) as exc:
                reason = (
                    "; ".join(
                        f"{'.'.join(map(str, error['loc']))}:{error['type']}"
                        for error in exc.errors()
                    )
                    if isinstance(exc, ValidationError)
                    else type(exc).__name__
                )
                logger.warning(
                    "Rejecting %s record %s (%s)",
                    source.name,
                    record_id or "<unknown>",
                    reason,
                )
                rejects.append(RejectedRecord(source.name, record_id, reason))
                continue
            if record.id in records:
                duplicate_ids += 1
                logger.info("Replacing duplicate corpus record %s", record.id)
            records[record.id] = record

        failed_page = getattr(source, "failed_page", None)
        if failed_page is not None:
            failed_pages[source.name] = failed_page
        retry_total += int(getattr(source, "retry_count", 0))

    result = IngestResult(
        records=list(records.values()),
        rejects=rejects,
        duplicate_ids=duplicate_ids,
        failed_pages=failed_pages,
        retries=retry_total,
    )
    if result.reject_rate > max_reject_rate:
        raise IngestError(result, max_reject_rate)
    return result
