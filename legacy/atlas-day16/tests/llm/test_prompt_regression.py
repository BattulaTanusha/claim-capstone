import asyncio
import json
from typing import Any

import pytest
from jinja2 import UndefinedError

from atlas.llm.contracts import ChatMessage, LLMReply
from atlas.llm.schemas import TicketSummary
from atlas.prompts import env, prompt, render, source_hash
from atlas.prompts.regression import load_cases, run_golden


class GoldenFixtureLLM:
    model = "fake"

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        schema: type[Any],
        max_tokens: int,
        temperature: float,
    ) -> LLMReply:
        if schema is TicketSummary:
            case = next(
                case
                for case in load_cases("summarize", "dev")
                if case["input"] == messages[-1]["content"]
            )
            text = json.dumps(
                {
                    **case["expected"],
                    "entities": [],
                    "summary": "Golden fixture response.",
                }
            )
        else:
            case = next(
                case
                for case in load_cases("qa", "dev")
                if case["question"] == messages[-1]["content"]
            )
            text = json.dumps({"answer": " ".join(case["expected"]["contains"])})
        return LLMReply(text, self.model, 80, 20, "stop", 12)


def test_prompt_versions_are_hash_addressed_and_strict() -> None:
    text, prompt_id = prompt("summarize")
    assert text.strip()
    assert prompt_id == f"summarize@v1#{source_hash('summarize', 'v1')}"
    assert "do not invent facts" in render("qa", "v1").lower()
    with pytest.raises(UndefinedError):
        env.from_string("{{ missing }}").render()


@pytest.mark.parametrize("task", ["summarize", "qa"])
def test_golden_regression_scores_both_tasks(task: str) -> None:
    result = asyncio.run(run_golden(task, GoldenFixtureLLM(), split="dev"))  # type: ignore[arg-type]
    assert result.cases == 4
    assert result.accuracy == 1.0
    assert result.valid == 1.0
    assert result.p50_latency_ms == 12
    assert result.cost_per_100_usd > 0
    assert result.prompt_id.startswith(f"{task}@v1#")


def test_golden_fixtures_have_separate_dev_and_heldout_splits() -> None:
    for task in ("summarize", "qa"):
        assert len(load_cases(task, "dev")) == 4
        assert len(load_cases(task, "heldout")) == 2