# Atlas Copilot — Day 12 Final Evaluation

## Executive summary

Atlas Copilot's Day 12 evaluation compared four retrieval configurations on
the same labeled development and held-out splits. The final v2 configuration
recorded the highest context precision (Average Precision) on both splits:
0.931 on dev and 1.000 on held-out. Context recall rose from 0.448 to 0.931
between dense v1 and v2 on dev, and from 0.571 to 1.000 on held-out.
Faithfulness and answer relevance were 1.000 for all variants in these
evaluations; therefore, the measured gains are retrieval gains, not measured
answer-quality gains.

The completed reports account for all 30 dev cases and all 10 held-out cases
in each of four variants. There were no execution failures, API errors, or
retries. On held-out, v1 missed evidence in three cases; hybrid, reranking, and
v2 retrieved the labeled evidence for every case.

## Atlas Copilot architecture

The Python application uses a `src/atlas` layout:

- FastAPI routes authenticate requests and apply scoped owner filters before
  retrieval results are returned.
- `atlas.rag` chunks and embeds knowledge-base content, stores vectors in a
  persistent Chroma collection, retrieves and reranks candidate passages, and
  generates cited answers.
- Dense embeddings use `sentence-transformers/all-MiniLM-L6-v2`; the Chroma
  collection uses cosine distance.
- The LLM layer uses a provider-independent client contract and structured
  output validation. The configured answer model for both recorded runs was
  `gpt-4o-mini`.
- The evaluation harness compares retrieval variants and writes Markdown and
  JSON reports. Deterministic retrieval metrics are kept separate from
  model-judged answer metrics.

The `/ask` route checks bearer credentials on the server. A scoped bearer
token forces its configured owner filter; a caller-supplied category is only
a retrieval filter and does not grant authorization. Dense and BM25 retrieval
apply metadata filters before fusion/reranking. The shared bearer token is
unscoped and broad, as documented in the README; it should not be mistaken for
per-user identity or a complete general-purpose ACL.

## Retrieval configurations

1. **Dense v1 baseline:** cosine-similarity search in Chroma. The answer path
   refuses when there are no hits or the top v1 cosine score is below `0.30`.
2. **Hybrid:** dense and BM25 rankings are fused using reciprocal-rank fusion
   (`1 / (60 + rank)`), with metadata filtering applied to candidates.
3. **Hybrid + cross-encoder reranking:** the fused candidate set is reranked
   with `cross-encoder/ms-marco-MiniLM-L-6-v2`, then reduced to the configured
   top four passages.
4. **Final RAG v2:** hybrid retrieval plus reranking, with history-aware query
   rewriting enabled. Rewriting runs only for v2 requests that include
   conversation history; it preserves codes and product names before
   retrieval.

All variants used the same `candidates=20` and `top_n=4` configuration in
these reports. The answer-generation model was not changed for this
evaluation.

## Dataset and methodology

The fixed JSONL dataset contains **40 cases**: 30 development cases (`d01`–
`d30`) and 10 held-out cases (`h01`–`h10`). Each case includes a question,
relevant document IDs, tags, optional filters, and optional history.
Development data is used for iteration; held-out data is reserved for final
comparison and was not used to tune retrieval settings.

Each split was evaluated across all four variants with identical cases:

- **Context precision:** per-case Average Precision (AP), averaged across
  cases. At each relevant document's first rank, precision-at-rank is added;
  the sum is divided by the number of relevant document IDs. Duplicate hits
  for one document count once.
- **Context recall:** unique relevant document IDs retrieved in top-k divided
  by the number of relevant IDs.
- Cases with an empty relevant-ID set have undefined context precision and
  recall; their `null` values are excluded from the respective metric means.
- **Faithfulness:** LLM judge assessment of whether answer claims are
  supported by the retrieved context.
- **Answer relevance:** LLM judge assessment of whether the answer addresses
  the question. These semantic metrics are not replaced with keyword matches.
- **Latency:** p50 time for the `ask` path, including retrieval and answer
  generation when an answer call is made. It is not the full evaluation-run
  duration.

The saved JSON reports are the source of truth for quality metrics and
case-level outcomes. API usage below is taken from the completed evaluation
runner summaries because the JSON report schema does not store aggregate token
and cost telemetry.

## Development comparison

Source: [`rag-dev.json`](./rag-dev.json), run at
`2026-12-15T09:00:03.252055+00:00` (UTC); 30 cases per variant.

| Variant | Cases | Faithfulness | Context precision (AP) | Context recall | Answer relevance | p50 latency |
|---|---:|---:|---:|---:|---:|---:|
| Dense v1 | 30 | 1.000 | 0.402 | 0.448 | 1.000 | 2332.9 ms |
| Hybrid | 30 | 1.000 | 0.871 | 0.931 | 1.000 | 2225.9 ms |
| Hybrid + reranking | 30 | 1.000 | 0.914 | 0.931 | 1.000 | 2617.6 ms |
| Final RAG v2 | 30 | 1.000 | 0.931 | 0.931 | 1.000 | 1613.9 ms |

### Development improvements versus v1

Differences are direct subtraction of the saved report values; positive
latency deltas mean slower p50 latency.

| Variant | Faithfulness Δ | AP Δ | Recall Δ | Answer relevance Δ | p50 latency Δ |
|---|---:|---:|---:|---:|---:|
| Hybrid | +0.000 | +0.469 | +0.483 | +0.000 | −107.0 ms |
| Hybrid + reranking | +0.000 | +0.512 | +0.483 | +0.000 | +284.7 ms |
| Final RAG v2 | +0.000 | +0.529 | +0.483 | +0.000 | −719.0 ms |

