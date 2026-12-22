# Operations and observability

## Health

`GET /health` reports data availability, LLM/JWT/MCP configuration, PostgreSQL and Redis reachability, and whether a worker heartbeat is present. The service is degraded when required configuration or dependencies are unavailable. Configure the OpenAI-compatible endpoint, a handler username/password hash/JWT secret, PostgreSQL and Redis URLs, and three independent MCP bearer tokens before starting the demo. `/health` is public; `/metrics` requires a valid handler JWT.

## Metrics

`GET /metrics` exposes job-state counts and persisted run, token, model-cost and p50/p95 latency aggregates alongside process counters. Triage requests return `202 Accepted`; clients follow `/triage/jobs/{job_id}/events` and may reconnect with `Last-Event-ID`. The PostgreSQL job row and event history are authoritative; Redis Streams is only the worker delivery transport. Approval is queued and resumes through the worker. Configure model input/output USD-per-million rates to match the selected endpoint. `MAX_STEPS`, `MAX_TOKENS_PER_CLAIM` and `MAX_COST_USD_PER_CLAIM` bound the run; a budget stop does not reach MCP action tools.

Prometheus scrapes the worker at `worker:9000` using `monitoring/prometheus.yml`; the local Prometheus UI is available at `http://localhost:9090` when the Compose stack is running. The `claimsense_graph_node_executions_total` and `claimsense_graph_node_duration_seconds` metrics are labeled only by fixed graph-node name and outcome, never by claim ID or claimant data. `claimsense_graph_runs_total` and `claimsense_graph_run_duration_seconds` measure worker graph passes, including persistence. These are aggregate metrics, not individual distributed traces.

## LangSmith traces

The worker wraps each `graph.astream` pass in LangSmith's `tracing_context`; LangGraph supplies the graph and node spans. The shared OpenAI-compatible `httpx` completion client and MCP client are explicitly traced as LLM and tool runs, respectively. Their spans inherit the active graph/node parent when invoked from triage. API-side policy Q&A LLM calls are traced as standalone LLM runs.

Tracing is enabled only when both `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` are present. Configure `LANGSMITH_PROJECT` to select the project. Client-level input/output filters redact free text, identifiers, amounts, and unapproved fields before export. LLM runs retain only message roles, model/schema labels, and provider token usage; tool runs retain the tool name and safe result counts. The random worker job UUID (`execution_id`) and `execution_phase` (`initial` or `resume`) correlate separate trace passes around approval without logging claim IDs. A resume is a new graph invocation and therefore a separate trace, not an artificial continuation of the paused trace. Trace setup/export failures are logged without failing claim processing.

For a real integration check, set the LangSmith variables in the local `backend/.env` (do not commit that file), rebuild/restart the worker and API, submit a test claim using synthetic data, then filter the configured LangSmith project for `workflow=claim_triage`. Confirm initial and, if approved, resume passes share `execution_id`, and that inputs/outputs contain no raw claim data. Unit tests use fake credentials and do not send traces to LangSmith.

## CI and deployment

CI installs the Python project, runs pytest and compile checks, then runs `npm ci` and the React production build. Ensure `backend/.env` follows `backend/.env.example`, merging missing settings without replacing existing secrets; `docker compose --env-file backend/.env up --build` starts web/API/worker/Redis/MCP/PostgreSQL, Prometheus, and LangSmith tracing when enabled. Configure `API_DATABASE_URL`, `WORKER_DATABASE_URL` and `MCP_DATABASE_URL` with separate roles where available; the Compose defaults share the local development user. The MCP database role should be read-only for claims/policies/history. Persist the PostgreSQL data volume and the MCP action outbox volume. Run `python scripts/validate_mcp_transport.py` against the live MCP endpoint to confirm tool registration and read-token refusal before the demo. Verify `/auth/login`, expired-token rejection, job owner isolation, event replay, and approval actor identity from JWT. Keep `.env` out of version control.

## Operational checklist

- Verify `/health` shows PostgreSQL, Redis, worker heartbeat, MCP, LLM and JWT ready.
- Submit a triage request with an idempotency key; confirm retrying the same request returns the same job.
- Verify job events replay from `Last-Event-ID`, and another handler cannot read the job or its events.
- Verify `/metrics` reflects completed persisted jobs and their usage aggregates.
- Verify Prometheus target `claimsense-worker` is UP and graph node metrics appear after a triage pass.
- Verify `data/outbox/actions.jsonl` only changes after the expected MCP action and that decision/payment entries share approval metadata and idempotency key.
- Preserve checkpoint DB and outbox for audit. Follow `docs/rollback.md` if reverting.
