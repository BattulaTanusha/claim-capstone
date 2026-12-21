from pathlib import Path

import httpx
import pytest

from atlas.ingest import (
    CsvSource,
    IngestSettings,
    MarkdownSource,
    RestSource,
    make_rest_source,
    run_ingestion,
)
from atlas.ingest.schemas import TicketInput
from atlas.ingest.sources import SourceLoadError, SourceRejection


def test_markdown_source_splits_sections_and_keeps_front_matter(tmp_path: Path):
    folder = tmp_path / "kb"
    folder.mkdir()
    (folder / "vpn.md").write_text(
        "---\nowner: it-ops\ntags: [vpn, network]\nupdated: 2026-11-20\n---\n"
        "# VPN\n\n## Setup\nInstall the client.\n\n## Troubleshooting\n"
        "Contact support.\n",
        encoding="utf-8",
    )

    records = list(MarkdownSource(folder).load())

    assert len(records) == 2
    assert records[0]["id"] == "kb:vpn#1"
    assert records[0]["title"] == "Setup"
    assert records[0]["metadata"]["owner"] == "it-ops"
    assert records[0]["metadata"]["tags"] == "vpn,network"
    assert records[0]["created_at"].isoformat() == "2026-11-20"
    assert records[1]["title"] == "Troubleshooting"
    corpus = run_ingestion([MarkdownSource(folder)])
    assert corpus.records[0].created_at is not None
    assert corpus.records[0].created_at.year == 2026


def test_markdown_source_rejects_bad_file_and_continues(tmp_path: Path):
    folder = tmp_path / "kb"
    folder.mkdir()
    (folder / "bad.md").write_text("---\nowner: [unterminated\n", encoding="utf-8")
    (folder / "good.md").write_text("# Guide\n\n## Steps\nDo this.\n", encoding="utf-8")

    records = list(MarkdownSource(folder).load())

    assert isinstance(records[0], SourceRejection)
    assert records[0].record_id == "bad"
    assert records[1]["id"] == "kb:good#1"


def test_markdown_source_requires_existing_directory(tmp_path: Path):
    with pytest.raises(SourceLoadError, match="does not exist"):
        list(MarkdownSource(tmp_path / "missing").load())


def test_csv_source_reads_bom_and_rows(tmp_path: Path):
    path = tmp_path / "tickets.csv"
    path.write_text(
        "\ufeffid,title,priority,created_at\n7,VPN down, HIGH ,2026-11-20\n",
        encoding="utf-8",
    )

    rows = list(CsvSource(path).load())

    assert rows == [
        {
            "id": "7",
            "title": "VPN down",
            "priority": " HIGH ",
            "created_at": "2026-11-20",
        }
    ]


def test_csv_source_rejects_extra_values(tmp_path: Path):
    path = tmp_path / "tickets.csv"
    path.write_text("id,title,priority\n1,VPN down,high,extra\n", encoding="utf-8")

    records = list(CsvSource(path).load())

    assert len(records) == 1
    assert isinstance(records[0], SourceRejection)
    assert "extra CSV values" in records[0].reason


def test_csv_source_rejects_missing_required_header(tmp_path: Path):
    path = tmp_path / "tickets.csv"
    path.write_text("id,title\n1,VPN down\n", encoding="utf-8")

    with pytest.raises(SourceLoadError, match="priority"):
        list(CsvSource(path).load())


def test_rest_source_follows_pagination():
    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params["page"]
        if page == "1":
            return httpx.Response(
                200, json={"items": [{"id": 1}], "next_page": 2}
            )
        return httpx.Response(200, json={"items": [{"id": 2}], "next_page": None})

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test"
    )
    with client:
        records = list(RestSource(client).load())

    assert records == [{"id": 1}, {"id": 2}]


def test_rest_source_retries_rate_limit_and_honors_retry_after():
    calls = 0
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0.25"})
        return httpx.Response(200, json={"items": [], "next_page": None})

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test"
    )
    with client:
        source = RestSource(client, sleeper=waits.append)
        assert list(source.load()) == []

    assert source.retry_count == 1
    assert waits == [0.25]


def test_rest_source_stops_after_retry_exhaustion_and_reports_partial_page():
    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params["page"]
        if page == "1":
            return httpx.Response(
                200, json={"items": [{"id": 1}], "next_page": 2}
            )
        return httpx.Response(503)

    client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://example.test"
    )
    with client:
        source = RestSource(client, retries=1, sleeper=lambda _: None)
        records = list(source.load())

    assert records == [{"id": 1}]
    assert source.failed_page == 2
    assert source.retry_count == 1


def test_rest_source_fails_fast_for_nonretryable_status():
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(404, request=request)
        ),
        base_url="https://example.test",
    )
    with client, pytest.raises(httpx.HTTPStatusError):
        list(RestSource(client, retries=3).load())


def test_rest_source_rejects_malformed_page_and_repeated_cursor():
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"items": [], "next_page": request.url.params["page"]}
            )
        ),
        base_url="https://example.test",
    )
    with client, pytest.raises(SourceLoadError, match="repeated"):
        list(RestSource(client).load())

    malformed = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"results": []})
        ),
        base_url="https://example.test",
    )
    with malformed, pytest.raises(SourceLoadError, match="items"):
        list(RestSource(malformed).load())


def test_rest_source_converts_transport_failures_to_partial_result():
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: (_ for _ in ()).throw(httpx.ConnectTimeout("timeout"))
        ),
        base_url="https://example.test",
    )
    with client:
        source = RestSource(client, retries=2, sleeper=lambda _: None)
        assert list(source.load()) == []
    assert source.failed_page == 1
    assert source.retry_count == 2


def test_settings_are_read_from_environment(monkeypatch):
    monkeypatch.setenv("ATLAS_API_BASE_URL", "https://api.example.test")
    monkeypatch.setenv("ATLAS_API_TOKEN", "test-token")
    monkeypatch.setenv("ATLAS_API_RETRIES", "4")
    monkeypatch.setenv("ATLAS_INGEST_MAX_REJECT_RATE", "0.2")

    settings = IngestSettings.from_env()

    assert settings.api_base_url == "https://api.example.test"
    assert settings.api_token == "test-token"
    assert settings.api_retries == 4
    assert settings.max_reject_rate == 0.2


def test_settings_reject_invalid_values():
    with pytest.raises(ValueError, match="timeout"):
        IngestSettings(api_timeout_seconds=0)
    with pytest.raises(ValueError, match="reject rate"):
        IngestSettings(max_reject_rate=2)
    with pytest.raises(ValueError, match="retries"):
        IngestSettings(api_retries=11)


def test_ticket_input_normalizes_lab_date_variants_and_semicolon_tags():
    ticket = TicketInput.model_validate(
        {
            "id": "5",
            "title": "VPN down",
            "priority": "med",
            "created_at": "2026/11/20 09:00",
            "tags": "vpn; network",
        }
    )

    assert ticket.priority == "medium"
    assert ticket.created_at is not None
    assert ticket.tags == ["vpn", "network"]


def test_make_rest_source_adds_env_token_and_timeout():
    settings = IngestSettings(
        api_base_url="https://api.example.test",
        api_token="test-token",
        api_timeout_seconds=3,
    )
    source = make_rest_source(settings)
    try:
        assert source.client.headers["Authorization"] == "Bearer test-token"
        assert source.client.timeout.read == 3
    finally:
        source.client.close()


def test_make_rest_source_requires_base_url():
    with pytest.raises(ValueError, match="ATLAS_API_BASE_URL"):
        make_rest_source(IngestSettings())
