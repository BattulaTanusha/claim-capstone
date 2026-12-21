# Atlas RAG evaluation: dev (smoke)

- Evaluated at: 2026-12-15T08:38:32.433067+00:00
- Configuration: `{"answer_max_output_tokens": 400, "answer_model": "gpt-4o-mini", "answer_timeout_seconds": 30.0, "cache_enabled": true, "judge_max_output_tokens": 100, "judge_model": "gpt-4o-mini", "judge_prompt_version": "rag-eval-judge@v2", "judge_timeout_seconds": 30.0, "max_retries": 2, "mode": "smoke", "requested_cases": 2, "retrieval_variants": [{"candidates": 20, "name": "v1", "query_rewriting": true, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v1"}, {"candidates": 20, "name": "hybrid", "query_rewriting": false, "reranker": null, "top_n": 4, "version": "v2"}, {"candidates": 20, "name": "rerank", "query_rewriting": false, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v2"}, {"candidates": 20, "name": "v2", "query_rewriting": true, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v2"}], "split": "dev"}`

Variants use identical cases. `v1` is dense-only; `hybrid` adds BM25+dense reciprocal-rank fusion; `rerank` adds the cross-encoder; `v2` also enables history-aware query rewriting. Context precision is per-case Average Precision (AP), averaged across cases; context recall is relevant document recall in top-k. Quick mode is retrieval-only. Smoke mode runs a small live answer-and-judge check and records whether each judgment was cached.

| Version | cases | completed | failed | context_recall | context_precision | faithfulness | answer_relevance | refusal_accuracy | p50_latency_ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| v1 | 2 | 2 | 0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 8405.5 |
| hybrid | 2 | 2 | 0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 1766.3 |
| rerank | 2 | 2 | 0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 3638.4 |
| v2 | 2 | 2 | 0 | 1.0 | 1.0 | 1.0 | 0.5 | 0.5 | 1640.4 |

## Lift versus v1

- hybrid: context_recall +0.000, context_precision +0.000, faithfulness +0.000, answer_relevance +0.000, refusal_accuracy +0.000, p50_latency_ms -6639.200
- rerank: context_recall +0.000, context_precision +0.000, faithfulness +0.000, answer_relevance +0.000, refusal_accuracy +0.000, p50_latency_ms -4767.100
- v2: context_recall +0.000, context_precision +0.000, faithfulness +0.000, answer_relevance -0.500, refusal_accuracy -0.500, p50_latency_ms -6765.100

## Failures

- v1: none
- hybrid: none
- rerank: none
- v2: d01 (generation: refused despite relevant evidence)
