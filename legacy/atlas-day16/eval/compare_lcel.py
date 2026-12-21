"""Compare the legacy Atlas RAG path with its LCEL implementation.

Live comparisons require --approve-live-llm and write to separate parity reports.
"""

import argparse
import asyncio
import importlib.util
import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult
from openai import AsyncOpenAI

from atlas.chains.models import ChatModels, build_models
from atlas.chains.rag import build_rag_chain
from atlas.llm.contracts import LLMReply
from atlas.llm.cost import UnsupportedModelPricing, cost_usd
from atlas.llm.provider import OpenAICompatible
from atlas.llm.settings import LLMSettings
from atlas.rag.ask import Answer
from atlas.rag.evaluation_cache import JudgmentCache
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit, Store

ROOT = Path(__file__).resolve().parents[1]
logger = logging.getLogger("atlas.eval.compare")
_RUN_EVAL_SPEC = importlib.util.spec_from_file_location(
    "atlas_eval_runner", ROOT / "eval" / "run_eval.py"
)
if _RUN_EVAL_SPEC is None or _RUN_EVAL_SPEC.loader is None:
    raise ImportError("Could not load the existing Atlas evaluation helpers.")
run_eval = importlib.util.module_from_spec(_RUN_EVAL_SPEC)
sys.modules[_RUN_EVAL_SPEC.name] = run_eval
_RUN_EVAL_SPEC.loader.exec_module(run_eval)


class CountingLLM(Protocol):
    calls: int
    input_tokens: int
    output_tokens: int
    model: str

    async def complete(self, *args: Any, **kwargs: Any) -> LLMReply: ...


class ChatModelUsage(BaseCallbackHandler):
    """Collect answer-model calls and provider-reported token usage."""

    def __init__(self) -> None:
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.tokens_available = True

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        **kwargs: Any,
    ) -> None:
        self.calls += 1

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        usage = response.llm_output.get("token_usage") if response.llm_output else None
        if isinstance(usage, dict):
            input_tokens = usage.get("prompt_tokens")
            output_tokens = usage.get("completion_tokens")
        else:
            input_tokens = output_tokens = None
            for batch in response.generations:
                for generation in batch:
                    message = getattr(generation, "message", None)
                    usage_metadata = getattr(message, "usage_metadata", None)
                    if isinstance(usage_metadata, dict):
                        input_tokens = usage_metadata.get("input_tokens")
                        output_tokens = usage_metadata.get("output_tokens")
                        break
                if input_tokens is not None or output_tokens is not None:
                    break

        if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
            self.tokens_available = False
            return
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens


@dataclass(frozen=True)
class UsageSummary:
    api_calls: int
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost_usd: float | None
    cached_judgments: int


def _counter_snapshot(counter: CountingLLM) -> tuple[int, int, int]:
    return counter.calls, counter.input_tokens, counter.output_tokens


def _usage_summary(
    *,
    counters: tuple[CountingLLM, ...],
    snapshots: tuple[tuple[int, int, int], ...],
    chat_model: ChatModelUsage | None,
    cache: JudgmentCache,
    cache_hits_before: int,
    model_names: tuple[str, ...],
) -> UsageSummary:
    deltas = [
        (
            counter.calls - snapshot[0],
            counter.input_tokens - snapshot[1],
            counter.output_tokens - snapshot[2],
        )
        for counter, snapshot in zip(counters, snapshots, strict=True)
    ]
    calls = sum(delta[0] for delta in deltas) + (
        chat_model.calls if chat_model is not None else 0
    )
    input_tokens = sum(delta[1] for delta in deltas) + (
        chat_model.input_tokens if chat_model is not None else 0
    )
    output_tokens = sum(delta[2] for delta in deltas) + (
        chat_model.output_tokens if chat_model is not None else 0
    )
    token_usage_available = chat_model is None or chat_model.tokens_available
    estimated_cost: float | None = None
    if token_usage_available:
        try:
            estimated_cost = sum(
                cost_usd(model, delta[1], delta[2])
                for model, delta in zip(model_names, deltas, strict=True)
            )
            if chat_model is not None and chat_model.calls:
                if not chat_model.tokens_available:
                    estimated_cost = None
                else:
                    estimated_cost += cost_usd(
                        model_names[0],
                        chat_model.input_tokens,
                        chat_model.output_tokens,
                    )
        except UnsupportedModelPricing:
            estimated_cost = None

    return UsageSummary(
        api_calls=calls,
        input_tokens=input_tokens if token_usage_available else None,
        output_tokens=output_tokens if token_usage_available else None,
        estimated_cost_usd=estimated_cost,
        cached_judgments=cache.hits - cache_hits_before,
    )


