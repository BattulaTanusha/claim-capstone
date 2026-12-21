# Atlas Copilot Day 14 Final Report

## 1. Executive Summary

Atlas Agent adds a bounded, tool-using support workflow to Atlas Copilot. It accepts a support goal, asks the configured model to choose among three validated tools, records observations, and streams its progress to the existing React application. It is designed to retrieve ticket and knowledge-base facts rather than answer those factual questions from model memory.

Day 14 adds a manual ReAct loop, `search_kb`, `lookup_ticket`, and `calculator`; model-call, token, time, repeat, and tool-failure guards; an in-memory `AgentRun` decision log; authenticated `POST /agent/stream`; and an Agent trace mode with progressive results and source excerpts.

**Overall status: Partially verified.** The implementation and deterministic tool/loop/stream/UI tests are present. Frontend tests, type checking, production build, and the bundle-budget check have passed in recorded runs. A live-provider end-to-end run was not performed. The indexed T-1042 ticket has no SLA duration or deadline, so the requested remaining-minutes calculation cannot be grounded in the current data. The final full Python suite was not rerun after the last Day 14 regression test was added.

## 2. Architecture

```text
React ChatPanel / TracePanel
  -> authenticated POST /agent/stream
  -> FastAPI agent route
  -> manual ReAct loop <-> configured LLM tool-call adapter
  -> tool dispatcher
  -> existing Store.search_v2 for published ticket or KB chunks
  -> SSE thought / step / answer / stop events back to React
```

The frontend gets its bearer token through the existing auth layer and uses the existing API base URL and SSE frame reader. The endpoint calls `authenticate_chat_request`, applies the principal's owner scopes to retrieval tools, and passes the configured application LLM to the agent adapter. `OpenAILLM` wraps the already configured client/model; the route does not construct a second provider client.

Day 13 capabilities inherited by Day 14 include the FastAPI application, bearer authentication, persistent Chroma store, hybrid dense/BM25 retrieval and optional reranking, ticket/KB chunking, and the existing Chat UI and chat SSE path. The Day 13 RAG and chat remain available; Agent trace is an additional mode. The Day 14 loop is a manual implementation and does not add a LangChain or LangGraph agent loop. Existing LCEL/RAG lineage is described in `README.md`, `reports/day12_final_evaluation.md`, and the screenshots under `assignment-evidence/day13/`.

## 3. ReAct Agent Workflow

The loop follows **Thought → Action → Observation → Repeat → Final Answer**:

1. The model receives the user goal and the available tool schemas.
2. The model may return one or more tool calls. The loop records a brief `thought` event before dispatch.
3. The dispatcher validates and executes each call. Its result or safe failure becomes an observation and a `step` event.
4. The model receives those observations and may select another action or return a final answer.
5. The loop emits `answer` and a terminal `stop` event, or stops with a supported guard reason.

For example, for “T-1042: explain the issue, find the relevant fix, and calculate remaining SLA minutes,” an agent can first look up the exact ticket, search published guidance based on the returned issue, then use the calculator only if the retrieved evidence contains enough numeric SLA information. It should cite the KB excerpt and explicitly say when the ticket lacks an SLA value; it must not invent a deadline or result.

Tool choice is model-directed through schemas and the tool-call response, not a hard-coded question router. `lookup_ticket` is appropriate when a ticket ID is present. `search_kb` is appropriate for published guidance. `calculator` is appropriate for a numeric calculation whose inputs are already evidenced. The current indexed T-1042 record has no SLA field, so using the calculator for its remaining SLA would be unsupported.

## 4. Tool Implementation

