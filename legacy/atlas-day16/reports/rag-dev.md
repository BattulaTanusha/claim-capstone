# Atlas RAG evaluation: dev (full)

- Evaluated at: 2026-12-15T09:00:03.252055+00:00
- Configuration: `{"answer_max_output_tokens": 400, "answer_model": "gpt-4o-mini", "answer_timeout_seconds": 30.0, "cache_enabled": true, "judge_max_output_tokens": 100, "judge_model": "gpt-4o-mini", "judge_prompt_version": "rag-eval-judge@v2", "judge_timeout_seconds": 30.0, "max_retries": 2, "mode": "full", "requested_cases": 30, "retrieval_variants": [{"candidates": 20, "name": "v1", "query_rewriting": true, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v1"}, {"candidates": 20, "name": "hybrid", "query_rewriting": false, "reranker": null, "top_n": 4, "version": "v2"}, {"candidates": 20, "name": "rerank", "query_rewriting": false, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v2"}, {"candidates": 20, "name": "v2", "query_rewriting": true, "reranker": "cross-encoder/ms-marco-MiniLM-L-6-v2", "top_n": 4, "version": "v2"}], "split": "dev"}`

Variants use identical cases. `v1` is dense-only; `hybrid` adds BM25+dense reciprocal-rank fusion; `rerank` adds the cross-encoder; `v2` also enables history-aware query rewriting. Context precision is per-case Average Precision (AP), averaged across cases; context recall is relevant document recall in top-k. Quick mode is retrieval-only. Smoke mode runs a small live answer-and-judge check and records whether each judgment was cached.

| Version | cases | completed | failed | context_recall | context_precision | faithfulness | answer_relevance | refusal_accuracy | p50_latency_ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| v1 | 30 | 30 | 0 | 0.448 | 0.402 | 1.0 | 1.0 | 0.467 | 2332.9 |
| hybrid | 30 | 30 | 0 | 0.931 | 0.871 | 1.0 | 1.0 | 0.933 | 2225.9 |
| rerank | 30 | 30 | 0 | 0.931 | 0.914 | 1.0 | 1.0 | 0.933 | 2617.6 |
| v2 | 30 | 30 | 0 | 0.931 | 0.931 | 1.0 | 1.0 | 0.933 | 1613.9 |

## Lift versus v1

- hybrid: context_recall +0.483, context_precision +0.469, faithfulness +0.000, answer_relevance +0.000, refusal_accuracy +0.466, p50_latency_ms -107.000
- rerank: context_recall +0.483, context_precision +0.512, faithfulness +0.000, answer_relevance +0.000, refusal_accuracy +0.466, p50_latency_ms +284.700
- v2: context_recall +0.483, context_precision +0.529, faithfulness +0.000, answer_relevance +0.000, refusal_accuracy +0.466, p50_latency_ms -719.000

## Failures

- v1: d07 (generation: refused despite relevant evidence), d09 (retrieval: missing evidence), d10 (retrieval: missing evidence), d13 (retrieval: missing evidence), d14 (retrieval: missing evidence), d16 (retrieval: missing evidence), d17 (retrieval: missing evidence), d18 (retrieval: missing evidence), d20 (retrieval: missing evidence), d21 (retrieval: missing evidence), d22 (retrieval: missing evidence), d24 (retrieval: missing evidence), d25 (retrieval: missing evidence), d26 (retrieval: missing evidence), d27 (retrieval: missing evidence), d28 (retrieval: missing evidence), d29 (retrieval: missing evidence)
- hybrid: d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence)
- rerank: d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence)
- v2: d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence)