async def run_lcel_version(
    name: str,
    retrieval_settings: RAGSettings,
    cases: list[dict[str, Any]],
    store: Store,
    rewrite_llm: CountingLLM,
    judge_llm: CountingLLM,
    settings: LLMSettings,
    judge_settings: LLMSettings,
    cache: JudgmentCache,
    models: ChatModels,
    answer_usage: ChatModelUsage,
) -> list[dict[str, Any]]:
    chain = build_rag_chain(
        models,
        rewrite_llm,
        store,
        settings,
        rag_settings=retrieval_settings,
    )
    results = []
    for case in cases:
        started = time.perf_counter()
        try:
            result = await chain.ainvoke(
                {
                    "question": case["question"],
                    "filters": case.get("filters") or None,
                    "history": case.get("history") or None,
                },
                config={"callbacks": [answer_usage]},
            )
            answer = cast(Answer, result["validated_answer"])
            hits = cast(list[Hit], result["hits"])
            judgment, cached = await run_eval.judge_answer(
                judge_llm,
                case["question"],
                answer.text,
                [hit.chunk.text for hit in hits],
                judge_settings,
                cache,
            )
            relevant = set(case["relevant_ids"])
            recall = run_eval.context_recall(hits, relevant)
            found = answer.found
            elapsed_ms = (time.perf_counter() - started) * 1000
            row = {
                "id": case["id"],
                "tags": case["tags"],
                "query": case["question"],
                "hit_ids": [hit.chunk.metadata["doc_id"] for hit in hits],
                "context_recall": recall,
                "context_precision": run_eval.context_precision(hits, relevant),
                "faithful": judgment.faithful,
                "relevant": judgment.relevant,
                "refusal_correct": found == bool(relevant),
                "failure": run_eval.failure_kind(
                    relevant, recall, judgment.faithful, found
                ),
                "answer_found": found,
                "answer": answer.text,
                "cached_judgment": cached,
                "failed": False,
                "error": None,
                "latency_ms": round(elapsed_ms, 1),
            }
            logger.info("LCEL %s: %s complete (%.0f ms)", name, case["id"], elapsed_ms)
        except run_eval.EvaluationStop:
            raise
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.exception("LCEL %s: %s failed", name, case.get("id", "unknown"))
            row = {
                "id": case.get("id"),
                "tags": case.get("tags", []),
                "query": case.get("question"),
                "hit_ids": [],
                "context_recall": None,
                "context_precision": None,
                "faithful": None,
                "relevant": None,
                "refusal_correct": None,
                "failure": None,
                "answer_found": None,
                "answer": None,
                "cached_judgment": False,
                "failed": True,
                "error": f"{type(exc).__name__}: {exc}",
                "latency_ms": round(elapsed_ms, 1),
            }
        results.append(row)
    return results


