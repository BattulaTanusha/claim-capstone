import asyncio
import importlib.util
import json
import sys
from pathlib import Path

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from atlas.chains.models import ChatModels
from atlas.llm.contracts import LLMReply
from atlas.llm.settings import LLMSettings
from atlas.rag.chunk import Chunk
from atlas.rag.evaluation_cache import JudgmentCache
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit

ROOT = Path(__file__).resolve().parents[2]
COMPARISON_SPEC = importlib.util.spec_from_file_location(
    "atlas_eval_comparison_test", ROOT / "eval" / "compare_lcel.py"
)
assert COMPARISON_SPEC is not None and COMPARISON_SPEC.loader is not None
compare_lcel = importlib.util.module_from_spec(COMPARISON_SPEC)
sys.modules[COMPARISON_SPEC.name] = compare_lcel
COMPARISON_SPEC.loader.exec_module(compare_lcel)
run_eval = compare_lcel.run_eval


class FakeStore:
    def __init__(self) -> None:
        self.hit = Hit(
            Chunk(
                "vpn:1:0",
                "Use the VPN client.",
                {"doc_id": "vpn:1", "title": "VPN"},
            ),
            0.9,
        )
        self.queries: list[str] = []
        self.search_options: list[tuple[int, int, bool, str, object]] = []

    def search(self, question: str, *, filters=None):
        self.queries.append(question)
        return [self.hit]

    def search_v2(
        self,
        question: str,
        *,
        k=4,
        candidates=20,
        filters=None,
        rerank_enabled=True,
        reranker_model="cross-encoder/ms-marco-MiniLM-L-6-v2",
    ):
        self.search_options.append(
            (k, candidates, rerank_enabled, reranker_model, filters)
        )
        return self.search(question, filters=filters)[:k]


class FakeLLM:
    model = "fake"

    async def complete(self, messages, *, schema, max_tokens, temperature):
        result = (
            {"query": "VPN client"}
            if schema.__name__ == "RewrittenQuery"
            else {"text": "Use the VPN client [1].", "found": True}
        )
        if schema.__name__ == "CachedJudgment":
            result = {"faithful": True, "relevant": True}
        return LLMReply(json.dumps(result), "fake", 10, 5, "stop", 1)


def _counting_llm() -> run_eval.CountingLLM:
    return run_eval.CountingLLM(FakeLLM(), retries=0)


def test_comparison_uses_same_cases_and_retrieval_settings_without_live_calls(
    tmp_path,
):
    cases = [
        {
            "id": "d01",
            "split": "dev",
            "tags": [],
            "question": "And on Mac?",
            "relevant_ids": ["vpn:1"],
            "filters": {"category": "network"},
            "history": [
                {"role": "user", "content": "I need VPN help."},
                {"role": "assistant", "content": "Use the VPN client."},
            ],
        }
    ]
    store = FakeStore()
    settings = LLMSettings(model="fake")
    judge_settings = LLMSettings(model="fake")
    models = ChatModels(
        answer=GenericFakeChatModel(
            messages=iter(
                [AIMessage(content='{"text":"Use the VPN client [1].","found":true}')]
            )
        ),
        rewrite=GenericFakeChatModel(messages=iter([])),
    )
    cache = JudgmentCache(tmp_path / "judgments.json", enabled=False)

    comparison = asyncio.run(
        compare_lcel.compare(
            cases,
            store,
            settings,
            judge_settings,
            legacy_answer=_counting_llm(),
            lcel_rewrite=_counting_llm(),
            legacy_judge=_counting_llm(),
            lcel_judge=_counting_llm(),
            models=models,
            legacy_cache=cache,
            lcel_cache=cache,
            versions=(("v2", RAGSettings(version="v2")),),
        )
    )

    result = comparison["v2"]
    assert result["legacy"]["summary"]["context_recall"] == 1.0
    assert result["lcel"]["summary"]["context_recall"] == 1.0
    assert (
        result["legacy"]["cases"][0]["answer"] == result["lcel"]["cases"][0]["answer"]
    )
    assert result["parity"] == {
        "cases_compared": 1,
        "retrieved_ids_equal": 1,
        "answers_equal": 1,
    }
    assert store.queries == ["VPN client", "VPN client"]
    assert store.search_options == [
        (4, 20, True, "cross-encoder/ms-marco-MiniLM-L-6-v2", {"category": "network"}),
        (4, 20, True, "cross-encoder/ms-marco-MiniLM-L-6-v2", {"category": "network"}),
    ]
    assert result["legacy"]["usage"].api_calls == 3
    assert result["lcel"]["usage"].api_calls == 3


def test_chat_model_usage_callback_counts_fake_calls_and_handles_missing_usage():
    model = GenericFakeChatModel(messages=iter([AIMessage(content="answer")]))
    usage = compare_lcel.ChatModelUsage()

    asyncio.run(model.ainvoke("question", config={"callbacks": [usage]}))

    assert usage.calls == 1
    assert usage.tokens_available is False


def test_comparison_report_uses_distinct_paths_and_contains_side_by_side_metrics(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(compare_lcel, "ROOT", tmp_path)
    usage = compare_lcel.UsageSummary(3, 12, 8, 0.01, 0)
    summary = {
        "context_precision": 0.5,
        "context_recall": 1.0,
        "answer_relevance": 1.0,
        "faithfulness": 1.0,
    }
    case = {"id": "d01", "failed": False, "failure": None}
    comparisons = {
        "v1": {
            "legacy": {"summary": summary, "usage": usage, "cases": [case]},
            "lcel": {"summary": summary, "usage": usage, "cases": [case]},
            "parity": {
                "cases_compared": 1,
                "retrieved_ids_equal": 1,
                "answers_equal": 1,
            },
        }
    }

    json_path, markdown_path = compare_lcel.write_report("dev", comparisons)

    assert json_path.name == "rag-parity-dev.json"
    assert markdown_path.name == "rag-parity-dev.md"
    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["comparisons"]["v1"]["parity"]["retrieved_ids_equal"] == 1
    assert report["comparisons"]["v1"]["legacy"]["usage"]["api_calls"] == 3
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "Context precision (legacy / LCEL)" in markdown
    assert "API calls (legacy / LCEL)" in markdown
    assert not (tmp_path / "reports" / "rag-dev.json").exists()
