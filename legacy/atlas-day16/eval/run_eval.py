"""Evaluate Atlas retrieval variants; live modes require --approve-live-llm."""

import argparse
import asyncio
import json
import logging
import os
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openai import APIError, APITimeoutError, AsyncOpenAI

from atlas.llm.contracts import LLMClient, LLMReply
from atlas.llm.cost import Budget, UnsupportedModelPricing, cost_usd
from atlas.llm.provider import OpenAICompatible
from atlas.llm.settings import LLMSettings
from atlas.llm.structured import call_with_timeout
from atlas.llm.telemetry import RequestTelemetry
from atlas.rag.ask import ask
from atlas.rag.evaluation import context_precision, context_recall, failure_kind
from atlas.rag.evaluation_cache import CachedJudgment, JudgmentCache
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Store

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "eval" / "atlas_rag.jsonl"
JUDGE_PROMPT_VERSION = "rag-eval-judge@v2"
JUDGE_PROMPT = (
    "Judge the answer using only the supplied context. `faithful` is true if every "
    "factual claim is supported by context. `relevant` is true if the answer "
    "addresses the question without adding unrelated content. A correct refusal "
    "is relevant and faithful."
)
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("atlas.eval")


class EvaluationStop(RuntimeError):
    """A provider error that must abort instead of failing every remaining case."""


class CountingLLM:
    """Track actual provider attempts, token usage, retries and API errors."""

    def __init__(self, client: LLMClient, *, retries: int) -> None:
        self.client = client
        self.model = client.model
        self.retries = retries
        self.calls = 0
        self.retries_used = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.errors = 0

    async def complete(self, *args: Any, **kwargs: Any) -> LLMReply:
        for attempt in range(self.retries + 1):
            self.calls += 1
            try:
                reply = await self.client.complete(*args, **kwargs)
                self.input_tokens += reply.input_tokens
                self.output_tokens += reply.output_tokens
                return reply
            except (APIError, APITimeoutError) as exc:
                self.errors += 1
                status_code = getattr(exc, "status_code", None)
                error_code = str(getattr(exc, "code", "") or "").casefold()
                error_message = str(exc).casefold()
                fatal = status_code in (401, 402, 403) or any(
                    marker in error_code or marker in error_message
                    for marker in ("billing", "insufficient_quota", "payment required")
                )
                retryable = (
                    isinstance(exc, APITimeoutError)
                    or status_code in (408, 409, 429)
                    or (status_code is not None and status_code >= 500)
                )
                if fatal:
                    retryable = False
                if not retryable or attempt >= self.retries:
                    logger.error("LLM request failed (status=%s): %s", status_code, exc)
                    if fatal:
                        raise EvaluationStop(
                            f"Non-retryable authentication or billing error: {exc}"
                        ) from exc
                    raise
                self.retries_used += 1
                delay = min(2**attempt, 8)
                logger.warning(
                    "Transient LLM error (status=%s); retry %s/%s in %ss",
                    status_code,
                    attempt + 1,
                    self.retries,
                    delay,
                )
                await asyncio.sleep(delay)
        raise RuntimeError("Unreachable retry state")


async def judge_answer(
    judge: LLMClient,
    question: str,
    answer: str,
    contexts: list[str],
    settings: LLMSettings,
    cache: JudgmentCache,
) -> tuple[CachedJudgment, bool]:
    key = cache.key(
        question,
        answer,
        contexts,
        json.dumps(
            {
                "model": settings.model,
                "base_url": settings.base_url,
                "max_output_tokens": settings.max_output_tokens,
                "temperature": 0,
            },
            sort_keys=True,
        ),
        JUDGE_PROMPT_VERSION,
    )
    cached = cache.get(key)
    if cached is not None:
        return CachedJudgment.model_validate(cached.model_dump()), True

    messages = [
        {
            "role": "user",
            "content": (
                f"{JUDGE_PROMPT}\n\nQUESTION:\n{question}\n\n"
                f"CONTEXT:\n{'\n\n'.join(contexts)}\n\nANSWER:\n{answer}"
            ),
        }
    ]
    result, _ = await call_with_timeout(
        judge,
        messages,
        CachedJudgment,
        Budget(settings.cost_cap_usd),
        RequestTelemetry.start(settings.model, JUDGE_PROMPT_VERSION),
        timeout_seconds=settings.timeout_seconds,
        max_attempts=1,
        max_output_tokens=settings.max_output_tokens,
    )
    judgment = CachedJudgment.model_validate(result)
    cache.put(key, judgment)
    return judgment, False