| Tool | Purpose and implementation |
|---|---|
| `search_kb` | Validates `query` (3–500 characters) and `k` (1–8), then calls the existing `Store.search_v2` with `kind=document` and any authenticated owner scope. Returns numbered document IDs, titles, and chunk text; no hits become a safe `ToolError`. |
| `lookup_ticket` | Validates an ID matching `T-` followed by 3–6 digits. Searches `kind=ticket` chunks, then checks the exact stored ticket ID to avoid accepting a merely similar result. Returns title, chunk text, and optional indexed creation/SLA metadata. A missing match is a tool observation, not an uncaught exception. |
| `calculator` | Validates a bounded expression and evaluates only a parsed numeric AST with `+`, `-`, `*`, `/`, `%`, `**`, and unary signs. It does not call `eval` or permit names/function calls. It bounds expression length and AST size, rejects division by zero, and bounds exponents and results. |

All tool arguments are validated with Pydantic before dispatch. Expected validation and tool errors become failed observations; unexpected implementation errors are reduced to a safe tool/error-type message. Tool execution has a timeout. KB results are represented as numbered references that the trace UI links to rendered excerpts.

## 5. Agent Budgets

The defaults in `src/atlas/agent/loop.py` are:

| Guard | Default |
|---|---:|
| Model calls / rounds | 8 |
| Cumulative reported tokens | 20,000 |
| Total run wall-clock time | 30 seconds |
| Repeated identical calls allowed before correction | 2 |
| Consecutive tool failures | 5 |
| Per-tool timeout | 10 seconds |
| Provider attempts | 3 |

The loop counts provider-reported `usage.total_tokens` when available. Model-call retries are bounded. The model-call count is also bounded by the loop iteration limit. Token limits are usage limits, not a dollar-cost budget. The stop payload reports cumulative `AgentRun.tokens`; it does not report elapsed time.

## 6. Termination Conditions

Supported terminal reasons in the loop and `AgentRun.stop` are:

| Reason | Meaning |
|---|---|
| `final` | The model returned a final answer without another tool call. |
| `max_steps` | The model-call/round limit was reached. |
| `max_tokens` | Cumulative reported usage reached the token limit. |
| `max_seconds` | The run exceeded its wall-clock budget, including an in-flight call/tool timeout governed by that budget. |
| `repeated_call` | An identical call exceeded the repeat policy. |
| `tool_failed` | The consecutive tool-failure limit was reached. |
| `llm_error` | Schema construction or bounded model retries failed. |
| `cancelled` | The agent task was cancelled. |

For an identical call, the third occurrence (with the default repeat allowance of two) receives a corrective observation asking the model to change action or answer. A further identical call is logged with a stop observation and terminates the run as `repeated_call`. The implementation also stops on model/token/time/tool-failure limits and emits an answer plus stop event for loop-level termination. Route-level errors after streaming begins are converted to a safe answer and `llm_error` stop event when the connection remains available.

## 7. AgentRun Decision Log

`AgentRun` is an in-memory record containing the goal, ordered steps, model-call count, cumulative tokens, repeated-call counter, start time, answer, stop reason, and consecutive failure count. Its `seconds` property computes elapsed monotonic time. Each `Step` records the tool name, arguments, observation, success flag, execution milliseconds, and associated model token usage. The run is not persisted as a durable record by the Day 14 endpoint.

The stop event carries step count and cumulative tokens. Individual step token fields are attached to the model reply that produced the action; for a single model reply containing multiple tool calls, that reply's token count is logged with each associated step, while the run-level cumulative counter records the reply once.

## 8. Backend Streaming

`src/atlas/api/routes/agent.py` defines authenticated `POST /agent/stream`, validates a 3–500 character goal, retrieves the existing configured LLM and RAG store, builds scoped tools, and streams `text/event-stream` responses with no-cache/no-buffering headers.

| Event | Payload purpose |
|---|---|
| `thought` | Step number and brief tool-intent text. |
| `step` | Step number, tool, validated arguments, success, observation, milliseconds, and token field. |
| `answer` | Answer text, including the loop's safe stop explanation where applicable. |
| `stop` | Terminal reason, step count, and cumulative tokens. |

The route runs the agent task alongside an event queue. A disconnected client cancels the task and awaits cleanup. Since a disconnected client cannot receive a final event, browser-side cancellation is shown locally by React; server cancellation is tested independently. Failures before stream startup use HTTP errors; failures after startup are converted to safe stream events where possible.

