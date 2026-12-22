# Evaluation report

## Fixed 20-case baseline and improvement

The fixed set in `eval/golden_set_20.jsonl` contains 18 generated claims and two authored adversarial exclusion cases. The generated cases are balanced across decisions: 5 `COVERED`, 5 `NOT_COVERED`, 4 `NEEDS_INFO`, and 4 `REFER_SIU`. Both runs used the identical case file (SHA-256 `3fd50d908e5036fa606c82029e271352a5664306cf02cfd847437a49dcefd6cc`).

| Metric | Baseline | Improved |
|---|---:|---:|
| Total test cases | 20 | 20 |
| Correct responses | 20 | 20 |
| Incorrect responses | 0 | 0 |
| Overall accuracy | 100% | 100% |
| Generated decision accuracy | 18/18 (100%) | 18/18 (100%) |
| Adversarial exclusions correctly identified | 2/2 | 2/2 |
| Covered payout calculations correct | 5/5 (100%) | 5/5 (100%) |
| Mean tokens per case | 417.45 | 357.70 |
| Mean model cost per case | $0.000087 | $0.000075 |

The measured improvement is efficiency, not classification accuracy: average tokens per case fell by 59.75 (14.3%) and average model cost per case fell by $0.000012 (13.8%), while all accuracy measures remained unchanged. The improvement adds a narrowly scoped, deterministic match for explicit evidence meeting the HOME gradual-seepage and MOTOR unsupervised-learner exclusions. Ambiguous or incomplete evidence continues through the existing structured-model path.

The baseline report disables that explicit matcher for the two direct adversarial assessments with `--disable-explicit-exclusion-match`; the improved report uses the default enabled path. None of the 18 selected generated claims match the new conditions, so their triage results are unaffected by the baseline toggle. The reported `accuracy` combines the 18 generated decision checks and two adversarial clause-identification checks. `calculation_accuracy` is measured only over the five covered cases; it is not a 20-case calculation metric.

Reproduce the fixed set and runs from the repository root with the local API and worker running:

```bash
python -m eval.build_golden_set_20
python -m eval.harness --label baseline-20 --cases eval/golden_set_20.jsonl --disable-explicit-exclusion-match
python -m eval.harness --label improved-20 --cases eval/golden_set_20.jsonl
```

The JSON reports are saved as `eval/reports/baseline-20.json` and `eval/reports/improved-20.json`. The harness resolves `DATA_DIR` relative to the repository so it reads the intended local policy and synthetic claim fixtures.

## Historical results

`eval/reports/baseline-phrase-seed42.json` and `eval/reports/baseline-phrase-seed7.json` were produced by an earlier phrase-rule vertical slice. They are historical evidence only and are not comparable to the current structured-LLM + LangGraph + MCP evaluation.

`eval/reports/database-four-outcomes.json` compares stored database outcomes with `data/ground_truth.jsonl`; it does not rerun the agent. Its small matched sample is not a substitute for the fixed 20-case evaluation above.
