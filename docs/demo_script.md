# ClaimSense 20-minute demo script

| Time | Segment | Evidence / owner |
|---|---|---|
| 0–3 min | Problem, users, scope and success metrics | `docs/framing.md` |
| 3–8 min | Architecture: LangGraph state, SQLite checkpoint, MCP scopes, retrieval and LLM-vs-code split | `docs/architecture.md`, `docs/decisions.md` |
| 8–10 min | Open queue, select claim, stream triage, expand clause evidence and payout breakdown | React client |
| 10–11 min | Approve a COVERED claim; show decision and payout MCP outbox records | approval card + `data/outbox/` |
| 11–12 min | Reject another recommendation; prove no decision/payout write | API response + outbox diff |
| 12–13 min | Show REFER_SIU and NEEDS_INFO non-payment follow-up | MCP outbox |
| 13–15 min | Trigger prompt injection or stop MCP; show flag and safe failure | red-team case |
| 15–17 min | Baseline/improved/unseen-seed evaluation, cost and latency | `eval/reports/`, `docs/eval_report.md` |
| 17–20 min | Guardrails, operational rollback, limitations and Q&A | `docs/redteam.md`, `docs/ops.md` |

Record a backup demo. Do not display customer PII, raw claimant statements, API keys or bearer tokens. Each team member should explain their owned component and its tests.