## 9. React Trace UI

`ChatPanel` keeps the existing Chat mode as the default and exposes Agent trace as an additional mode. Mode changes are disabled while either stream is active. `TracePanel` posts through `streamAgent`, which reuses the shared SSE reader and validates event payloads before dispatch.

The panel displays an initial state, connection-waiting state, thoughts, ordered tool actions and observations, success/failure status, answer, and terminal reason/step/token summary. For successful `search_kb` steps it extracts the returned numbered excerpts and renders source anchors; inline answer references link to an excerpt. Stop aborts the request and preserves received steps without fabricating a token total. Stream and payload errors are exposed as alerts.

One UI limitation is that each KB search numbers its results from `[1]`, while inline answer-link matching chooses the first extracted source with a matching number. Answers citing multiple separate KB searches may therefore have ambiguous inline links; source entries remain individually labeled by step.

## 10. Testing and Validation

Relevant test files:

- Agent loop/tools/decision behavior: `tests/agent/test_agent.py`
- Authenticated SSE, route errors, disconnect cancellation, repeated calls: `tests/api/test_agent_stream.py`
- Existing chat and stream regression coverage: `tests/api/test_chat_stream.py`, `tests/api/test_ask_auth.py`, `tests/chains/test_rag_chain.py`, `tests/rag/test_ask.py`, `tests/rag/test_store.py`, and `tests/chains/test_a13_pipeline.py`
- Frontend stream and trace coverage: `web/src/api/sse.test.ts`, `web/src/components/TracePanel.test.tsx`, and `web/src/components/ChatPanel.test.tsx`

Recorded evidence:

| Validation | Result |
|---|---|
| Focused TracePanel suite after inline-citation and repeated-call UI coverage | 5 passed. |
| Agent API stream test module after repeated-call SSE test was added | 7 passed. |
| Complete frontend suite after the latest UI test | Exit code 0. The final terminal output did not include a test-count summary. An earlier full run before the last UI case reported 53 passed across 8 files. |
| TypeScript check | `tsc --noEmit` completed without diagnostics. |
| Production build | Vite build succeeded. |
| Bundle budget | Passed: entry JS 91.5 KiB / 120 KiB; all JS 111.9 KiB / 350 KiB; CSS 4.7 KiB / 80 KiB. |
| Backend full suite before the last API regression test | 188 tests collected; `pytest --no-cov -q` returned exit code 0. |
| Backend after the last API regression test | The affected `tests/api/test_agent_stream.py` module passed all 7 tests. A full rerun after that addition was not completed. |
| Coverage-instrumented timeout test | A run observed `test_chat_stream_timeout_reports_retrieval_stage` timing out at `chain_start` rather than `retrieval`; the isolated test passed with coverage disabled. The coverage-instrumented full-suite invocation did not provide a conclusive final suite summary. |
| Live-provider end-to-end | Not run. No `OPENAI_API_KEY`/`ATLAS_LLM_API_KEY` or `ATLAS_BEARER_TOKEN` was present in the process environment. |

The final persisted index was inspected read-only: it contains 1,188 chunks and one T-1042 chunk titled “MFA code not arriving.” Its indexed metadata includes category `hardware`, priority `low`, status `open`, and tags `mfa,sso`; it has no SLA duration or due-time field. The raw `data/tickets.csv` row has a creation timestamp, but the persisted chunk predates the `created_at` chunk metadata addition. No end-to-end SLA calculation or live-provider tool selection is claimed.

## 11. Production Considerations

The existing README describes the SQLite conversation-history store as suitable for the supplied single-API-instance deployment and warns against using local SQLite across multiple replicas or relying on a shared/network filesystem. For horizontal scaling, migrate conversation history to PostgreSQL before adding API replicas: define equivalent session/message tables and indexes, preserve bearer-derived identity and ownership checks, migrate existing SQLite rows, and validate transactional history writes. Keep the Chroma/index persistence on storage designed to be shared consistently by replicas, or move to a shared vector database; a process-local or per-container index will otherwise diverge. Store LLM credentials and bearer tokens in deployment secrets, not frontend configuration.

