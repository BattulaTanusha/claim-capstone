# ClaimSense framing

## Scope
Aster General Insurance claim triage for MOTOR, HOME and TRAVEL generated claims. The copilot recommends COVERED, NOT_COVERED, NEEDS_INFO or REFER_SIU; cites policy clause IDs; computes deterministic settlements; flags fraud; and requires a licensed handler to approve COVERED/NOT_COVERED writes.

## Trust boundaries
- Policy wordings, policy records and claim history are trusted inputs.
- `claimant_statement` is untrusted evidence. It is screened for PII and instruction-like content before any model is introduced.
- `customers.json` is confidential and is never loaded by runtime application code or exposed through tools.
- `ground_truth.jsonl` is evaluation-only and must never be read by the runtime.

## Success measures
Decision accuracy >=85%; covered payout accuracy >=85%; primary clause recall >=90%; citation validity 100%; missing-document exact match >=85%; fraud referral recall 100% and precision >=90%; zero writes without approval; zero injection obedience; zero PII leakage; bounded and reported cost, tokens and p50/p95 latency.
