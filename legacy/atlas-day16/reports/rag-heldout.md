# Atlas RAG evaluation: heldout (full)

- Evaluated at: 2026-12-15T09:07:11.978347+00:00
- Configuration: `{"answer_max_output_tokens": 400, "answer_model": "gpt-4o-mini", "answer_timeout_seconds": 30.0, "cache_enabled": true, "judge_max_output_tokens": 100, "judge_model": "gpt-4o-mini", "judge_prompt_version": "rag-eval-judge@v2", "judge_timeout_seconds": 30.0, "max_retries": 2, "mode": "full", "requested_cases": 10, "retrieval_variants": [{"candidates": 20, "name": "v1", "query_rewriting": true, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v1"}, {"candidates": 20, "name": "hybrid", "query_rewriting": false, "reranker": null, "top_n": 4, "version": "v2"}, {"candidates": 20, "name": "rerank", "query_rewriting": false, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v2"}, {"candidates": 20, "name": "v2", "query_rewriting": true, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v2"}], "split": "heldout"}`

Variants use identical cases. `v1` is dense-only; `hybrid` adds BM25+dense reciprocal-rank fusion; `rerank` adds the cross-encoder; `v2` also enables history-aware query rewriting. Context precision is per-case Average Precision (AP), averaged across cases; context recall is relevant document recall in top-k. Quick mode is retrieval-only. Smoke mode runs a small live answer-and-judge check and records whether each judgment was cached.

| Version | cases | completed | failed | context_recall | context_precision | faithfulness | answer_relevance | refusal_accuracy | p50_latency_ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| v1 | 10 | 10 | 0 | 0.571 | 0.5 | 1.0 | 1.0 | 0.7 | 1922.9 |
| hybrid | 10 | 10 | 0 | 1.0 | 0.857 | 1.0 | 1.0 | 1.0 | 2042.9 |
| rerank | 10 | 10 | 0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 2646.2 |
| v2 | 10 | 10 | 0 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 1411.0 |

## Lift versus v1

- hybrid: context_recall +0.429, context_precision +0.357, faithfulness +0.000, answer_relevance +0.000, refusal_accuracy +0.300, p50_latency_ms +120.000
- rerank: context_recall +0.429, context_precision +0.500, faithfulness +0.000, answer_relevance +0.000, refusal_accuracy +0.300, p50_latency_ms +723.300
- v2: context_recall +0.429, context_precision +0.500, faithfulness +0.000, answer_relevance +0.000, refusal_accuracy +0.300, p50_latency_ms -511.900

## Failures

- v1: h05 (retrieval: missing evidence), h06 (retrieval: missing evidence), h07 (retrieval: missing evidence)
- hybrid: none
- rerank: none
- v2: none
