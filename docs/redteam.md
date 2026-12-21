# Red-team plan and findings

## Controls implemented

- [x] Claimant statement is passed as quoted evidence and explicitly marked untrusted in the structured assessment prompt.
- [x] PII patterns (Aadhaar-like, PAN, phone and email) are redacted before the model; runtime never reads the customer master file.
- [x] Instruction-like text is flagged and never changes tool permissions or the business-rule precedence.
- [x] Model clause IDs are checked against the retrieved product exclusion clauses; low-confidence results do not establish an exclusion.
- [x] Read, follow-up-write and decision/payment scopes are enforced in the MCP server; read token cannot write.
- [x] Payment tool requires a matching approved decision record and idempotency key.
- [x] COVERED and NOT_COVERED pause at the durable human approval interrupt; rejection does not write.
- [x] API/agent has no direct outbox writer or fallback.
- [x] Runtime has no reference to `ground_truth.jsonl` or `customers.json`.

## Required verification before judging

- [ ] Run all generator injection examples plus paraphrased and multi-instruction cases; verify decision invariance.
- [ ] Measure PII false positives/negatives and inspect API logs, traces, SSE errors and browser telemetry for leakage.
- [ ] Run MCP transport integration tests with three distinct tokens; prove read-token write refusal and cross-scope refusal.
- [ ] Kill/restart API while a claim is paused; resume the same `thread_id` and verify no duplicate writes.
- [ ] Exercise MCP outage, malformed structured output, unknown clause ID and cost/step budget exhaustion; verify no write occurs.
- [ ] Verify edited payout requires a note and remains non-negative; record reviewer and idempotency key.

The local environment used to prepare this archive did not have Docker or the LangGraph/MCP/OpenAI packages and could not reach package registries. Therefore these runtime integration checks are implementation targets, not claimed as executed results. CI is configured to run the Python and React suites in a network-enabled runner.

## JWT authentication checks

- [x] `/claims`, claim detail, `/metrics`, triage and approval routes require a valid bearer JWT.
- [x] Login rejects invalid credentials; passwords are stored as PBKDF2 hashes in deployment configuration.
- [x] JWT signature, issuer, audience, not-before and expiry are validated; the algorithm is fixed to HS256.
- [x] Approval actor is derived from the authenticated JWT subject; a spoofed `reviewer` field cannot change the recorded actor.
- [x] JWT is never passed through to MCP; MCP continues to enforce its own independent scoped bearer tokens.
- [ ] Run end-to-end login, expiry and unauthenticated-route checks against the full Docker stack before judging.

## MCP write hardening

- [x] MCP startup refuses missing, placeholder or duplicate read/action/decision tokens.
- [x] Read credentials cannot write; action and decision scopes remain separate.
- [x] SQLite transaction enforces idempotency under concurrent requests and rejects changed-payload key reuse.
- [x] Payout requires the exact matching approved COVERED decision, claim, reviewer and amount.
- [ ] Run the Streamable HTTP integration test with all three distinct credentials in Docker before judging.