VERSIONS = (
    ("v1", RAGSettings(version="v1")),
    ("hybrid", RAGSettings(version="v2", use_reranker=False, rewrite_history=False)),
    ("rerank", RAGSettings(version="v2", rewrite_history=False)),
    ("v2", RAGSettings(version="v2")),
)


async def run_version(
    name: str,
    retrieval_settings: RAGSettings,
    cases: list[dict[str, Any]],
    store: Store,
    answer_llm: LLMClient | None,
    judge_llm: LLMClient | None,
    settings: LLMSettings | None,
    judge_settings: LLMSettings | None,
    cache: JudgmentCache | None,
) -> list[dict[str, Any]]:
    results = []
    for case in cases:
        started = time.perf_counter()
        try:
            question = case["question"]
            filters = case.get("filters") or None
            history = case.get("history") or None
            if answer_llm is None or settings is None:
                if retrieval_settings.version == "v1":
                    hits = await asyncio.to_thread(
                        store.search, question, filters=filters
                    )
                else:
                    hits = await asyncio.to_thread(
                        store.search_v2,
                        question,
                        k=retrieval_settings.top_n,
                        candidates=retrieval_settings.candidates,
                        filters=filters,
                        rerank_enabled=retrieval_settings.use_reranker,
                        reranker_model=retrieval_settings.reranker_model,
                    )
                answer = None
                judgment = None
                cached = False
                found = bool(hits)
            else:
                answer, hits, _ = await ask(
                    answer_llm,
                    store,
                    question,
                    settings,
                    filters=filters,
                    history=history,
                    rag_settings=retrieval_settings,
                )
                assert (
                    judge_llm is not None
                    and judge_settings is not None
                    and cache is not None
                )
                judgment, cached = await judge_answer(
                    judge_llm,
                    question,
                    answer.text,
                    [hit.chunk.text for hit in hits],
                    judge_settings,
                    cache,
                )
                found = answer.found

            elapsed_ms = (time.perf_counter() - started) * 1000
            relevant = set(case["relevant_ids"])
            recall = context_recall(hits, relevant)
            result = {
                "id": case["id"],
                "tags": case["tags"],
                "query": question,
                "hit_ids": [hit.chunk.metadata["doc_id"] for hit in hits],
                "context_recall": recall,
                "context_precision": context_precision(hits, relevant),
                "faithful": judgment.faithful if judgment else None,
                "relevant": judgment.relevant if judgment else None,
                "refusal_correct": found == bool(relevant) if answer else None,
                "failure": (
                    failure_kind(relevant, recall, judgment.faithful, found)
                    if judgment
                    else None
                ),
                "answer_found": found if answer else None,
                "answer": answer.text if answer else None,
                "cached_judgment": cached,
                "failed": False,
                "error": None,
                "latency_ms": round(elapsed_ms, 1),
            }
            logger.info("%s: %s complete (%.0f ms)", name, case["id"], elapsed_ms)
        except EvaluationStop:
            raise
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.exception("%s: %s failed", name, case.get("id", "unknown"))
            result = {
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
        results.append(result)
    return results


def mean(rows: list[dict[str, Any]], key: str) -> float | None:
    values = [float(row[key]) for row in rows if row[key] is not None]
    return round(statistics.mean(values), 3) if values else None


def summarize(results: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    summary = {}
    for name, rows in results.items():
        latencies = [row["latency_ms"] for row in rows if not row.get("failed", False)]
        summary[name] = {
            "cases": len(rows),
            "completed": sum(not row.get("failed", False) for row in rows),
            "failed": sum(row.get("failed", False) for row in rows),
            "context_recall": mean(rows, "context_recall"),
            "context_precision": mean(rows, "context_precision"),
            "faithfulness": mean(rows, "faithful"),
            "answer_relevance": mean(rows, "relevant"),
            "refusal_accuracy": mean(rows, "refusal_correct"),
            "p50_latency_ms": round(statistics.median(latencies), 1)
            if latencies
            else None,
        }
    return summary


def write_report(
    split: str,
    results: dict[str, list[dict[str, Any]]],
    *,
    mode: str = "full",
    configuration: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    summary = summarize(results)
    report_dir = ROOT / "reports"
    report_dir.mkdir(exist_ok=True)
    suffix = f"{split}-{mode}" if mode in {"quick", "smoke"} else split
    json_path = report_dir / f"rag-{suffix}.json"
    markdown_path = report_dir / f"rag-{suffix}.md"
    run_metadata = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "mode": mode,
        "configuration": configuration or {},
    }
    json_path.write_text(
        json.dumps(
            {"split": split, "run": run_metadata, "summary": summary, "cases": results},
            indent=2,
        ),
        encoding="utf-8",
    )
    metrics = list(next(iter(summary.values())))
    lines = [
        f"# Atlas RAG evaluation: {split} ({mode})",
        "",
        f"- Evaluated at: {run_metadata['timestamp_utc']}",
        f"- Configuration: `{json.dumps(run_metadata['configuration'], sort_keys=True)}`",
        "",
        "Variants use identical cases. `v1` is dense-only; `hybrid` adds BM25+dense "
        "reciprocal-rank fusion; `rerank` adds the cross-encoder; `v2` also enables "
        "history-aware query rewriting. Context precision is per-case Average Precision "
        "(AP), averaged across cases; context recall is relevant document recall in top-k. "
        "Quick mode is retrieval-only. Smoke mode runs a small live answer-and-judge "
        "check and records whether each judgment was cached.",
        "",
        "| Version | " + " | ".join(metrics) + " |",
        "|---|" + "|".join("---:" for _ in metrics) + "|",
    ]
    for version, values in summary.items():
        lines.append(
            "| "
            + version
            + " | "
            + " | ".join(str(values[key]) for key in metrics)
            + " |"
        )
    lines.extend(["", "## Lift versus v1", ""])
    baseline = summary.get("v1")
    if baseline:
        for version, values in summary.items():
            if version != "v1":
                deltas = []
                for key in metrics:
                    if (
                        key in {"cases", "completed", "failed"}
                        or baseline[key] is None
                        or values[key] is None
                    ):
                        continue
                    deltas.append(f"{key} {values[key] - baseline[key]:+.3f}")
                lines.append(f"- {version}: {', '.join(deltas) or 'not available'}")
    lines.extend(["", "## Failures", ""])
    for version, rows in results.items():
        failures = [
            f"{row['id']} ({row.get('error') or row.get('failure') or 'failed'})"
            for row in rows
            if row.get("failed", False) or row.get("failure")
        ]
        lines.append(f"- {version}: {', '.join(failures) if failures else 'none'}")
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, markdown_path


def load_cases(split: str) -> list[dict[str, Any]]:
    cases = [
        json.loads(line)
        for line in CASES_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return (
        cases if split == "all" else [case for case in cases if case["split"] == split]
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    parser.add_argument(
        "--mode", choices=("quick", "smoke", "full", "heldout"), default="quick"
    )
    parser.add_argument("--quick-cases", type=int, default=5)
    parser.add_argument("--smoke-cases", type=int, choices=(1, 2), default=2)
    parser.add_argument(
        "--approve-live-llm",
        action="store_true",
        help="Explicitly authorize live LLM requests for smoke/full/heldout mode.",
    )
    args = parser.parse_args()
    if args.quick_cases < 1:
        parser.error("--quick-cases must be positive")
    if args.mode == "heldout" and args.split != "heldout":
        parser.error("--mode heldout requires --split heldout")
    if args.mode == "full" and args.split not in ("dev", "heldout"):
        parser.error("--mode full requires --split dev or heldout")
    if args.mode == "quick" and args.split != "dev":
        parser.error("--mode quick requires --split dev")
    if args.mode == "smoke" and args.split != "dev":
        parser.error("--mode smoke requires --split dev")
    if args.mode in ("smoke", "full", "heldout") and not args.approve_live_llm:
        raise SystemExit(
            f"{args.mode} mode can make live LLM calls. Rerun with --approve-live-llm "
            "after explicitly approving the run."
        )

    cases = load_cases(args.split)
    if args.mode == "quick":
        cases = cases[: args.quick_cases]
    elif args.mode == "smoke":
        cases = cases[: args.smoke_cases]
    expected_cases = len(cases)
    if (
        args.split == "heldout"
        and args.mode in ("full", "heldout")
        and expected_cases != 10
    ):
        raise SystemExit(
            f"Expected 10 held-out cases, found {expected_cases}; refusing evaluation."
        )

    settings = None
    judge_settings = None
    answer_llm = None
    judge_llm = None
    cache = None
    client = None
    if args.mode != "quick":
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
        client = AsyncOpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=settings.timeout_seconds,
            max_retries=0,
        )
        max_retries = int(os.getenv("ATLAS_RAG_EVAL_MAX_RETRIES", "2"))
        if not 0 <= max_retries <= 3:
            raise SystemExit("ATLAS_RAG_EVAL_MAX_RETRIES must be between 0 and 3.")
        answer_llm = CountingLLM(
            OpenAICompatible(client, settings.model), retries=max_retries
        )
        judge_llm = CountingLLM(
            OpenAICompatible(client, judge_settings.model), retries=max_retries
        )
        cache_enabled = os.getenv(
            "ATLAS_RAG_EVAL_CACHE_ENABLED", "true"
        ).casefold() not in {
            "0",
            "false",
            "no",
            "off",
        }
        cache_path = Path(
            os.getenv(
                "ATLAS_RAG_EVAL_CACHE",
                str(ROOT / "eval" / ".judgment_cache.json"),
            )
        )
        cache = JudgmentCache(cache_path, enabled=cache_enabled)

    started = time.perf_counter()
    store = Store()
    results: dict[str, list[dict[str, Any]]] = {}
    try:
        for name, retrieval_settings in VERSIONS:
            results[name] = await run_version(
                name,
                retrieval_settings,
                cases,
                store,
                answer_llm,
                judge_llm,
                settings,
                judge_settings,
                cache,
            )
        duration = time.perf_counter() - started
        configuration = {
            "mode": args.mode,
            "split": args.split,
            "requested_cases": expected_cases,
            "answer_model": settings.model if settings else None,
            "answer_timeout_seconds": settings.timeout_seconds if settings else None,
            "answer_max_output_tokens": settings.max_output_tokens
            if settings
            else None,
            "judge_model": judge_settings.model if judge_settings else None,
            "judge_timeout_seconds": judge_settings.timeout_seconds
            if judge_settings
            else None,
            "judge_max_output_tokens": judge_settings.max_output_tokens
            if judge_settings
            else None,
            "max_retries": answer_llm.retries if answer_llm else 0,
            "judge_prompt_version": JUDGE_PROMPT_VERSION,
            "cache_enabled": cache.enabled if cache else False,
            "retrieval_variants": [
                {
                    "name": name,
                    "version": rag.version,
                    "candidates": rag.candidates,
                    "top_n": rag.top_n,
                    "reranker": rag.reranker_model if rag.use_reranker else None,
                    "query_rewriting": rag.rewrite_history,
                }
                for name, rag in VERSIONS
            ],
        }
        json_path, markdown_path = write_report(
            args.split, results, mode=args.mode, configuration=configuration
        )
    finally:
        if client:
            await client.close()

    answer_client = answer_llm
    judge_client = judge_llm
    calls = (answer_client.calls if answer_client else 0) + (
        judge_client.calls if judge_client else 0
    )
    input_tokens = (answer_client.input_tokens if answer_client else 0) + (
        judge_client.input_tokens if judge_client else 0
    )
    output_tokens = (answer_client.output_tokens if answer_client else 0) + (
        judge_client.output_tokens if judge_client else 0
    )
    cost: float | None = None
    all_errors = (answer_client.errors if answer_client else 0) + (
        judge_client.errors if judge_client else 0
    )
    if (
        settings
        and judge_settings
        and answer_client
        and judge_client
        and not all_errors
    ):
        try:
            cost = cost_usd(
                settings.model, answer_client.input_tokens, answer_client.output_tokens
            )
            cost += cost_usd(
                judge_settings.model,
                judge_client.input_tokens,
                judge_client.output_tokens,
            )
        except UnsupportedModelPricing:
            logger.info(
                "Cost estimate unavailable: pricing is not configured for a selected model."
            )

    total_cases = sum(len(rows) for rows in results.values())
    completed = sum(
        sum(not row.get("failed", False) for row in rows) for rows in results.values()
    )
    failed = total_cases - completed
    logger.info(
        "Run summary: cases=%s completed=%s failed=%s llm_calls=%s cached_judgments=%s "
        "tokens_in=%s tokens_out=%s estimated_cost_usd=%s duration_seconds=%.2f retries=%s errors=%s",
        total_cases,
        completed,
        failed,
        calls,
        cache.hits if cache else 0,
        input_tokens if calls else "unavailable",
        output_tokens if calls else "unavailable",
        f"{cost:.6f}" if cost is not None else "unavailable",
        duration,
        (answer_client.retries_used if answer_client else 0)
        + (judge_client.retries_used if judge_client else 0),
        (answer_client.errors if answer_client else 0)
        + (judge_client.errors if judge_client else 0),
    )
    for name, values in summarize(results).items():
        logger.info("%s retrieval/quality metrics: %s", name, values)
    logger.info(
        "Wrote %s and %s", json_path.relative_to(ROOT), markdown_path.relative_to(ROOT)
    )


if __name__ == "__main__":
    asyncio.run(main())
