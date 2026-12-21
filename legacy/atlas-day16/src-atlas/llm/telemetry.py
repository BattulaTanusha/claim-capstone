"""Append-only per-request model telemetry."""

import threading
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from atlas.llm.contracts import LLMReply
from atlas.llm.cost import Budget

DEFAULT_TELEMETRY_PATH = Path(__file__).resolve().parents[3] / "data" / "telemetry.jsonl"


class RequestTelemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    timestamp: datetime
    model: str
    prompt_version: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    attempts: int = 0
    outcome: str = "pending"

    @classmethod
    def start(
        cls, model: str, prompt_version: str = "summarize-v1"
    ) -> "RequestTelemetry":
        return cls(
            request_id=uuid4().hex,
            timestamp=datetime.now(UTC),
            model=model,
            prompt_version=prompt_version,
        )

    def record_reply(self, reply: LLMReply, budget: Budget) -> None:
        self.input_tokens += reply.input_tokens
        self.output_tokens += reply.output_tokens
        self.cost_usd += budget.charge(
            reply.model, reply.input_tokens, reply.output_tokens
        )


class TelemetryWriter:
    """Persist JSON Lines records without storing ticket text or API keys."""

    def __init__(self, path: Path = DEFAULT_TELEMETRY_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()

    def write(self, record: RequestTelemetry) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as file:
                file.write(record.model_dump_json() + "\n")
