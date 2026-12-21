import csv
import importlib.util
import json
from pathlib import Path

from atlas.rag.chunk import Chunk
from atlas.rag.evaluation import context_precision, context_recall, failure_kind
from atlas.rag.evaluation_cache import CachedJudgment, JudgmentCache
from atlas.rag.store import Hit


def make_hit(identifier: str) -> Hit:
    return Hit(Chunk(identifier, "content", {"doc_id": identifier}), 0.8)


def test_context_metrics_count_relevant_documents_once():
    hits = [make_hit("a"), make_hit("a"), make_hit("b")]
    assert context_recall(hits, {"a", "c"}) == 0.5
    assert context_precision(hits, {"a", "c"}) == 0.5


def test_eval_failures_are_tagged_as_retrieval_or_generation():
    assert failure_kind({"doc"}, 0.0, False, False) == "retrieval: missing evidence"
    assert failure_kind({"doc"}, 1.0, False, True) == "generation: unsupported claim"
    assert (
        failure_kind({"doc"}, 1.0, True, False)
        == "generation: refused despite relevant evidence"
    )
    assert (
        failure_kind(set(), None, True, True)
        == "generation: answered when it should refuse"
    )
    assert failure_kind(set(), None, True, False) is None


def test_eval_report_writes_failure_tags_without_model_calls(tmp_path):
    root = Path(__file__).resolve().parents[2]
    runner_path = root / "eval" / "run_eval.py"
    spec = importlib.util.spec_from_file_location("atlas_eval_runner_test", runner_path)
    assert spec is not None and spec.loader is not None
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    runner.ROOT = tmp_path
    result = {
        "id": "d01",
        "tags": ["offline"],
        "query": "Question",
        "hit_ids": [],
        "context_recall": 0.0,
        "context_precision": 0.0,
        "faithful": False,
        "relevant": False,
        "refusal_correct": False,
        "answer_found": False,
        "failure": "retrieval: missing evidence",
        "answer": "",
        "latency_ms": 1.0,
    }

    json_path, markdown_path = runner.write_report("offline", {"v1": [result]})

    assert json.loads(json_path.read_text(encoding="utf-8"))["cases"]["v1"][0][
        "failure"
    ]
    assert "d01 (retrieval: missing evidence)" in markdown_path.read_text(
        encoding="utf-8"
    )


def test_smoke_report_uses_separate_paths_and_records_mode(tmp_path):
    root = Path(__file__).resolve().parents[2]
    runner_path = root / "eval" / "run_eval.py"
    spec = importlib.util.spec_from_file_location(
        "atlas_smoke_report_test", runner_path
    )
    assert spec is not None and spec.loader is not None
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    runner.ROOT = tmp_path
    result = {
        "id": "d01",
        "tags": [],
        "query": "Question",
        "hit_ids": [],
        "context_recall": 0.0,
        "context_precision": 0.0,
        "faithful": True,
        "relevant": True,
        "refusal_correct": True,
        "answer_found": True,
        "failure": None,
        "answer": "Answer",
        "cached_judgment": False,
        "failed": False,
        "error": None,
        "latency_ms": 1.0,
    }

    json_path, markdown_path = runner.write_report(
        "dev", {"v1": [result]}, mode="smoke", configuration={"requested_cases": 1}
    )

    assert json_path.name == "rag-dev-smoke.json"
    assert markdown_path.name == "rag-dev-smoke.md"
    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["run"]["mode"] == "smoke"
    assert report["run"]["configuration"]["requested_cases"] == 1
    assert not (tmp_path / "reports" / "rag-dev.json").exists()


def test_eval_cases_have_separate_dev_and_heldout_splits():
    root = Path(__file__).resolve().parents[2]
    path = root / "eval" / "atlas_rag.jsonl"
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(cases) == 40
    assert sum(case["split"] == "dev" for case in cases) == 30
    assert sum(case["split"] == "heldout" for case in cases) == 10
    assert all(case["id"].startswith("d") for case in cases if case["split"] == "dev")
    assert all(
        case["id"].startswith("h") for case in cases if case["split"] == "heldout"
    )


def test_ticket_eval_labels_and_category_filters_match_source_csv():
    root = Path(__file__).resolve().parents[2]
    with (root / "data" / "tickets.csv").open(
        encoding="utf-8-sig", newline=""
    ) as source:
        tickets = {f"ticket:{row['id']}": row for row in csv.DictReader(source)}
    cases = [
        json.loads(line)
        for line in (root / "eval" / "atlas_rag.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    labels = [
        (case, identifier)
        for case in cases
        for identifier in case["relevant_ids"]
        if identifier.startswith("ticket:")
    ]
    assert len(labels) >= 20
    for case, identifier in labels:
        assert identifier in tickets
        category = case.get("filters", {}).get("category")
        assert category is None or tickets[identifier]["category"] == category

    tags = {tag for case in cases for tag in case["tags"]}
    assert {"ticket-lookup", "follow-up", "unsupported", "off-topic"} <= tags


def test_judgment_cache_reuses_only_exact_evaluation_inputs(tmp_path):
    cache_path = tmp_path / "judgments.json"
    cache = JudgmentCache(cache_path)
    key = cache.key("question", "answer", ["context"], "judge-model", "prompt-v1")
    cache.put(key, CachedJudgment(faithful=True, relevant=False))

    reloaded = JudgmentCache(cache_path)
    assert reloaded.get(key) == CachedJudgment(faithful=True, relevant=False)
    assert (
        reloaded.get(
            reloaded.key(
                "question changed", "answer", ["context"], "judge-model", "prompt-v1"
            )
        )
        is None
    )
    assert (
        reloaded.get(
            reloaded.key(
                "question", "answer changed", ["context"], "judge-model", "prompt-v1"
            )
        )
        is None
    )
    assert (
        reloaded.get(
            reloaded.key(
                "question", "answer", ["context changed"], "judge-model", "prompt-v1"
            )
        )
        is None
    )
    assert (
        reloaded.get(
            reloaded.key(
                "question", "answer", ["context"], "different-model", "prompt-v1"
            )
        )
        is None
    )
    assert (
        reloaded.get(
            reloaded.key("question", "answer", ["context"], "judge-model", "prompt-v2")
        )
        is None
    )


def test_judgment_cache_ignores_invalid_entries_and_can_be_disabled(tmp_path):
    cache_path = tmp_path / "judgments.json"
    cache_path.write_text(
        '{"' + ("a" * 64) + '":{"faithful":"yes","relevant":false}}',
        encoding="utf-8",
    )
    enabled = JudgmentCache(cache_path)
    assert enabled.get("a" * 64) is None

    disabled = JudgmentCache(tmp_path / "disabled.json", enabled=False)
    disabled.put("b" * 64, CachedJudgment(faithful=True, relevant=True))
    assert disabled.get("b" * 64) is None
    assert not (tmp_path / "disabled.json").exists()