Hybrid materially improved retrieval recall and AP over dense v1. Reranking
added 0.043 AP over hybrid (0.914 versus 0.871) while increasing measured
p50 latency by 391.7 ms versus hybrid. Final v2 added 0.017 AP over reranking;
recall was unchanged. These results do not show a faithfulness or answer
relevance improvement.

## Held-out comparison

Source: [`rag-heldout.json`](./rag-heldout.json), run at
`2026-12-15T09:07:11.978347+00:00` (UTC); all 10 cases are present under each
variant.

| Variant | Cases | Faithfulness | Context precision (AP) | Context recall | Answer relevance | p50 latency |
|---|---:|---:|---:|---:|---:|---:|
| Dense v1 | 10 | 1.000 | 0.500 | 0.571 | 1.000 | 1922.9 ms |
| Hybrid | 10 | 1.000 | 0.857 | 1.000 | 1.000 | 2042.9 ms |
| Hybrid + reranking | 10 | 1.000 | 1.000 | 1.000 | 1.000 | 2646.2 ms |
| Final RAG v2 | 10 | 1.000 | 1.000 | 1.000 | 1.000 | 1411.0 ms |

### Held-out improvements versus v1

| Variant | Faithfulness Δ | AP Δ | Recall Δ | Answer relevance Δ | p50 latency Δ |
|---|---:|---:|---:|---:|---:|
| Hybrid | +0.000 | +0.357 | +0.429 | +0.000 | +120.0 ms |
| Hybrid + reranking | +0.000 | +0.500 | +0.429 | +0.000 | +723.3 ms |
| Final RAG v2 | +0.000 | +0.500 | +0.429 | +0.000 | −511.9 ms |

Hybrid recovered all labeled evidence on held-out. Reranking then raised AP
from 0.857 to 1.000 without changing recall. Final v2 matched reranking on
all four quality metrics; it did not provide an additional held-out retrieval
gain over reranking.

**Query rewriting was not exercised on held-out cases because none contained
conversation history.** It was enabled in the final v2 configuration, but
there were no held-out rewrite calls, so this split cannot measure its
contribution.

## Development versus held-out

| Variant | Dev recall / AP | Held-out recall / AP | Dev / held-out p50 latency |
|---|---:|---:|---:|
| Dense v1 | 0.448 / 0.402 | 0.571 / 0.500 | 2332.9 / 1922.9 ms |
| Hybrid | 0.931 / 0.871 | 1.000 / 0.857 | 2225.9 / 2042.9 ms |
| Hybrid + reranking | 0.931 / 0.914 | 1.000 / 1.000 | 2617.6 / 2646.2 ms |
| Final RAG v2 | 0.931 / 0.931 | 1.000 / 1.000 | 1613.9 / 1411.0 ms |

Faithfulness and answer relevance were 1.000 for every variant on both splits.
Split-to-split differences are descriptive only: the sets are small and
contain different questions. Held-out results were not used for tuning.

## API usage and estimated cost

Both runs used `gpt-4o-mini` as answer and judge model. Costs are estimates
from provider-reported token usage and the repository's configured price
table, not a provider invoice.

| Split | Case-variant evaluations | API calls | Cached judgments | Input / output tokens | Estimated cost | Runtime | Retries / API errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| Dev | 120 | 207 | 33 | 62,406 / 4,575 | $0.012106 | 296.10 s | 0 / 0 |
| Held-out | 40 | 67 | 10 | 19,759 / 1,347 | $0.003772 | 94.72 s | 0 / 0 |
| **Combined** | **160** | **274** | **43** | **82,165 / 5,922** | **$0.015878** | **390.82 s** | **0 / 0** |

Held-out used 37 answer-generation calls and 30 live judge calls; 10 judge
results were reused from the exact-match cache. It required no query rewriting.
The evaluation runner processed variants sequentially.

## Retrieval failures, refusals, and execution failures

- **Development:** Dense v1 had 16 retrieval-miss outcomes and one refusal
  despite relevant evidence (`d07`). Hybrid, reranking, and v2 each retained
  retrieval misses for `d10` and `d25`, plus the `d07` refusal.
- **Held-out:** Dense v1 missed relevant evidence for `h05`, `h06`, and `h07`.
  Hybrid, reranking, and v2 had no scored failures.
- The no-evidence cases were correctly refused by all variants. No
  unsupported-answer failure was recorded.
- **Execution failures:** zero across both evaluation runs. All 30 dev and all
  10 held-out cases are represented in every corresponding variant array.

## Limitations and future improvements

- The hand-labeled dataset is a small regression fixture, not a representative
  production distribution. A perfect judged score on these cases does not
  establish production-grade faithfulness or relevance.
- Held-out has no conversation-history cases, so query rewriting remains
  untested there. Add a separately labeled held-out follow-up case in a future
  dataset revision rather than tuning on the current held-out results.
- Latencies include variable model-provider response time and local
  reranker/embedding work. The observed p50 differences are not isolated
  component benchmarks; in particular, the lower final-v2 p50 should not be
  interpreted as a causal speedup.
- v2 has no separately calibrated relevance threshold. Continue evaluating
  refusal behavior and retrieval misses on a larger, representative set.
- The shared bearer token remains broad. Use configured owner-scoped tokens
  for owner-restricted retrieval; category filters are not authorization.

## Final conclusion

Across both splits, hybrid retrieval substantially improved recall over dense
v1. Reranking improved AP beyond hybrid; final v2 achieved the top measured AP
on dev and matched reranking on held-out. Faithfulness and answer relevance
did not measurably improve over v1 because all variants scored 1.000 on these
sets. The principal remaining evidence gaps are the small evaluation sample,
the v1 held-out retrieval misses, and the absence of held-out history cases
for measuring query rewriting.
