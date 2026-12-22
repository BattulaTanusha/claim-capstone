# Operations and observability

## Health

`GET /health` reports data availability, LLM/JWT/MCP configuration, PostgreSQL and Redis reachability, and whether a worker heartbeat is present. The service is degraded when required configuration or dependencies are unavailable. Configure the OpenAI-compatible endpoint, a handler username/password hash/JWT secret, PostgreSQL and Redis URLs, and three independent MCP bearer tokens before starting the demo. `/health` is public; `/metrics` requires a valid handler JWT.

## Metrics

`GET /metrics` exposes job-state counts and persisted run, token, model-cost and p50/p95 latency aggregates alongside process counters. Triage requests return `202 Accepted`; clients follow `/triage/jobs/{job_id}/events` and may reconnect with `Last-Event-ID`. The PostgreSQL job row and event history are authoritative; Redis Streams is only the worker delivery transport. Approval is queued and resumes through the worker. Configure model input/output USD-per-million rates to match the selected endpoint. `MAX_STEPS`, `MAX_TOKENS_PER_CLAIM` and `MAX_COST_USD_PER_CLAIM` bound the run; a budget stop does not reach MCP action tools.

## CI and deployment

CI installs the Python project, runs pytest and compile checks, then runs `npm ci` and the React production build. Ensure `backend/.env` follows `backend/.env.example`, merging missing settings without replacing existing secrets; `docker compose --env-file backend/.env up --build` starts web/API/worker/Redis/MCP/PostgreSQL. Configure `API_DATABASE_URL`, `WORKER_DATABASE_URL` and `MCP_DATABASE_URL` with separate roles where available; the Compose defaults share the local development user. The MCP database role should be read-only for claims/policies/history. Persist the PostgreSQL data volume and the MCP action outbox volume. Run `python scripts/validate_mcp_transport.py` against the live MCP endpoint to confirm tool registration and read-token refusal before the demo. Verify `/auth/login`, expired-token rejection, job owner isolation, event replay, and approval actor identity from JWT. Keep `.env` out of version control.

## Operational checklist

- Verify `/health` shows PostgreSQL, Redis, worker heartbeat, MCP, LLM and JWT ready.
- Submit a triage request with an idempotency key; confirm retrying the same request returns the same job.
- Verify job events replay from `Last-Event-ID`, and another handler cannot read the job or its events.
- Verify `/metrics` reflects completed persisted jobs and their usage aggregates.
- Verify `data/outbox/actions.jsonl` only changes after the expected MCP action and that decision/payment entries share approval metadata and idempotency key.
- Preserve checkpoint DB and outbox for audit. Follow `docs/rollback.md` if reverting.
