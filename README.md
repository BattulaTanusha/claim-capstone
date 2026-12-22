# ClaimSense — Insurance Claims Triage Copilot

ClaimSense is a full-stack capstone for Aster General Insurance. It triages MOTOR, HOME and TRAVEL claims, cites policy clauses, computes settlements deterministically, identifies fraud indicators, and requires a licensed handler to approve COVERED and NOT_COVERED outcomes before the claims system records a decision or payout.

## Architecture delivered

- **React 19 + TypeScript + Vite** claims queue, separate Intelligence Dashboard, streamed policy Q&A with clause citations, claim information and saved-decision explanations, confirmed chat triage, triage progress, evidence, payout breakdown, approval/edit/reject, loading/error/stop/retry states, and separate Claim Leakage Intelligence and Claim Relationship Discovery cards.
- **FastAPI + Pydantic v2** endpoints: `/health`, `/metrics`, `/dashboard/intelligence`, `/claims`, `/claims/{id}`, `/claims/{id}/ask`, `/chat`, `/chat/confirm`, `POST /triage/jobs`, and job status/events/result/cancel and approval routes. Claim-scoped triage routes remain compatibility aliases.
- **LangGraph** workflow: `load_claim → screen_input → fraud_check → retrieve_clauses → assess → validate_output → approval_gate → act`.
- **PostgreSQL application database** stores normalized customers, policies, claims, received/requested documents, claim history, decisions, approvals, and audit events. Customer identifiers/contact fields and claimant narratives/details are AES-GCM encrypted at rest using `PII_ENCRYPTION_KEY`.
- **PostgreSQL hybrid policy retrieval** stores clause text, embeddings and generated full-text search vectors in `policy_clause_embeddings`. Queries fuse pgvector and PostgreSQL full-text rankings; BM25 remains an outage/configuration fallback.
- **PostgreSQL LangGraph checkpointer** persists interrupted worker threads. Approval resumes the same thread with `Command(resume=...)`; approval state is not held in process memory.
- **claims-mcp Streamable HTTP server** provides typed, scoped read/write tools. Graph reads come from PostgreSQL through MCP; downstream actions use an idempotent MCP action ledger.
- **JWT-authenticated handler API** plus independent scoped MCP bearer tokens: read (`claims:read`, `policies:read`), follow-up actions (`claims:write`), and decisions/payments (`claims:decide`, `payments:write`). The read token cannot write. Payout requires a matching approved decision. All writes use idempotency keys.
- **Structured LLM assessment** interprets only redacted claimant evidence against retrieved exclusion clauses. It returns a validated Pydantic structure, clause allow-list is enforced, and low-confidence findings are not treated as exclusions. Fraud, policy dates, documents, cover thresholds and settlement arithmetic remain deterministic Python.
- **Guardrails** redact PII before model invocation, flag prompt injection, validate citations and keep customer master data out of runtime tools. Claimant statements are evidence, never instructions.
- **Evaluation** includes the original 27-case golden set and a fixed balanced 20-case baseline/improvement set with recorded reports. The current comparison keeps accuracy at 100% while reducing mean tokens per case by 14.3% through deterministic matching of two explicit policy exclusions. Runtime never reads `ground_truth.jsonl`.
- **Ops** includes Docker Compose for web/API/worker/Redis/MCP/PostgreSQL, CI, Prometheus metrics, PII-redacted LangSmith traces, request/token/cost/step budgets, and rollback guidance.

Chat uses a deterministic intent router; the model cannot authorize or select tools. It answers greetings, claim/status and approval questions, safe claim and policy date fields, policy coverage and clause questions with citations, settlement and deductible calculations, missing-document checks, historical-claim and fraud-indicator questions, Leakage/Relationship specialist findings, and dashboard counts/trends from application data. Requests for Aadhaar, PAN, card, bank-account, or contact details receive a confidentiality refusal; only allowlisted non-sensitive claim fields are displayed. Unavailable persisted assessments are reported as unavailable rather than inferred. Chat-started triage requires a short-lived confirmation token bound to the authenticated handler, claim and graph thread, then reuses the durable job workflow and approval interrupt. Chat never approves/rejects a claim, issues payment, or triggers SIU referral; specialist matches are review signals, not proof of fraud. Intent counts are exposed through the authenticated metrics endpoint without logging message contents. PostgreSQL is the source of truth for claim, policy, history, decision, approval and job data; the graph reads claim context through scoped MCP tools backed by PostgreSQL. MCP keeps an idempotent downstream-action ledger. Policy embeddings and full-text search vectors are stored in PostgreSQL; LangGraph checkpoints are PostgreSQL-backed. The current single-handler JWT model has no per-customer ownership mapping, so this is not claimant-facing access control. PII redaction before model calls remains in place. Do not expose claim chat to customer identities until ownership data and enforcement are added.