async def compare(
    cases: list[dict[str, Any]],
    store: Store,
    settings: LLMSettings,
    judge_settings: LLMSettings,
    *,
    legacy_answer: CountingLLM,
    lcel_rewrite: CountingLLM,
    legacy_judge: CountingLLM,
    lcel_judge: CountingLLM,
    models: Any,
    legacy_cache: JudgmentCache,
    lcel_cache: JudgmentCache,
    versions: tuple[tuple[str, RAGSettings], ...] = run_eval.VERSIONS,
) -> dict[str, Any]:
    comparisons: dict[str, Any] = {}
    for name, rag_settings in versions:
        legacy_counters = (legacy_answer, legacy_judge)
        legacy_snapshots = tuple(_counter_snapshot(item) for item in legacy_counters)
        legacy_cache_hits_before = legacy_cache.hits
        legacy_results = await run_eval.run_version(
            name,
            rag_settings,
            cases,
            store,
            legacy_answer,
            legacy_judge,
            settings,
            judge_settings,
            legacy_cache,
        )
        legacy_usage = _usage_summary(
            counters=legacy_counters,
            snapshots=legacy_snapshots,
            chat_model=None,
            cache=legacy_cache,
            cache_hits_before=legacy_cache_hits_before,
            model_names=(settings.model, judge_settings.model),
        )

        lcel_counters = (lcel_rewrite, lcel_judge)
        lcel_snapshots = tuple(_counter_snapshot(item) for item in lcel_counters)
        lcel_cache_hits_before = lcel_cache.hits
        answer_usage = ChatModelUsage()
        lcel_results = await run_lcel_version(
            name,
            rag_settings,
            cases,
            store,
            lcel_rewrite,
            lcel_judge,
            settings,
            judge_settings,
            lcel_cache,
            models,
            answer_usage,
        )
        lcel_usage = _usage_summary(
            counters=lcel_counters,
            snapshots=lcel_snapshots,
            chat_model=answer_usage,
            cache=lcel_cache,
            cache_hits_before=lcel_cache_hits_before,
            model_names=(settings.model, judge_settings.model),
        )
        legacy_by_id = {row["id"]: row for row in legacy_results}
        lcel_by_id = {row["id"]: row for row in lcel_results}
        comparable_ids = legacy_by_id.keys() & lcel_by_id.keys()
        comparisons[name] = {
            "retrieval_settings": {
                "version": rag_settings.version,
                "candidates": rag_settings.candidates,
                "top_n": rag_settings.top_n,
                "use_reranker": rag_settings.use_reranker,
                "reranker_model": rag_settings.reranker_model,
                "query_rewriting": rag_settings.rewrite_history,
            },
            "legacy": {
                "summary": run_eval.summarize({name: legacy_results})[name],
                "usage": legacy_usage,
                "cases": legacy_results,
            },
            "lcel": {
                "summary": run_eval.summarize({name: lcel_results})[name],
                "usage": lcel_usage,
                "cases": lcel_results,
            },
            "parity": {
                "cases_compared": len(comparable_ids),
                "retrieved_ids_equal": sum(
                    legacy_by_id[item]["hit_ids"] == lcel_by_id[item]["hit_ids"]
                    for item in comparable_ids
                ),
                "answers_equal": sum(
                    legacy_by_id[item]["answer"] == lcel_by_id[item]["answer"]
                    for item in comparable_ids
                ),
            },
        }
    return comparisons