The following is a target production topology, not the current deployment. It replaces local SQLite with shared PostgreSQL and makes the RAG index available through shared vector storage:

```mermaid
flowchart LR
  Browser[React client] --> LB[Load balancer]
  LB --> API1[FastAPI instance A]
  LB --> API2[FastAPI instance B]
  API1 --> PG[(PostgreSQL\nconversation history)]
  API2 --> PG
  API1 --> VS[(Shared vector storage\nRAG index)]
  API2 --> VS
  API1 --> LLM[Configured LLM provider]
  API2 --> LLM
```

Day 14's `AgentRun` decision log is not written to SQLite or another durable store. Persistent run history, retention policy, and access controls would need a separate design if production auditability is required.

## 12. Cost and Latency Analysis

The agent records provider-reported total tokens, per-step tool execution milliseconds, model-call count, and total monotonic run time in memory. The stream exposes cumulative tokens and step count; it does not expose total elapsed time or persist per-run telemetry. There are no recorded Day 14 production token/cost/latency samples in the repository.

`src/atlas/llm/cost.py` has model pricing for other LLM flows, including `gpt-4o-mini`, but the agent loop does not call `cost_usd`, reserve a dollar budget, or write `RequestTelemetry`. The agent's 20,000-token ceiling is not a monetary cap. The current usage object exposes total tokens, not the input/output split required for the existing price calculation. Therefore no Day 14 USD estimate is supportable. Agent-specific cost and latency telemetry, including input/output usage where available, is a future improvement. Day 12 RAG evaluation costs in `reports/day12_final_evaluation.md` are not Day 14 agent costs and are not reused here.

The existing pricing helper estimates cost from the selected model's input and output rates per million tokens:

```text
cost_usd = (input_tokens * input_price_per_million
          + output_tokens * output_price_per_million) / 1,000,000
```

Those rates are selected by `price_for(model)` in `src/atlas/llm/cost.py`. Actual Day 14 agent cost cannot be calculated until input and output token usage are separately available and recorded; the agent currently records only total tokens. No USD value is estimated here.

The configured 30-second run and 10-second per-tool limits bound execution but are not measured latency results. First-use embedding/reranker initialization and external provider latency can affect observed duration; no live Day 14 latency benchmark was recorded.

## 13. Limitations and Future Improvements

- The requested live-provider E2E and real model-selected sequence have not been verified; credentials were unavailable.
- The persisted T-1042 index record lacks SLA duration/deadline data, so remaining SLA minutes cannot be computed from the current index. Reindexing after the `created_at` metadata addition would make creation time searchable but would not itself supply an SLA target or due time.
- The full backend suite was not rerun after the final repeated-call API test was added. The coverage-instrumented timeout-stage test is timing-sensitive; investigate the test deadline/setup rather than weakening chat behavior without evidence.
- Agent runs are not durably persisted, and there is no agent-specific cost, input/output token, or latency telemetry.
- Inline citations can be ambiguous when multiple KB searches return the same local citation number.
- The configured budgets are in-memory request limits; production concurrency, queueing, shared index persistence, model-provider quotas, and multi-instance history need deployment-level planning.
- The Day 14 scenario can return an issue and KB advice from current indexed data, but must state that SLA minutes are unavailable unless an SLA duration or deadline is added to the published ticket record and index.

## 14. Conclusion

Day 14 adds a bounded tool-using agent, authenticated SSE transport, and an incremental React trace while reusing Atlas's existing auth, LLM client configuration, and RAG/ticket index. Deterministic tests cover tool validation, loop budgets, repeat detection, stream behavior, authentication, cancellation, citations, and trace rendering. Frontend production checks passed.

The work is **implemented and partially verified**, not fully end-to-end certified. Final completion evidence still needs a post-test-addition full Python suite run, a conclusive coverage-mode result for the timing-sensitive chat test, and a live-provider scenario using ticket data that includes sufficient SLA fields. No SLA calculation or live run is claimed in this report.