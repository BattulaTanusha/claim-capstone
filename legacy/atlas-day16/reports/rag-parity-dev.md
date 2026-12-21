# Atlas RAG legacy/LCEL comparison: dev

- Evaluated at: 2026-12-16T09:23:19.557817+00:00
- Both implementations use identical dataset cases, filters, history, retrieval settings, and judge prompt.
- LCEL answer token counts and costs are reported only when provider usage metadata is available.

| Variant | Context precision (legacy / LCEL) | Context recall (legacy / LCEL) | Relevance (legacy / LCEL) | Faithfulness (legacy / LCEL) | API calls (legacy / LCEL) | Input tokens (legacy / LCEL) | Output tokens (legacy / LCEL) | Cost USD (legacy / LCEL) | Retrieved IDs equal | Answers equal |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| v1 | 0.402 / 0.402 | 0.448 / 0.448 | 1.0 / 1.0 | 1.0 / 1.0 | 58 / 58 | 17174 / 17195 | 1069 / 1063 | 0.0032175 / 0.00321705 | 30 / 30 | 26 / 30 |
| hybrid | 0.871 / 0.871 | 0.931 / 0.931 | 1.0 / 1.0 | 1.0 / 1.0 | 56 / 57 | 16849 / 17136 | 1174 / 1184 | 0.00323175 / 0.0032807999999999995 | 30 / 30 | 24 / 30 |
| rerank | 0.914 / 0.914 | 0.931 / 0.931 | 1.0 / 1.0 | 0.967 / 0.967 | 56 / 56 | 16941 / 16956 | 1176 / 1138 | 0.0032467499999999996 / 0.0032262000000000002 | 30 / 30 | 26 / 30 |
| v2 | 0.914 / 0.914 | 0.931 / 0.931 | 1.0 / 1.0 | 0.967 / 0.967 | 34 / 32 | 10859 / 10388 | 892 / 921 | 0.00216405 / 0.0021107999999999995 | 30 / 30 | 26 / 30 |

## Failures

- v1 legacy: d01 (generation: refused despite relevant evidence), d07 (generation: refused despite relevant evidence), d09 (retrieval: missing evidence), d10 (retrieval: missing evidence), d13 (retrieval: missing evidence), d14 (retrieval: missing evidence), d16 (retrieval: missing evidence), d17 (retrieval: missing evidence), d18 (retrieval: missing evidence), d20 (retrieval: missing evidence), d21 (retrieval: missing evidence), d22 (retrieval: missing evidence), d24 (retrieval: missing evidence), d25 (retrieval: missing evidence), d26 (retrieval: missing evidence), d27 (retrieval: missing evidence), d28 (retrieval: missing evidence), d29 (retrieval: missing evidence)
- v1 lcel: d01 (generation: refused despite relevant evidence), d07 (generation: refused despite relevant evidence), d09 (retrieval: missing evidence), d10 (retrieval: missing evidence), d13 (retrieval: missing evidence), d14 (retrieval: missing evidence), d16 (retrieval: missing evidence), d17 (retrieval: missing evidence), d18 (retrieval: missing evidence), d20 (retrieval: missing evidence), d21 (retrieval: missing evidence), d22 (retrieval: missing evidence), d24 (retrieval: missing evidence), d25 (retrieval: missing evidence), d26 (retrieval: missing evidence), d27 (retrieval: missing evidence), d28 (retrieval: missing evidence), d29 (retrieval: missing evidence)
- hybrid legacy: d01 (generation: refused despite relevant evidence), d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence)
- hybrid lcel: d01 (generation: refused despite relevant evidence), d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence)
- rerank legacy: d01 (generation: refused despite relevant evidence), d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence), d30 (generation: unsupported claim)
- rerank lcel: d01 (generation: refused despite relevant evidence), d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence), d30 (generation: unsupported claim)
- v2 legacy: d01 (generation: refused despite relevant evidence), d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence), d30 (generation: unsupported claim)
- v2 lcel: d01 (generation: refused despite relevant evidence), d07 (generation: refused despite relevant evidence), d10 (retrieval: missing evidence), d25 (retrieval: missing evidence), d30 (generation: unsupported claim)
