"""Data loaders and normalization utilities for Atlas ingestion."""

from atlas.ingest.pipeline import (
    IngestError,
    IngestResult,
    QualityReport,
    RejectedRecord,
    run_ingestion,
)
from atlas.ingest.schemas import CorpusRecord, TicketInput
from atlas.ingest.settings import IngestSettings
from atlas.ingest.sources import CsvSource, MarkdownSource, RestSource, make_rest_source

__all__ = [
    "CorpusRecord",
    "CsvSource",
    "IngestError",
    "IngestResult",
    "IngestSettings",
    "MarkdownSource",
    "QualityReport",
    "RejectedRecord",
    "RestSource",
    "TicketInput",
    "make_rest_source",
    "run_ingestion",
]