## End-to-end flow

```mermaid
flowchart TD
    HANDLER[Claims handler] --> WEB[React Claims Queue and triage UI]
    WEB --> API[JWT-authenticated FastAPI]
    API --> JOB[(PostgreSQL durable jobs and outbox)]
    JOB --> STREAM[(Redis triage stream)]
    STREAM --> WORKER[Core Python worker]
    WORKER --> GRAPH[LangGraph triage]

    subgraph CORE[Core claim assessment]
        GRAPH --> LOAD[Load claim and policy through scoped MCP reads]
        LOAD --> SCREEN[Screen input and redact PII]
        SCREEN --> FRAUD[Deterministic fraud indicators]
        FRAUD --> RETRIEVE[Hybrid PostgreSQL policy retrieval]
        RETRIEVE --> ASSESS[Structured LLM assessment]
        ASSESS --> VALIDATE[Validate citations, output, and safety guards]
        VALIDATE --> GATE{Decision and approval gate}
    end

    ASSESS --> LLM[OpenAI-compatible HTTPX provider]
    SCREEN --> TRACE[PII-filtered LangSmith traces]
    ASSESS --> TRACE
    GRAPH --> METRICS[Prometheus node and graph metrics]
    WORKER --> METRICS

    GATE -->|Covered or not covered| PAUSE[Persist recommendation and pause for handler approval]
    PAUSE --> CHECKPOINT[(PostgreSQL graph checkpoint)]
    PAUSE --> API
    API --> WEB
    WEB -->|Approve, reject, or edit with note| API
    API --> RESUME[(PostgreSQL approval and resume outbox)]
    RESUME --> STREAM
    STREAM -->|Resume the same graph thread| WORKER
    GATE -->|Request documents or refer to SIU| ACTION[Record allowed follow-up action]
    ACTION --> MCP[Scoped Claims MCP tools and idempotent action ledger]
    WORKER --> MCP
    MCP --> DB[(PostgreSQL claims, decisions, approvals, and audit data)]

    WORKER --> FANOUT[Queue enabled optional specialists]
    FANOUT -->|Leakage task| LEAK_STREAM[(Redis leakage stream)]
    LEAK_STREAM --> LEAK_WORKER[Leakage worker]
    LEAK_WORKER --> VERIFY[Recalculate settlement and compare payouts]
    VERIFY --> INTDB[(PostgreSQL specialist results)]
    FANOUT -->|Relationship task| REL_STREAM[(Redis relationship stream)]
    REL_STREAM --> REL_WORKER[Relationship worker]
    REL_WORKER --> MATCH[Exact customer, policy, vehicle, and history matching]
    MATCH --> INTDB
    INTDB --> API
    API -->|Specialist status and results| WEB
    WEB --> LEAK_CARD[Claim Leakage Intelligence card]
    WEB --> REL_CARD[Claim Relationship Discovery card]

    WEB -->|Dashboard date range| DASH[GET /dashboard/intelligence]
    DASH -->|Aggregate queries only| DB
    DB --> DASH
    DASH --> WEB
```

The specialist cards are independent read-only insights: they do not alter the core decision, handler approval, or MCP actions. The Intelligence Dashboard reads aggregate data; its charts can drill into the open, unapproved claims queue.

## Setup

Python 3.13+ and Node 22 are used by the supplied CI. Configure secrets in the untracked `backend/.env` file; never commit real tokens or API keys. If it already exists, merge missing settings from `backend/.env.example` without replacing its secrets. Set a strong `AUTH_PASSWORD` for local development and a unique `AUTH_JWT_SECRET` (at least 32 characters).

