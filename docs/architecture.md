# ClaimSense architecture

## Runtime topology

```mermaid
flowchart LR
  UI[React 19 / Vite] -->|JWT login + Bearer REST/SSE| API[FastAPI]
  API -->|transactional enqueue| PG[(PostgreSQL jobs, outbox, events, application data)]
  PG -->|outbox dispatch| R[(Redis Streams)]
  R --> W[Claims worker]
  W -->|lease and event history| PG
  W --> G[LangGraph state machine]
  G --> CP[(PostgreSQL checkpointer)]
  G -->|scoped reads and idempotent actions| MCP[claims-mcp / Streamable HTTP]
  MCP -->|read operational records| PG
  MCP --> OUTBOX[(SQLite transactional outbox)]
  G --> RET[pgvector cosine retrieval]
  RET --> PG
  RET -. fallback .-> BM[BM25 Markdown index]
  G --> LLM[Structured exclusion assessment]
```

## Graph and state

`load_claim → screen_input → fraud_check → retrieve_clauses → assess → validate_output → approval_gate → act`.

The state contains the claim, policy, claim history, redacted statement, guard codes, fraud indicators, retrieved clause hits, structured exclusion assessment, deterministic payout breakdown, decision, reviewer action and final result. A stable `thread_id` is the LangGraph configurable thread key. The API accepts triage requests with `202 Accepted` at `POST /triage/jobs` (and the claim-scoped compatibility route) with a required idempotency key, writing a job and outbox message in one PostgreSQL transaction. The standalone worker dispatches the outbox to a Redis Streams consumer group, claims jobs under PostgreSQL leases, and runs the graph with `AsyncPostgresSaver`. Approval responses are version-bound and idempotent, queued through the same outbox, and resume the same checkpoint with `Command(resume=approval_payload)`. Persisted events support `Last-Event-ID` replay; the worker acknowledges a stream entry only after a DB lease allowed it to process the job. Cancellation is checked at graph boundaries.

## Deterministic vs model judgement

Fraud indicators, policy period, required documents, baggage delay threshold, payout arithmetic, clause existence and approval policy are deterministic Python. The model only interprets redacted claimant evidence against product exclusion clauses retrieved from the policy corpus. Policy clauses are embedded through the configured OpenAI-compatible embeddings endpoint and stored in PostgreSQL `policy_clause_embeddings`, keyed by clause ID and tagged with content hash, model and dimensions. Queries fuse PostgreSQL full-text and pgvector rankings with reciprocal-rank fusion and strict product/general-clause filtering. Unchanged clauses are skipped before calling the embedding service. BM25 over Markdown is the fallback when PostgreSQL/vector search is unavailable, and can be forced with `RETRIEVAL_STRATEGY=bm25`. Structured Pydantic output is validated; cited clause IDs must belong to the supplied clauses; low-confidence outputs are treated as no established exclusion. Claimant text is explicitly untrusted and never used as model instructions.

## MCP boundary

PostgreSQL is the source of truth for normalized customer, policy, claim, document, history, decision, approval and audit data. The graph reads claim, policy and history through scoped MCP tools backed by PostgreSQL; the API uses PostgreSQL repositories for its own queue and status operations. Customer identifiers/contact fields, claim narratives/details and reviewer notes are encrypted with AES-GCM. MCP ClientSession over Streamable HTTP handles idempotent downstream follow-up/decision/payment actions. `claims-mcp` enforces scopes server-side, minimizes read responses, and keeps its SQLite ledger for action idempotency/receipts rather than as the claims system of record. The MCP client has an explicit tool allow-list in graph code. Tool failures become controlled worker errors and follow the configured retry/dead-letter path.

## Trust and safety boundaries

- `policy_wordings/` and the generated JSON files are seed inputs; PostgreSQL is the runtime application data source.
- `claimant_statement` is untrusted evidence, screened and redacted before any model call.
- `customers.json` is confidential seed input; its PII fields are encrypted before storage in PostgreSQL.
- `ground_truth.jsonl` is evaluation-only and is not imported by runtime code.
- COVERED and NOT_COVERED pause for human approval; rejection and interruption perform no write.
- NEEDS_INFO and REFER_SIU create non-payment follow-up actions through MCP.
- Step, token and per-claim cost budgets stop the graph before any action node.

## Deployment

Docker Compose runs `web`, `api`, `worker`, `redis`, `claims-mcp`, and a ClaimSense-owned PostgreSQL 18 service with pgvector. The database is published on host port 5433 to avoid clashing with other local PostgreSQL instances. The API exposes `/health` and `/metrics`; health includes Redis worker liveness, and nginx proxies API requests and disables buffering for SSE. PostgreSQL stores jobs, transactional outbox, event history and graph checkpoints; Redis is the delivery transport, not the source of truth.

## Human authentication

React obtains a short-lived HS256 JWT from `POST /auth/login`. FastAPI validates signature, fixed algorithm, issuer, audience, `nbf` and `exp` on claim queue/detail, metrics, triage and approval routes. The approval actor is always the token subject; a client-supplied reviewer label is ignored. `GET /health` and login are public. This simple capstone account is configured with a PBKDF2 password hash and JWT secret through environment variables. JWT credentials are separate from the three MCP service credentials and are never forwarded to MCP.

## Durable and idempotent action records

The MCP server stores actions in `data/outbox/actions.sqlite` with a unique `(action, idempotency_key)` constraint and `BEGIN IMMEDIATE` transaction. Repeating an identical request returns a duplicate result; reusing the key with a different payload is rejected. A payout must match the corresponding approved COVERED decision's claim ID, reviewer and exact amount. `actions.jsonl` is the readable append-only projection for review/evaluation.
