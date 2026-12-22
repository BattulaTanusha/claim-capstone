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

## Stored database outcomes (limited sample)

`eval/reports/database-four-outcomes.json` compares the latest stored database outcome for each claim with a matching row in `data/ground_truth.jsonl`; it does not rerun the agent. Four of 80 ground-truth cases had stored outcomes. Decision accuracy was 4/4 (100%), covered payout accuracy within ₹1 was 2/2 (100%), primary-clause exact match was 4/4 (100%), and primary-clause recall was 4/4 (100%). There were no matched `NEEDS_INFO` outcomes, so missing-document accuracy is not measurable. Treat these figures as a small database snapshot, not as the full evaluation score.