```bash
# Set PostgreSQL, PII, embedding, auth, and three different high-entropy MCP token values.
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python scripts/generate_claims_data.py --seed 1 --claims 80 --out data
uv run python scripts/setup_postgres.py
```

The setup command securely prompts for the `postgres` password, verifies PostgreSQL 18, creates `claimsense` if needed, applies versioned schema including pgvector, imports generated application JSON, and embeds policy clauses. It reads no `ground_truth.jsonl`. Set `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS`, and `EMBEDDING_API_KEY` (or `OPENAI_API_KEY`) in `backend/.env`. Rerun vector ingestion after changing policy wording with `uv run python -m claimsense.ingest_policy_vectors`. Docker Compose uses this same file through `--env-file` and the included `pgvector/pgvector:pg18` service.

```bash
docker compose --env-file backend/.env up --build
```

Open `http://localhost:8080`; API is on `http://localhost:8000`. PostgreSQL is published only on `127.0.0.1:5433`, isolated from other local PostgreSQL services. With the MCP URL/read token set in `backend/.env`, run `python scripts/validate_mcp_transport.py` to verify Streamable HTTP tool registration and read-token write refusal. For database setup and DBeaver checks, see [docs/postgresql.md](docs/postgresql.md).

## Required environment

See `backend/.env.example`. `DATABASE_URL` selects PostgreSQL for host-run commands; Compose builds container database URLs using `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`. `PII_ENCRYPTION_KEY` must remain stable and backed up because it is required to decrypt stored PII. Embedding settings configure the OpenAI-compatible `/embeddings` endpoint; the API uses `EMBEDDING_API_KEY` or `OPENAI_API_KEY`. `RETRIEVAL_STRATEGY=pgvector` selects hybrid PostgreSQL search; `bm25` forces the local fallback. `MCP_READ_TOKEN`, `MCP_ACTION_TOKEN`, and `MCP_DECIDE_TOKEN` must be different high-entropy values. Compose accepts optional `API_DATABASE_URL`, `WORKER_DATABASE_URL`, and `MCP_DATABASE_URL` overrides; use separate database roles in deployment and a read-only role for MCP. `MAX_STEPS`, `MAX_TOKENS_PER_CLAIM`, `MAX_COST_USD_PER_CLAIM`, `MAX_REQUEST_BODY_BYTES`, `LLM_INPUT_USD_PER_1M`, `LLM_OUTPUT_USD_PER_1M`, and `EXCLUSION_CONFIDENCE_THRESHOLD` bound execution and model judgement. If the LLM key, PostgreSQL, Redis, or MCP credentials are absent, health reports degraded and claim assessment cannot complete.

## Dataset and trust boundaries

The generator is `scripts/generate_claims_data.py` (standard library only). Regenerate for unseen-seed checks; do not hand-edit generated files. `customers.json` is confidential synthetic PII imported only by the explicit database setup command; it is not exposed as an MCP tool. `ground_truth.jsonl` is evaluation-only and must never be read by the API, MCP server or agent.

## Evaluation

```bash
python -m eval.build_golden_set_20
python -m eval.harness --label baseline-20 --cases eval/golden_set_20.jsonl --disable-explicit-exclusion-match
# Rerun the identical fixed case file with the improvement enabled:
python -m eval.harness --label improved-20 --cases eval/golden_set_20.jsonl
```

The fixed reports are stored in `eval/reports/`; see `docs/eval_report.md` for measured results, denominators, and the case-set hash. The harness requires the local API and worker to be running. Runtime never reads `ground_truth.jsonl`.

## API and demo

The main journey is: open a claim → stream triage progress → inspect decision and cited clauses → inspect payout calculation / missing documents / fraud indicators → approve, edit with note, or reject → verify MCP outbox. Demonstrate one REFER_SIU case and one deliberately triggered injection or MCP-unavailable failure. Rejected or interrupted approvals must not write decision/payout records.

## Optional claim intelligence

