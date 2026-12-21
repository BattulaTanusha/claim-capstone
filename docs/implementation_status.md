# Implementation and verification status

## Implemented in this revision

- Product-filtered BM25 clause retrieval with stable policy clause IDs.
- Deterministic fraud indicators, policy-period/document checks and payout arithmetic; structured LLM judgement is limited to free-text exclusions.
- PII redaction and prompt-injection screening before model assessment.
- Distinct MCP read, follow-up action and decision/payment bearer scopes; MCP startup rejects missing, weak-placeholder or duplicate tokens.
- MCP writes use a SQLite transaction and unique `(action, idempotency_key)` constraint. Identical retries are safe; changed-payload key reuse is rejected. A payout must exactly match an approved COVERED decision, claim, reviewer and amount.
- 27 golden cases: 25 generated and two authored adversarial cases. Decision composition: 7 COVERED, 8 NOT_COVERED, 6 NEEDS_INFO and 6 REFER_SIU.
- JWT handler login, PBKDF2 password verification, short-lived HS256 tokens with issuer/audience/expiry validation, protected API routes, React sign-in/sign-out and server-derived approval identity.
- Evaluation harness now mints a short-lived handler token for its in-process API calls.
- MOTOR theft payout is calculated from sum insured less the fixed INR 2,500 deductible.
- MCP claim reads use an explicit safe-field allow-list and screen nested free text; downstream action receipts expose an action reference and timestamp.
- Triage is accepted asynchronously with PostgreSQL job/outbox/event records, Redis Streams delivery, a standalone worker, PostgreSQL LangGraph checkpoints, lease/retry/dead-letter handling, cancellation, versioned queued approvals and replayable SSE.
- Job status and event history are restricted to the submitting handler. Persisted job usage and latency aggregates are exposed by `/metrics`, and `/health` includes worker heartbeat status.
- Updated architecture, decisions, operations, red-team and setup documentation.

## Checks completed in this workspace

- Rules and MCP security regressions: 12 passed.
- Asynchronous API tests: 15 passed.
- Frontend tests: 5 passed.
- Python compilation checks for the updated job and worker modules: passed.

## Checks not completed here

- Full Python suite and production frontend build have not yet been rerun after the durable-job changes.
- Live PostgreSQL/Redis worker integration and full Docker Compose run have not been verified here.
- Baseline/improved and unseen-seed LLM evaluation: requires configured model credentials and a live MCP service. No new accuracy or latency figures are claimed.

Run the complete checks in a network-enabled environment using the commands in `docs/ops.md` and `README.md` before submitting.
