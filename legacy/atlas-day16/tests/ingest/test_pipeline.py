from collections.abc import Iterator, Mapping
from pathlib import Path

import httpx
import pytest

from atlas.ingest import (
    CsvSource,
    IngestError,
    MarkdownSource,
    RestSource,
    run_ingestion,
)
from atlas.ingest.sources import SourceRejection


class FixtureSource:
    def __init__(
        self,
        name: str,
        rows: list[Mapping[str, object] | SourceRejection],
    ) -> None:
        self.name = name
        self.rows = rows

    def load(self) -> Iterator[Mapping[str, object] | SourceRejection]:
        yield from self.rows


def test_pipeline_normalizes_markdown_and_ticket_records():
    result = run_ingestion(
        [
            FixtureSource(
                "markdown",
                [
                    {
                        "id": "kb:vpn#1",
                        "title": "VPN setup",
                        "text": "Install the client.",
                        "source": "kb/vpn.md",
                        "metadata": {"owner": "it-ops"},
                    }
                ],
            ),
            FixtureSource(
                "csv",
                [
                    {
                        "id": "42",
                        "title": "VPN down",
                        "priority": " HIGH ",
                        "created_at": "2026-11-20 09:00:00",
                        "description": "Connection is unavailable.",
                        "tags": "vpn; network",
                    }
                ],
            ),
        ]
    )

    assert [record.kind for record in result.records] == ["document", "ticket"]
    ticket = result.records[1]
    assert ticket.id == "ticket:42"
    assert ticket.metadata["priority"] == "high"
    assert ticket.metadata["tags"] == "vpn,network"
    assert ticket.created_at is not None
    assert result.complete
    assert result.reject_rate == 0


def test_pipeline_rejects_invalid_record_and_continues():
    result = run_ingestion(
        [
            FixtureSource(
                "api",
                [
                    {"id": "not-an-int", "title": "Bad ticket", "priority": "high"},
                    {"id": 2, "title": "Good ticket", "priority": "high"},
                ],
            )
        ],
        max_reject_rate=0.5,
    )

    assert len(result.records) == 1
    assert len(result.rejects) == 1
    assert result.rejects[0].record_id == "not-an-int"
    assert result.reject_rate == 0.5
    assert result.quality_report.by_source == {"api": 1}
    assert result.quality_report.rejected == 1


def test_pipeline_deduplicates_ticket_ids_using_later_source():
    result = run_ingestion(
        [
            FixtureSource(
                "csv",
                [{"id": 1, "title": "Old title", "priority": "low"}],
            ),
            FixtureSource(
                "api",
                [{"id": 1, "title": "New title", "priority": "high"}],
            ),
        ]
    )

    assert len(result.records) == 1
    assert result.records[0].title == "New title"
    assert result.duplicate_ids == 1


def test_pipeline_applies_quality_gate_and_exposes_partial_result():
    source = FixtureSource(
        "csv",
        [{"id": "bad", "title": "Bad", "priority": "urgent"}],
    )

    with pytest.raises(IngestError, match="reject rate") as exc:
        run_ingestion([source])

    assert len(exc.value.result.rejects) == 1
    assert exc.value.result.reject_rate == 1.0


def test_pipeline_includes_source_rejections_and_partial_api_state():
    class PartialSource(FixtureSource):
        failed_page = 3
        retry_count = 2

    source = PartialSource(
        "api",
        [SourceRejection("api", "bad-shape", "item was not an object")],
    )
    result = run_ingestion([source], max_reject_rate=1)

    assert result.failed_pages == {"api": 3}
    assert result.retries == 2
    assert not result.complete
    assert result.rejects[0].reason == "item was not an object"


def test_pipeline_validates_quality_limit_and_source_name():
    with pytest.raises(ValueError, match="between zero and one"):
        run_ingestion([], max_reject_rate=1.1)
    with pytest.raises(ValueError, match="unsupported"):
        run_ingestion([FixtureSource("unknown", [])])  # type: ignore[list-item]


def test_pipeline_loads_all_three_real_sources(tmp_path: Path):
    markdown_dir = tmp_path / "kb"
    markdown_dir.mkdir()
    (markdown_dir / "vpn.md").write_text(
        "---\nowner: it-ops\n---\n# VPN\n\n## Setup\nInstall the client.\n",
        encoding="utf-8",
    )
    csv_path = tmp_path / "tickets.csv"
    csv_path.write_text(
        "id,title,priority\n1,CSV ticket,med\n",
        encoding="utf-8",
    )
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": 2,
                            "title": "API ticket",
                            "priority": "HIGH ",
                            "created_at": "2026-11-20T09:00:00Z",
                        }
                    ],
                    "next_page": None,
                },
            )
        ),
        base_url="https://example.test",
    )
    with client:
        result = run_ingestion(
            [
                MarkdownSource(markdown_dir),
                CsvSource(csv_path),
                RestSource(client),
            ]
        )

    assert len(result.records) == 3
    assert {record.source for record in result.records} == {
        "markdown",
        "csv",
        "api",
    }
    assert result.quality_report.by_source == {
        "markdown": 1,
        "csv": 1,
        "api": 1,
    }