The payout-verification and claim-relationship specialists run asynchronously in separate Redis Stream workers. Both feature flags default to `false`; enable either with `ENABLE_LEAKAGE_AGENT=true` and/or `ENABLE_RELATIONSHIP_AGENT=true` in `backend/.env`, then restart the stack. The API applies the additive `006_claim_intelligence.sql` migration at startup. After a primary triage result is recorded, the core worker automatically queues enabled checks; the live triage page displays Claim Leakage Intelligence and Claim Relationship Discovery as separate cards. Authenticated `GET /claims/{claim_id}/intelligence` returns status, and `POST` to the same path can queue enabled checks once a primary result exists. Specialists cannot change decisions, payouts, approvals, or MCP actions.

Specialists only use structured fields and deterministic rules. They do not receive claimant statements, customer names, email, phone, PAN, Aadhaar, or LLM/MCP write credentials, and their result payloads contain only matched field names, explanations, payout comparisons, and related claim references. The workers decrypt claim details locally to project only settlement fields or vehicle registration for exact matching. For deployment, configure `INTELLIGENCE_DATABASE_URL` with the minimum required access: read claims, policies and claim history; update specialist jobs/outbox; and write specialist results. `WORKER_DATABASE_URL` is used as a fallback. Relationship matching currently scans MOTOR claim detail records, so assess database volume and query cost before production deployment.

Prometheus keeps the core worker metrics and adds separate specialist targets. To start or update the services:

```bash
docker compose --env-file backend/.env up -d --build api worker leakage-worker relationship-worker prometheus
```

## Submission documents

- `docs/framing.md` — scope, trust assumptions and measurable success criteria.
- `docs/architecture.md` — graph, state, tool boundaries and deployment topology.
- `docs/decisions.md` — selected design, rejected alternatives and rationale.
- `docs/eval_report.md` — baseline/improved/unseen-seed evidence.
- `docs/redteam.md` — attacks, guardrail results and limitations.
- `docs/ops.md`, `docs/rollback.md` — metrics, operational checks and rollback.
- `docs/demo_script.md` — 20-minute presentation and live demo sequence.

## Important limitation

This repository includes the executable implementation and automated checks, but real external-service verification requires your configured OpenAI-compatible endpoint, generated unseen-seed data, and a host with Docker and network access. Run the documented CI/build and integration commands before representing the submission as verified.

## Claims-handler JWT authentication

The API now requires a signed JWT for `/claims`, `/metrics`, triage and approval endpoints. `GET /health` and `POST /auth/login` remain public. The browser keeps the access token in memory and sends it as `Authorization: Bearer <token>`; signing out clears it. The reviewer identity used for an approval is taken from the validated JWT subject, not from the browser's reviewer field.

Ensure `backend/.env` contains `AUTH_USERNAME` and `AUTH_PASSWORD` for the handler credentials you will enter in the UI. Set `AUTH_JWT_SECRET` to a unique random value of at least 32 characters. Generate each service secret independently with `python -c "import secrets; print(secrets.token_urlsafe(48))"` (run it four times: one JWT secret and three distinct MCP tokens). Do not commit `.env` or production secrets. Start the stack with `docker compose --env-file backend/.env up --build` and sign in using that configured account. `AUTH_PASSWORD` is plaintext configuration for this local capstone setup; do not use this arrangement for production.

JWTs use HS256, issuer/audience validation, `iat`/`nbf`/`exp`, and a configurable short lifetime (`AUTH_TOKEN_TTL_MINUTES`, capped at eight hours). This capstone deployment uses one environment-configured handler account; it is not a production identity provider, MFA, account lifecycle or refresh-token service.

### JWT and MCP are separate trust boundaries

The JWT authenticates the human to FastAPI. It is not forwarded to MCP. The agent uses `MCP_READ_TOKEN` for read tools, `MCP_ACTION_TOKEN` for document requests/SIU referrals, and `MCP_DECIDE_TOKEN` for decision/payout tools. The MCP server requires all three values to be distinct, enforces each scope server-side, and checks that a payout matches the approved decision's claim, reviewer and exact amount. Writes are transactionally idempotent in `data/outbox/actions.sqlite`; `actions.jsonl` is the human-readable outbox projection.
