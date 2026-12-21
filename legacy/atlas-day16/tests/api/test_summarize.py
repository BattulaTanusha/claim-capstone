import asyncio
import csv
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.ingest import IngestSettings
from atlas.ingest.schemas import CorpusRecord
from atlas.llm.contracts import ChatMessage, LLMReply
from atlas.llm.settings import LLMSettings
from atlas.prompts import prompt

GOOD_SUMMARY = {
    "severity": "high",
    "category": "network",
    "entities": [{"kind": "system", "value": "VPN"}],
    "summary": "A VPN issue is preventing finance from completing month-end close.",
}
TICKET_TEXT = (
    "VPN disconnects every ten minutes and is blocking finance month-end close."
)


class ScriptedLLM:
    model = "fake"

    def __init__(
        self,
        *responses: str,
        delay: float = 0.0,
        finish_reason: str = "stop",
    ) -> None:
        self.responses = list(responses)
        self.delay = delay
        self.finish_reason = finish_reason
        self.calls = 0
        self.seen_messages: list[list[ChatMessage]] = []

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        schema: type[Any],
        max_tokens: int,
        temperature: float,
    ) -> LLMReply:
        self.calls += 1
        self.seen_messages.append(list(messages))
        if self.delay:
            await asyncio.sleep(self.delay)
        text = self.responses.pop(0)
        return LLMReply(
            text=text,
            model=self.model,
            input_tokens=100,
            output_tokens=20,
            finish_reason=self.finish_reason,
            latency_ms=5,
        )


def make_client(
    llm: ScriptedLLM,
    telemetry_path: Path,
    *,
    settings: LLMSettings | None = None,
) -> tuple[TestClient, Any]:
    app = create_app(
        IngestSettings(),
        llm_client=llm,
        llm_settings=settings or LLMSettings(model="fake"),
        telemetry_path=telemetry_path,
    )
    return TestClient(app), app


def test_summarize_returns_valid_output_and_persists_telemetry(tmp_path: Path) -> None:
    telemetry_path = tmp_path / "telemetry.jsonl"
    llm = ScriptedLLM(json.dumps(GOOD_SUMMARY))
    client, _ = make_client(llm, telemetry_path)

    with client:
        response = client.post("/summarize", json={"text": TICKET_TEXT})

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == GOOD_SUMMARY
    assert body["telemetry"]["outcome"] == "ok"
    assert body["telemetry"]["prompt_version"] == prompt("summarize")[1]
    assert body["telemetry"]["attempts"] == 1
    assert body["telemetry"]["input_tokens"] == 100
    assert body["telemetry"]["output_tokens"] == 20
    assert body["telemetry"]["cost_usd"] > 0
    assert llm.calls == 1

    saved = json.loads(telemetry_path.read_text(encoding="utf-8").splitlines()[0])
    assert saved["request_id"] == body["telemetry"]["request_id"]
    assert saved["outcome"] == "ok"
    assert TICKET_TEXT not in telemetry_path.read_text(encoding="utf-8")


def test_invalid_output_is_retried_with_validation_feedback(tmp_path: Path) -> None:
    llm = ScriptedLLM("not JSON", json.dumps(GOOD_SUMMARY))
    client, _ = make_client(llm, tmp_path / "telemetry.jsonl")

    with client:
        response = client.post("/summarize", json={"text": TICKET_TEXT})

    assert response.status_code == 200
    assert response.json()["telemetry"]["attempts"] == 2
    assert response.json()["telemetry"]["input_tokens"] == 200
    assert response.json()["telemetry"]["output_tokens"] == 40
    assert llm.calls == 2
    assert llm.seen_messages[1][-2]["content"] == "not JSON"
    assert "required schema" in llm.seen_messages[1][-1]["content"]


def test_exhausted_invalid_output_returns_502_and_logs_all_attempts(
    tmp_path: Path,
) -> None:
    telemetry_path = tmp_path / "telemetry.jsonl"
    llm = ScriptedLLM("not JSON", "still invalid", "{}")
    client, _ = make_client(llm, telemetry_path)

    with client:
        response = client.post("/summarize", json={"text": TICKET_TEXT})

    assert response.status_code == 502
    assert llm.calls == 3
    record = json.loads(telemetry_path.read_text(encoding="utf-8").splitlines()[0])
    assert record["outcome"] == "invalid_output"
    assert record["attempts"] == 3
    assert record["cost_usd"] > 0


