# Evaluation report status

The project includes a balanced 27-case golden-set builder (25 generated plus two authored adversarial cases) and an HTTP evaluation harness. It scores decision accuracy, covered payout accuracy, primary-clause recall, citation validity, missing-document exact match, fraud precision/recall, injection decision accuracy, rationale PII leakage, writes without approval, tokens, cost and p50/p95 latency.

## Historical deterministic baseline

`eval/reports/baseline-phrase-seed42.json` and `eval/reports/baseline-phrase-seed7.json` were produced by the earlier phrase-rule vertical slice. They are retained as historical baseline evidence only. They are **not** results for the current structured-LLM + LangGraph + MCP implementation and must not be presented as the improved score.

## Required current run

1. Configure the OpenAI-compatible key, MCP tokens and running Streamable HTTP MCP service.
2. Generate seed 1 data (80 claims) and build `eval/golden_set.jsonl`.
3. Run the baseline version against that exact golden set and archive its JSON report.
4. Run the improved version against the unchanged golden set and archive the report.
5. Generate a fresh unseen seed (for example seed 7), rebuild the dataset using `DATA_DIR`, and run the harness without changing runtime code.
6. Update this report with measured before/after metrics, model rates, cost, token counts and any failures.

No improved or unseen-seed score is claimed here because this build environment had no network access to install LangGraph/MCP/OpenAI dependencies and no Docker runtime. Do not copy the historical 100%/zero-token figures into the improved report; those belong to the old no-LLM baseline.
