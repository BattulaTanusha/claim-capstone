"""Score versioned prompts against local golden cases.

Run with ``python -m atlas.prompts.regression summarize [version] [split]`` or
``python -m atlas.prompts.regression qa [version] [split]``.
"""

import asyncio
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from typing import Literal

from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from atlas.llm.contracts import LLMClient
from atlas.llm.cost import cost_usd
from atlas.llm.provider import OpenAICompatible
from atlas.llm.schemas import TicketSummary
from atlas.prompts import CURRENT, prompt


class QAResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1, max_length=1000)


SCHEMAS: dict[str, type[BaseModel]] = {"summarize": TicketSummary, "qa": QAResult}
Task = Literal["summarize", "qa"]


@dataclass(frozen=True, slots=True)
class GoldenResult:
    prompt_id: str
    model: str
    split: str
    cases: int
    accuracy: float
    valid: float
    p50_latency_ms: float
    cost_per_100_usd: float
    failures: list[dict[str, object]]


def load_cases(name: Task, split: str, path: Path | None = None) -> list[dict[str, object]]:
    source = path or Path(__file__).with_name("golden") / f"{name}.jsonl"
    rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
    cases = [row for row in rows if row["split"] == split]
    if not cases:
        raise ValueError(f"No {name!r} golden cases found for split {split!r}")
    return cases


def _messages(name: Task, case: dict[str, object], system: str) -> list[dict[str, str]]:
    messages = [{"role": "system", "content": system}]
    if name == "summarize":
        messages.append({"role": "user", "content": str(case["input"])})
    else:
        context = str(case["context"])
        messages.extend(
            [
                {"role": "system", "content": f"Relevant support document:\n{context}"},
                {"role": "user", "content": str(case["question"])},
            ]
        )
    return messages


def _is_correct(name: Task, result: BaseModel, expected: dict[str, object]) -> bool:
    if name == "summarize":
        return all(getattr(result, key) == value for key, value in expected.items())
    answer = str(getattr(result, "answer")).casefold()
    return all(str(term).casefold() in answer for term in expected["contains"])


async def run_golden(
    name: Task,
    llm: LLMClient,
    version: str | None = None,
    split: str = "dev",
    cases_path: Path | None = None,
) -> GoldenResult:
    """Evaluate one prompt version; invalid model replies score zero."""
    cases = load_cases(name, split, cases_path)
    system, prompt_id = prompt(name, version)
    schema = SCHEMAS[name]
    latencies: list[int] = []
    costs = 0.0
    valid_count = 0
    correct_count = 0
    failures: list[dict[str, object]] = []

    for case in cases:
        reply = await llm.complete(
            _messages(name, case, system),
            schema=schema,
            max_tokens=400,
            temperature=0.0,
        )
        costs += cost_usd(reply.model, reply.input_tokens, reply.output_tokens)
        latencies.append(reply.latency_ms)
        try:
            result = schema.model_validate_json(reply.text)
        except ValidationError:
            failures.append({"id": case["id"], "expected": case["expected"], "got": reply.text[:120]})
            continue

        valid_count += 1
        if _is_correct(name, result, case["expected"]):
            correct_count += 1
        else:
            failures.append(
                {"id": case["id"], "expected": case["expected"], "got": result.model_dump()}
            )

    count = len(cases)
    return GoldenResult(
        prompt_id=prompt_id,
        model=llm.model,
        split=split,
        cases=count,
        accuracy=correct_count / count,
        valid=valid_count / count,
        p50_latency_ms=median(latencies),
        cost_per_100_usd=costs / count * 100,
        failures=failures,
    )


async def _main() -> None:
    if len(sys.argv) not in (2, 3, 4):
        raise SystemExit("usage: python -m atlas.prompts.regression {summarize|qa} [version] [dev|heldout]")
    name = sys.argv[1]
    if name not in SCHEMAS:
        raise SystemExit(f"unknown task {name!r}; choose from {', '.join(SCHEMAS)}")
    version = sys.argv[2] if len(sys.argv) > 2 else CURRENT[name]
    split = sys.argv[3] if len(sys.argv) > 3 else "heldout"
    api_key = os.getenv("ATLAS_LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise SystemExit("set OPENAI_API_KEY or ATLAS_LLM_API_KEY to run live regression")
    client = AsyncOpenAI(
        api_key=api_key,
        base_url=os.getenv("ATLAS_LLM_BASE_URL") or None,
    )
    llm = OpenAICompatible(client, os.getenv("ATLAS_LLM_MODEL", "gpt-4o-mini"))
    try:
        result = await run_golden(name, llm, version, split)
    finally:
        await client.close()
    report = Path("reports") / f"{name}-{version}-{split}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(asdict(result), indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in asdict(result).items() if key != "failures"}, indent=2))
    print(f"Report: {report}")


if __name__ == "__main__":
    asyncio.run(_main())