def write_report(split: str, comparisons: dict[str, Any]) -> tuple[Path, Path]:
    report_dir = ROOT / "reports"
    report_dir.mkdir(exist_ok=True)
    json_path = report_dir / f"rag-parity-{split}.json"
    markdown_path = report_dir / f"rag-parity-{split}.md"
    metadata = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "split": split,
        "implementations": {
            "legacy": "atlas.rag.ask.ask",
            "lcel": "atlas.chains.rag.build_rag_chain",
        },
        "judge_prompt_version": run_eval.JUDGE_PROMPT_VERSION,
    }
    serializable = {
        version: {
            **comparison,
            **{
                implementation: {
                    **comparison[implementation],
                    "usage": asdict(comparison[implementation]["usage"]),
                }
                for implementation in ("legacy", "lcel")
            },
        }
        for version, comparison in comparisons.items()
    }
    json_path.write_text(
        json.dumps({"run": metadata, "comparisons": serializable}, indent=2),
        encoding="utf-8",
    )
    lines = [
        f"# Atlas RAG legacy/LCEL comparison: {split}",
        "",
        f"- Evaluated at: {metadata['timestamp_utc']}",
        "- Both implementations use identical dataset cases, filters, history, "
        "retrieval settings, and judge prompt.",
        "- LCEL answer token counts and costs are reported only when provider usage "
        "metadata is available.",
        "",
        "| Variant | Context precision (legacy / LCEL) | Context recall (legacy / LCEL) "
        "| Relevance (legacy / LCEL) | Faithfulness (legacy / LCEL) | API calls "
        "(legacy / LCEL) | Input tokens (legacy / LCEL) | Output tokens "
        "(legacy / LCEL) | Cost USD (legacy / LCEL) | Retrieved IDs equal | "
        "Answers equal |",
        "|---|" + "|".join("---:" for _ in range(10)) + "|",
    ]
    for name, comparison in comparisons.items():
        legacy = comparison["legacy"]
        lcel = comparison["lcel"]
        legacy_summary = legacy["summary"]
        lcel_summary = lcel["summary"]
        legacy_usage = legacy["usage"]
        lcel_usage = lcel["usage"]
        parity = comparison["parity"]
        cases = parity["cases_compared"]
        lines.append(
            "| "
            + " | ".join(
                [
                    name,
                    f"{legacy_summary['context_precision']} / "
                    f"{lcel_summary['context_precision']}",
                    f"{legacy_summary['context_recall']} / "
                    f"{lcel_summary['context_recall']}",
                    f"{legacy_summary['answer_relevance']} / "
                    f"{lcel_summary['answer_relevance']}",
                    f"{legacy_summary['faithfulness']} / "
                    f"{lcel_summary['faithfulness']}",
                    f"{legacy_usage.api_calls} / {lcel_usage.api_calls}",
                    f"{legacy_usage.input_tokens} / {lcel_usage.input_tokens}",
                    f"{legacy_usage.output_tokens} / {lcel_usage.output_tokens}",
                    f"{legacy_usage.estimated_cost_usd} / "
                    f"{lcel_usage.estimated_cost_usd}",
                    f"{parity['retrieved_ids_equal']} / {cases}",
                    f"{parity['answers_equal']} / {cases}",
                ]
            )
            + " |"
        )
    lines.extend(["", "## Failures", ""])
    for name, comparison in comparisons.items():
        for implementation in ("legacy", "lcel"):
            failed = [
                f"{row['id']} ({row.get('error') or row.get('failure') or 'failed'})"
                for row in comparison[implementation]["cases"]
                if row.get("failed") or row.get("failure")
            ]
            lines.append(
                f"- {name} {implementation}: {', '.join(failed) if failed else 'none'}"
            )
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, markdown_path


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    parser.add_argument(
        "--approve-live-llm",
        action="store_true",
        help="Explicitly authorize live answer and judge requests.",
    )
    args = parser.parse_args()
    if not args.approve_live_llm:
        raise SystemExit(
            "This comparison makes live LLM requests. Rerun with "
            "--approve-live-llm only after explicitly approving the run."
        )

    cases = run_eval.load_cases(args.split)
    expected_cases = {"dev": 30, "heldout": 10, "all": 40}[args.split]
    if len(cases) != expected_cases:
        raise SystemExit(
            f"Expected {expected_cases} {args.split} cases, found {len(cases)}; "
            "refusing evaluation."
        )
    settings = LLMSettings.from_env()
    if not settings.api_key:
        raise SystemExit("Set OPENAI_API_KEY to run answer and judge evaluation.")
    judge_settings = LLMSettings(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=os.getenv("ATLAS_RAG_JUDGE_MODEL", "gpt-4o-mini"),
        timeout_seconds=float(os.getenv("ATLAS_RAG_EVAL_TIMEOUT_SECONDS", "30")),
        cost_cap_usd=settings.cost_cap_usd,
        max_attempts=1,
        max_output_tokens=int(os.getenv("ATLAS_RAG_EVAL_MAX_OUTPUT_TOKENS", "100")),
    )
    max_retries = int(os.getenv("ATLAS_RAG_EVAL_MAX_RETRIES", "2"))
    if not 0 <= max_retries <= 3:
        raise SystemExit("ATLAS_RAG_EVAL_MAX_RETRIES must be between 0 and 3.")
    client = AsyncOpenAI(
        api_key=settings.api_key,
        base_url=settings.base_url,
        timeout=settings.timeout_seconds,
        max_retries=0,
    )
    cache_root = Path(
        os.getenv("ATLAS_RAG_COMPARISON_CACHE_DIR", str(ROOT / ".cache" / "rag-parity"))
    )
    legacy_cache = JudgmentCache(cache_root / f"{args.split}-legacy.json")
    lcel_cache = JudgmentCache(cache_root / f"{args.split}-lcel.json")
    legacy_answer = run_eval.CountingLLM(
        OpenAICompatible(client, settings.model), retries=max_retries
    )
    lcel_rewrite = run_eval.CountingLLM(
        OpenAICompatible(client, settings.model), retries=max_retries
    )
    legacy_judge = run_eval.CountingLLM(
        OpenAICompatible(client, judge_settings.model), retries=max_retries
    )
    lcel_judge = run_eval.CountingLLM(
        OpenAICompatible(client, judge_settings.model), retries=max_retries
    )
    started = time.perf_counter()
    try:
        comparisons = await compare(
            cases,
            Store(),
            settings,
            judge_settings,
            legacy_answer=legacy_answer,
            lcel_rewrite=lcel_rewrite,
            legacy_judge=legacy_judge,
            lcel_judge=lcel_judge,
            models=build_models(settings),
            legacy_cache=legacy_cache,
            lcel_cache=lcel_cache,
        )
        json_path, markdown_path = write_report(args.split, comparisons)
    finally:
        await client.close()
    logger.info(
        "Completed comparison for %s (%s cases per variant) in %.1f seconds; "
        "wrote %s and %s",
        args.split,
        len(cases),
        time.perf_counter() - started,
        json_path.relative_to(ROOT),
        markdown_path.relative_to(ROOT),
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(main())
