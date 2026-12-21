# Atlas RAG evaluation: dev (quick)

- Evaluated at: 2026-12-15T08:31:02.267941+00:00
- Configuration: `{"answer_max_output_tokens": null, "answer_model": null, "answer_timeout_seconds": null, "cache_enabled": false, "judge_max_output_tokens": null, "judge_model": null, "judge_prompt_version": "rag-eval-judge@v2", "judge_timeout_seconds": null, "max_retries": 0, "mode": "quick", "requested_cases": 5, "retrieval_variants": [{"candidates": 20, "name": "v1", "query_rewriting": true, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v1"}, {"candidates": 20, "name": "hybrid", "query_rewriting": false, "reranker": null, "top_n": 4, "version": "v2"}, {"candidates": 20, "name": "rerank", "query_rewriting": false, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v2"}, {"candidates": 20, "name": "v2", "query_rewriting": true, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v2"}], "split": "dev"}`

Variants use identical cases. `v1` is dense-only; `hybrid` adds BM25+dense reciprocal-rank fusion; `rerank` adds the cross-encoder; `v2` also enables history-aware query rewriting. Context precision is per-case Average Precision (AP), averaged across cases; context recall is relevant document recall in top-k. Quick mode is retrieval-only.

| Version | cases | completed | failed | context_recall | context_precision | faithfulness | answer_relevance | refusal_accuracy | p50_latency_ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| v1 | 5 | 5 | 0 | 1.0 | 1.0 | None | None | None | 27.8 |
| hybrid | 5 | 5 | 0 | 1.0 | 0.75 | None | None | None | 31.1 |
| rerank | 5 | 5 | 0 | 1.0 | 1.0 | None | None | None | 235.4 |
| v2 | 5 | 5 | 0 | 1.0 | 1.0 | None | None | None | 215.7 |

## Lift versus v1

- hybrid: context_recall +0.000, context_precision -0.250, p50_latency_ms +3.300
- rerank: context_recall +0.000, context_precision +0.000, p50_latency_ms +207.600
- v2: context_recall +0.000, context_precision +0.000, p50_latency_ms +187.900

## Failures

- v1: none
- hybrid: none
- rerank: none
- v2: none