def test_cost_cap_rejects_before_call_and_records_failure(tmp_path: Path) -> None:
    telemetry_path = tmp_path / "telemetry.jsonl"
    llm = ScriptedLLM(json.dumps(GOOD_SUMMARY))
    settings = LLMSettings(model="fake", cost_cap_usd=0.000001)
    client, _ = make_client(llm, telemetry_path, settings=settings)

    with client:
        response = client.post("/summarize", json={"text": TICKET_TEXT})

    assert response.status_code == 429
    assert llm.calls == 0
    record = json.loads(telemetry_path.read_text(encoding="utf-8").splitlines()[0])
    assert record["outcome"] == "cost_cap_reached"
    assert record["attempts"] == 0


def test_timeout_returns_504_and_records_attempt(tmp_path: Path) -> None:
    telemetry_path = tmp_path / "telemetry.jsonl"
    llm = ScriptedLLM(json.dumps(GOOD_SUMMARY), delay=0.1)
    settings = LLMSettings(model="fake", timeout_seconds=0.01)
    client, _ = make_client(llm, telemetry_path, settings=settings)

    with client:
        response = client.post("/summarize", json={"text": TICKET_TEXT})

    assert response.status_code == 504
    record = json.loads(telemetry_path.read_text(encoding="utf-8").splitlines()[0])
    assert record["outcome"] == "timeout"
    assert record["attempts"] == 1


def test_truncated_output_is_not_retried(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        json.dumps(GOOD_SUMMARY),
        finish_reason="length",
    )
    client, _ = make_client(llm, tmp_path / "telemetry.jsonl")

    with client:
        response = client.post("/summarize", json={"text": TICKET_TEXT})

    assert response.status_code == 502
    assert llm.calls == 1


def test_summarize_by_document_id_and_validate_exactly_one_source(
    tmp_path: Path,
) -> None:
    llm = ScriptedLLM(json.dumps(GOOD_SUMMARY))
    client, app = make_client(llm, tmp_path / "telemetry.jsonl")

    with client:
        app.state.documents["ticket:42"] = CorpusRecord(
            id="ticket:42",
            source="csv",
            kind="ticket",
            title="VPN down",
            text=TICKET_TEXT,
            metadata={},
        )
        response = client.post("/summarize", json={"document_id": "ticket:42"})
        both = client.post(
            "/summarize",
            json={"document_id": "ticket:42", "text": TICKET_TEXT},
        )
        neither = client.post("/summarize", json={})

    assert response.status_code == 200
    assert both.status_code == 422
    assert neither.status_code == 422


def test_sample_csv_rows_are_loaded_as_summarizable_documents(
    tmp_path: Path,
) -> None:
    sample_path = tmp_path / "tickets.csv"
    with sample_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=["id", "title", "priority", "category", "tags"],
        )
        writer.writeheader()
        writer.writerow(
            {
                "id": "42",
                "title": "VPN disconnecting",
                "priority": "high",
                "category": "network",
                "tags": "vpn; finance",
            }
        )

    llm = ScriptedLLM(json.dumps(GOOD_SUMMARY))
    app = create_app(
        IngestSettings(),
        llm_client=llm,
        llm_settings=LLMSettings(model="fake"),
        telemetry_path=tmp_path / "telemetry.jsonl",
        sample_tickets_path=sample_path,
    )
    with TestClient(app) as client:
        response = client.post(
            "/summarize",
            json={"document_id": "ticket:42"},
        )

    assert response.status_code == 200
    prompt = llm.seen_messages[0][-1]["content"]
    assert "Title: VPN disconnecting" in prompt
    assert "Priority: high" in prompt
    assert "Category: network" in prompt
    assert "Tags: vpn, finance" in prompt


def test_unknown_document_and_missing_provider_are_reported(tmp_path: Path) -> None:
    llm = ScriptedLLM(json.dumps(GOOD_SUMMARY))
    client, _ = make_client(llm, tmp_path / "document-telemetry.jsonl")
    with client:
        missing_document = client.post(
            "/summarize", json={"document_id": "ticket:missing"}
        )
    assert missing_document.status_code == 404

    app = create_app(
        IngestSettings(),
        llm_settings=LLMSettings(model="fake"),
        telemetry_path=tmp_path / "provider-telemetry.jsonl",
    )
    with TestClient(app) as unconfigured:
        no_provider = unconfigured.post("/summarize", json={"text": TICKET_TEXT})
    assert no_provider.status_code == 503
