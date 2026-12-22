"""ClaimSense API: MCP-backed reads/writes and resumable LangGraph triage."""
from __future__ import annotations
import asyncio, json, logging, os, uuid
from pathlib import Path
from datetime import date
from dotenv import load_dotenv
load_dotenv()
load_dotenv(Path(__file__).resolve().parents[2] / ".env")
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from claimsense.contracts import ApprovalIn, TriageResult
from claimsense.auth import Principal, authenticate, create_access_token, create_chat_confirmation_token, require_handler, verify_chat_confirmation_token
from pydantic import BaseModel, Field
from typing import Literal
from claimsense.data import DATA_DIR
from claimsense.mcp_client import call_mcp, MCPUnavailable
from claimsense.agent.policy_qa import answer_policy_question
from claimsense.agent.rules import calculate_payout
from claimsense.agent.chat_intent import route_chat_intent
from claimsense.guards.screening import screen_claimant_text
from claimsense.retrieval.clauses import ClauseIndex
from claimsense.retrieval.vector_store import search_policy_clauses
from claimsense.database import get_pool
from claimsense.database import close_pool
from claimsense.repositories import (get_claim as pg_get_claim, get_policy as pg_get_policy,
    list_open_claims as pg_list_open_claims, get_claim_decisions as pg_get_claim_decisions,
    get_claim_history as pg_get_claim_history,
    record_decision as pg_record_decision, record_approval as pg_record_approval,
    record_requested_documents as pg_record_requested_documents)
from claimsense.agent.rules import REQUIRED, fraud_indicators
from claimsense.jobs import (
    IdempotencyConflict, JobConflict, approval_version, cancel_job, create_job,
    events_after, get_job, get_job_by_thread, job_metrics, queue_approval,
)
from claimsense.seed import apply_migrations
from claimsense.dashboard import get_dashboard_data
from claimsense.intelligence.jobs import (
    get_intelligence_status,
    latest_core_result,
    queue_intelligence_tasks,
)

COUNTERS = {"triage_runs": 0, "writes": 0, "errors": 0, "tokens": 0, "cost_usd": 0.0, "guard_hits": 0, "steps_total": 0}
CHAT_INTENTS: dict[str, int] = {}
LATENCIES: list[int] = []

def _record_result(result: dict) -> None:
    COUNTERS["triage_runs"] += 1
    COUNTERS["tokens"] += int(result.get("tokens", 0))
    COUNTERS["cost_usd"] += float(result.get("cost_usd", 0.0))
    COUNTERS["guard_hits"] += len(result.get("guard_codes", []))
    COUNTERS["steps_total"] += int(result.get("steps", 0))
    LATENCIES.append(int(result.get("latency_ms", 0)))

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        if os.getenv("DATABASE_URL"):
            await apply_migrations()
        yield
    finally:
        await close_pool()

app = FastAPI(title="ClaimSense Insurance Claims Triage Copilot", version="1.1.0", lifespan=lifespan)

class RequestBodyLimitMiddleware:
    def __init__(self, app, max_body_bytes: int):
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw_length = headers.get(b"content-length")
        if raw_length:
            try:
                if int(raw_length) > self.max_body_bytes:
                    await self._reject(send)
                    return
            except ValueError:
                pass
        chunks = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_body_bytes:
                await self._reject(send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)

    async def _reject(self, send):
        body = b'{"detail":"Request body too large"}'
        await send({"type":"http.response.start","status":413,
                    "headers":[(b"content-type",b"application/json"),(b"content-length",str(len(body)).encode())]})
        await send({"type":"http.response.body","body":body})

app.add_middleware(RequestBodyLimitMiddleware, max_body_bytes=int(os.getenv("MAX_REQUEST_BODY_BYTES", "65536")))

class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)

class TriageJobIn(BaseModel):
    claim_id: str = Field(min_length=1, max_length=128)

class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=1000)

class PolicyQuestionIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=8)

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    claim_id: str | None = Field(default=None, pattern=r"^CLM-\d{8}$")
    history: list[ChatTurn] = Field(default_factory=list, max_length=8)

class ChatConfirmation(BaseModel):
    claim_id: str = Field(pattern=r"^CLM-\d{8}$")
    thread_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    confirmation_token: str = Field(min_length=1, max_length=2048)

@app.post("/auth/login")
async def login(payload: LoginRequest):
    principal = authenticate(payload.username, payload.password)
    if principal is None:
        raise HTTPException(status_code=401, detail="Invalid username or password", headers={"WWW-Authenticate": "Bearer"})
    try:
        token, expires_in = create_access_token(principal)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"access_token": token, "token_type": "bearer", "expires_in": expires_in, "user": {"username": principal.subject, "role": principal.role}}

@app.get("/health")
async def health():
    checks = {"data_loaded": (DATA_DIR / "claims.json").exists(), "llm_configured": bool(os.getenv("OPENAI_API_KEY")), "auth_configured": bool(os.getenv("AUTH_USERNAME") and os.getenv("AUTH_PASSWORD") and len(os.getenv("AUTH_JWT_SECRET", "")) >= 32 and not os.getenv("AUTH_JWT_SECRET", "").startswith("replace-with")), "mcp_configured": bool(os.getenv("MCP_URL") and os.getenv("MCP_READ_TOKEN")), "database_configured": bool(os.getenv("DATABASE_URL"))}
    try:
        pool = await get_pool()
        await pool.fetchval("SELECT 1")
        checks["database_reachable"] = True
    except Exception:
        checks["database_reachable"] = False
    try:
        await call_mcp("list_open_claims_tool", {})
        checks["mcp_reachable"] = True
    except Exception:
        checks["mcp_reachable"] = False
    redis = None
    try:
        from redis.asyncio import Redis
        redis = Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"))
        await redis.ping()
        checks["redis_reachable"] = True
        checks["worker_alive"] = bool(await redis.keys("claimsense:worker:*"))
    except Exception:
        checks["redis_reachable"] = False
        checks["worker_alive"] = False
    finally:
        if redis is not None:
            await redis.aclose()
    required = ("mcp_reachable", "database_reachable", "redis_reachable", "worker_alive", "data_loaded", "llm_configured", "mcp_configured", "auth_configured")
    return {"status": "ok" if all(checks.get(name) for name in required) else "degraded", "checks": checks}

@app.get("/metrics")
async def metrics(_principal: Principal = Depends(require_handler)):
    ordered = sorted(LATENCIES)
    p95 = ordered[min(len(ordered)-1, int(.95*(len(ordered)-1)))] if ordered else 0
    return {**COUNTERS, "chat_intents": dict(CHAT_INTENTS), "latency_ms_p50": __import__("statistics").median(ordered) if ordered else 0, "latency_ms_p95": p95, **await job_metrics(), "checkpoint_store": "postgresql"}


@app.get("/dashboard/intelligence")
async def intelligence_dashboard(
    days: int = 7,
    _principal: Principal = Depends(require_handler),
):
    if days not in {7, 15, 30}:
        raise HTTPException(422, "Dashboard range must be 7, 15, or 30 days")
    try:
        return await get_dashboard_data(days, os.getenv("BUSINESS_TIMEZONE", "Asia/Kolkata"))
    except Exception as exc:
        logging.exception("Intelligence dashboard aggregation failed")
        raise HTTPException(503, "Dashboard data is temporarily unavailable") from exc


@app.get("/claims")
async def list_claims(_principal: Principal = Depends(require_handler)):
    try:
        return await pg_list_open_claims()
    except Exception as exc:
        raise HTTPException(503, str(exc)) from exc

@app.get("/claims/{claim_id}")
async def get_claim(claim_id: str, _principal: Principal = Depends(require_handler)):
    try:
        claim = await pg_get_claim(claim_id)
        policy = await pg_get_policy(claim["policy_number"])
        safe = dict(claim)
        safe["claimant_statement"] = screen_claimant_text(claim.get("claimant_statement", ""))["text"]
        return {"claim": safe, "policy": policy}
    except KeyError as exc:
        raise HTTPException(404, "Claim could not be loaded") from exc
    except Exception as exc:
        raise HTTPException(503, "Claim could not be loaded") from exc


@app.get("/claims/{claim_id}/intelligence")
async def claim_intelligence_status(
    claim_id: str,
    _principal: Principal = Depends(require_handler),
):
    try:
        return await get_intelligence_status(claim_id)
    except KeyError as exc:
        raise HTTPException(404, "Claim could not be loaded") from exc
    except Exception as exc:
        raise HTTPException(503, "Optional claim insights are temporarily unavailable") from exc


@app.post("/claims/{claim_id}/intelligence", status_code=202)
async def run_claim_intelligence(
    claim_id: str,
    _principal: Principal = Depends(require_handler),
):
    try:
        core_result = await latest_core_result(claim_id)
        if core_result is None:
            raise HTTPException(409, "Complete the primary triage before requesting optional insights")
        _, result = core_result
        return await queue_intelligence_tasks(claim_id, result, str(uuid.uuid4()))
    except HTTPException:
        raise
    except KeyError as exc:
        raise HTTPException(404, "Claim could not be loaded") from exc
    except Exception as exc:
        raise HTTPException(503, "Optional claim insights could not be requested") from exc

async def _stream_policy_answer(claim_id: str, payload: PolicyQuestionIn):
    try:
        yield f"event: status\ndata: {json.dumps({'message': 'Loading claim and policy from PostgreSQL'})}\n\n"
        claim = await pg_get_claim(claim_id)
        policy = await pg_get_policy(claim["policy_number"])
        screened_question = screen_claimant_text(payload.question)
        screened_statement = screen_claimant_text(claim.get("claimant_statement", ""))

        yield f"event: status\ndata: {json.dumps({'message': 'Retrieving relevant policy clauses'})}\n\n"
        product = claim["product"]
        clauses = await search_policy_clauses(
            f"{product} {claim['claim_type']} {screened_question['text']}",
            product=product,
            k=8,
            data_dir=DATA_DIR,
        )
        if not clauses:
            response = {
                "answer": "I could not find a relevant policy clause to answer that question.",
                "citations": [],
            }
        else:
            yield f"event: status\ndata: {json.dumps({'message': 'Preparing a cited answer'})}\n\n"
            claim_context = {
                "claim_id": claim["claim_id"],
                "product": product,
                "claim_type": claim["claim_type"],
                "incident_date": claim["incident_date"],
                "claimed_amount": claim["claimed_amount"],
                "documents_received": claim.get("documents_received", []),
                "claimant_statement": screened_statement["text"],
            }
            policy_context = {
                key: policy.get(key)
                for key in ("product", "inception_date", "expiry_date", "sum_insured", "deductible", "currency")
            }
            answer = await answer_policy_question(
                screened_question["text"],
                [turn.model_dump() for turn in payload.history],
                claim_context,
                policy_context,
                [clause.model_dump() for clause in clauses],
            )
            clause_by_id = {clause.clause_id: clause for clause in clauses}
            response = {
                "answer": answer["answer"],
                "citations": [
                    {"clause_id": clause_id, "title": clause_by_id[clause_id].title, "text": clause_by_id[clause_id].text}
                    for clause_id in answer["citations"]
                ],
            }
        yield f"event: answer\ndata: {json.dumps(response)}\n\n"
        yield "event: done\ndata: {}\n\n"
    except Exception:
        yield f"event: error\ndata: {json.dumps({'message': 'The policy assistant could not complete this answer. Check service health and retry.'})}\n\n"

@app.post("/claims/{claim_id}/ask")
async def ask_about_claim(
    claim_id: str,
    payload: PolicyQuestionIn,
    _principal: Principal = Depends(require_handler),
):
    return StreamingResponse(
        _stream_policy_answer(claim_id, payload),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

@app.post("/chat")
async def chat(payload: ChatRequest, _principal: Principal = Depends(require_handler)):
    intent = route_chat_intent(payload.message, payload.claim_id)
    CHAT_INTENTS[intent.intent] = CHAT_INTENTS.get(intent.intent, 0) + 1
    result = intent.model_dump()
    claim_id = intent.selected_claim_id
    if intent.intent == "GREETING":
        return {**result, "message": "Hi! How can I help you today?"}
    if intent.intent == "SENSITIVE_DATA_REQUEST":
        return {
            **result,
            "message": "I'm not supposed to share confidential personal or financial data, such as Aadhaar, PAN, or card details.",
        }
    if intent.intent == "CLARIFICATION_REQUIRED":
        result["message"] = (
            "I can answer questions about your claims. Ask about claim status, coverage, "
            "settlement, required documents, fraud indicators, agent findings, or dashboard insights."
        )
        if intent.requested_action == "start_triage" and not claim_id:
            result["message"] = "Which claim should I start triage for?"
        return result
    if intent.intent == "START_TRIAGE":
        if not claim_id:
            return {**result, "intent": "CLARIFICATION_REQUIRED", "message": "Select a claim before starting triage."}
        try:
            await pg_get_claim(claim_id)
        except KeyError as exc:
            raise HTTPException(404, "Claim could not be loaded") from exc
        except Exception as exc:
            raise HTTPException(503, "Claim could not be loaded") from exc
        thread_id = uuid.uuid4().hex
        return {
            **result,
            "thread_id": thread_id,
            "confirmation_token": create_chat_confirmation_token(_principal, claim_id, thread_id),
            "message": f"Start triage for {claim_id}? Reply 'confirm triage' to run the existing workflow. A coverage decision still requires handler approval.",
        }
    if intent.intent == "POLICY_QUESTION":
        if not claim_id:
            return {**result, "intent": "CLARIFICATION_REQUIRED", "message": "Select a claim so I can retrieve its policy clauses."}
        return StreamingResponse(
            _stream_policy_answer(claim_id, PolicyQuestionIn(question=payload.message, history=payload.history)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    if intent.intent == "CLAIM_INFORMATION" and intent.requested_action == "list_pending_claims":
        try:
            claims = await pg_list_open_claims()
        except Exception as exc:
            logging.exception("Pending claim list could not be loaded")
            raise HTTPException(503, "Pending claims are temporarily unavailable") from exc
        summary = [
            {
                "claim_id": item["claim_id"],
                "status": item.get("latest_decision") or item.get("status", "unknown"),
                "approval_status": item.get("approval_status", "not_reviewed"),
            }
            for item in claims
        ]
        return {
            **result,
            "claims": summary,
            "message": (
                "No pending claims were found."
                if not summary
                else f"{len(summary)} open claim(s) awaiting triage or handler action:\n"
                + "\n".join(
                    f"- {item['claim_id']}: {item['status']} · approval {item['approval_status']}"
                    for item in summary
                )
            ),
        }
    if intent.intent == "CLAIM_INFORMATION" and intent.requested_action == "dashboard_insight":
        text = payload.message.lower()
        days = 30 if "last 30 days" in text or "30 days" in text else 7
        try:
            dashboard = await get_dashboard_data(days, os.getenv("BUSINESS_TIMEZONE", "Asia/Kolkata"))
        except Exception as exc:
            logging.exception("Chat dashboard insight could not be loaded")
            raise HTTPException(503, "Dashboard information is temporarily unavailable") from exc
        if "awaiting approval" in text:
            value = dashboard["approval_status"]["current_pending_approval"]
            answer = f"{value} claim(s) are currently awaiting handler approval."
        elif "this week" in text:
            answer = f"{dashboard['received_this_week']} claim(s) were received this week to date."
        elif "potential leakage" in text:
            leakage = dashboard["leakage"]
            if not leakage["available"]:
                answer = "Leakage-agent results are unavailable for this period."
            else:
                answer = (
                    f"Potential leakage findings for the last {days} days: "
                    f"{leakage['potential_overpayment']} potential overpayment(s), "
                    f"{leakage['potential_overpayment_amount']:,.0f} amount; "
                    f"{leakage['potential_underpayment']} potential underpayment(s), "
                    f"{leakage['potential_underpayment_amount']:,.0f} amount. "
                    "These are unconfirmed agent findings, not approved savings or payouts."
                )
        elif "highest" in text or "product" in text:
            counts = dashboard["claim_count_by_product"]
            if not counts:
                answer = "Product claim counts are unavailable for this period."
            else:
                highest = max(counts, key=counts.get)
                answer = f"{highest} has the most claims ({counts[highest]}) in the last {days} days."
        elif "siu" in text:
            days_with_referrals = [
                f"{item['date']}: {item['siu_referrals']}"
                for item in dashboard["daily_trend"]
                if item["siu_referrals"]
            ]
            answer = (
                "SIU referral counts by date: " + "; ".join(days_with_referrals)
                if days_with_referrals
                else f"No SIU referrals were recorded in the last {days} days."
            )
        else:
            answer = f"{dashboard['kpis']['total_claims']} claims were received in the last {days} days."
        return {**result, "dashboard": dashboard, "message": answer}
    if intent.intent in {"CLAIM_INFORMATION", "EXPLAIN_DECISION"}:
        if not claim_id:
            return {**result, "intent": "CLARIFICATION_REQUIRED", "message": "Select a claim so I can look up its information."}
        try:
            claim = await pg_get_claim(claim_id)
            if intent.intent == "CLAIM_INFORMATION":
                if intent.requested_action == "explain_payout_calculation":
                    policy = await pg_get_policy(claim["policy_number"])
                    amount, breakdown = calculate_payout(claim, policy)
                    product = claim["product"]
                    settlement_clauses = [
                        clause for clause in ClauseIndex().clauses
                        if clause.clause_id.startswith(f"{product}-5.")
                    ]
                    breakdown_lines = [
                        f"Claimed amount: {breakdown.get('claimed_amount', claim['claimed_amount'])}",
                        f"Eligible amount before deductible: {breakdown.get('eligible_before_deductible', 'unavailable')}",
                    ]
                    if "depreciation_amount" in breakdown:
                        breakdown_lines.extend([
                            f"Parts depreciation rate: {breakdown.get('depreciation_rate', 0):.0%}",
                            f"Parts depreciation amount: {breakdown['depreciation_amount']}",
                            f"Labour amount (not depreciated): {breakdown.get('labour', 0)}",
                        ])
                    breakdown_lines.extend([
                        f"Deductible: {breakdown.get('deductible', policy.get('deductible'))}",
                        f"Estimated payout: {amount} {policy.get('currency', '')}",
                    ])
                    calculation_message = (
                        f"For {claim_id}, the settlement calculation is:\n"
                        + "\n".join(breakdown_lines)
                        + "\nThis is arithmetic only, not a "
                        "coverage decision or approved payment."
                    )
                    if "labour" in payload.message.lower() or "labor" in payload.message.lower():
                        calculation_message = (
                            "For MOTOR repair claims, depreciation applies to parts only; labour is not depreciated."
                            if claim["product"] == "MOTOR"
                            else "The selected claim is not a MOTOR repair claim, so MOTOR parts depreciation does not apply."
                        )
                    elif "depreciation" in payload.message.lower():
                        calculation_message = (
                            f"Depreciation for this claim is {breakdown.get('depreciation_rate', 0):.0%} "
                            f"({breakdown.get('depreciation_amount', 0)} on parts), based on the recorded vehicle age. "
                            "MOTOR repair labour is not depreciated."
                            if claim["product"] == "MOTOR"
                            else "No MOTOR repair-parts depreciation applies to this product and claim type."
                        )
                    elif "deductible" in payload.message.lower():
                        calculation_message = (
                            f"The deductible applied in the recorded settlement calculation is {breakdown.get('deductible', policy.get('deductible'))} {policy.get('currency', '')}."
                            if "deductible" in breakdown
                            else f"The policy deductible is {policy.get('deductible')} {policy.get('currency', '')}; the claim-specific calculation did not return a deductible value."
                        )
                    return {
                        **result,
                        "message": calculation_message,
                        "calculation": breakdown,
                        "citations": [
                            {"clause_id": clause.clause_id, "title": clause.title, "text": clause.text}
                            for clause in settlement_clauses[:4]
                        ],
                    }
                if "missing" in payload.message.lower() or "needs_info" in payload.message.lower() or "needs info" in payload.message.lower():
                    required = REQUIRED.get((claim["product"], claim["claim_type"]), [])
                    missing = sorted(set(required) - set(claim.get("documents_received", [])))
                    return {
                        **result,
                        "missing_documents": missing,
                        "message": (
                            "Missing required documents: " + ", ".join(missing) + ". The claim needs information before assessment can proceed."
                            if missing else "No required documents are currently missing from the claim record."
                        ),
                    }
                if "settled now" in payload.message.lower() or "settle now" in payload.message.lower():
                    required = REQUIRED.get((claim["product"], claim["claim_type"]), [])
                    missing = sorted(set(required) - set(claim.get("documents_received", [])))
                    decisions = await pg_get_claim_decisions(claim_id)
                    latest = decisions[0] if decisions else None
                    is_approved = bool(latest and latest.get("approval_status") == "approved")
                    return {
                        **result,
                        "missing_documents": missing,
                        "approval_status": latest.get("approval_status") if latest else "not_assessed",
                        "message": (
                            "Required documents are missing: " + ", ".join(missing) + "."
                            if missing else
                            "This claim has handler approval and can proceed under the recorded decision."
                            if is_approved else
                            "Required information is available, but handler approval is still pending. No settlement is issued by chat."
                            if latest else
                            "Required documents are available, but no persisted assessment or handler approval was found."
                        ),
                    }
                if any(term in payload.message.lower() for term in ("related", "relationship", "leakage agent", "overpayment", "suggested action", "agent")):
                    intelligence = await get_intelligence_status(claim_id)
                    agents = intelligence["agents"]
                    if "suggested action" in payload.message.lower() or "action is recommended" in payload.message.lower():
                        leakage_result = agents["leakage"].get("result") or {}
                        relationship_result = agents["relationship"].get("result") or {}
                        actions = {
                            "leakage": {
                                "status": agents["leakage"]["status"],
                                "suggestion": (
                                    "Review the independent settlement calculation and variance."
                                    if leakage_result else "No completed leakage recommendation is available."
                                ),
                            },
                            "relationship": {
                                "status": agents["relationship"]["status"],
                                "related_claim_count": len(relationship_result.get("relationships", [])),
                                "suggestion": (
                                    "Review related claim records; a match is an investigation signal, not proof of fraud."
                                    if relationship_result else "No completed relationship recommendation is available."
                                ),
                            },
                        }
                        return {
                            **result,
                            "agent_actions": actions,
                            "message": (
                                "Recommended handler actions:\n"
                                f"- Leakage Agent ({actions['leakage']['status']}): {actions['leakage']['suggestion']}\n"
                                f"- Relationship Agent ({actions['relationship']['status']}): {actions['relationship']['suggestion']}\n"
                                "These are review suggestions only; agents do not change decisions, approve payment, or trigger SIU referral."
                            ),
                        }
                    if "related" in payload.message.lower() or "relationship" in payload.message.lower():
                        agent = agents["relationship"]
                        data = agent.get("result")
                        relationships = data.get("relationships", []) if data else []
                        safe_relationships = [
                            {
                                key: relationship.get(key)
                                for key in ("related_claim_id", "product", "claim_type", "incident_date", "relationship_types", "matched_fields", "explanation")
                            }
                            for relationship in relationships
                        ]
                        return {
                            **result,
                            "agent_status": agent["status"],
                            "relationships": safe_relationships,
                            "message": (
                                f"Relationship agent status: {agent['status']}. "
                                f"{len(safe_relationships)} related historical claim(s) found.\n"
                                + "\n".join(
                                    f"- {item['related_claim_id']} · {item.get('product') or 'product unavailable'} · "
                                    f"{item.get('claim_type') or 'type unavailable'} · {item.get('incident_date') or 'date unavailable'} · "
                                    f"matched: {', '.join(item.get('matched_fields') or []) or 'not available'}"
                                    for item in safe_relationships
                                )
                                + "\nReview related records; matches are not proof of fraud."
                                if data else f"Relationship-agent result is unavailable (status: {agent['status']})."
                            ),
                        }
                    agent = agents["leakage"]
                    data = agent.get("result")
                    return {
                        **result,
                        "agent_status": agent["status"],
                        "leakage": data,
                        "message": (
                            f"Leakage agent status: {agent['status']}; independently calculated payout "
                            f"{data.get('independently_calculated_payout')}; primary recommended payout "
                            f"{data.get('primary_payout')}; variance {data.get('variance_amount')} "
                            f"({data.get('variance_type')}). Evidence: {data.get('explanation')}. "
                            "Agent findings are review signals only."
                            if data else f"Leakage-agent result is unavailable (status: {agent['status']})."
                        ),
                    }
                if any(term in payload.message.lower() for term in ("previous claims", "historical claims", "customer have", "customer has")):
                    history = await pg_get_claim_history(claim["customer_id"], claim["incident_date"])
                    safe_history = [
                        {key: item[key] for key in ("claim_id", "date", "type", "amount") if key in item}
                        for item in history
                    ]
                    return {
                        **result,
                        "historical_claims": safe_history,
                        "message": (
                            f"{len(safe_history)} historical claim(s) were found before this incident:\n"
                            + "\n".join(
                                f"- {item['claim_id']} · {item['date']} · {item['type']} · {item['amount']}"
                                for item in safe_history
                            )
                            if safe_history else "No historical claims were found before this incident."
                        ),
                    }
                if "difference between" in payload.message.lower():
                    decisions = await pg_get_claim_decisions(claim_id)
                    if not decisions:
                        return {**result, "message": "No persisted recommended payout is available to compare; I have not run a new assessment."}
                    recommended = decisions[0]["payout_amount"]
                    difference = float(claim["claimed_amount"]) - float(recommended)
                    return {
                        **result,
                        "claimed_amount": claim["claimed_amount"],
                        "recommended_payout": recommended,
                        "difference": difference,
                        "message": f"Claimed amount {claim['claimed_amount']}; recommended payout {recommended}; difference {difference}. This is not an approved payment.",
                    }
                if "fraud" in payload.message.lower() or "siu" in payload.message.lower():
                    policy = await pg_get_policy(claim["policy_number"])
                    history = await pg_get_claim_history(claim["customer_id"], claim["incident_date"])
                    flags = fraud_indicators(claim, policy, history)
                    descriptions = {
                        "a": "incident within 15 days of policy inception",
                        "b": "three or more claims in the preceding 12 months",
                        "c": "reported more than 30 days after the incident",
                    }
                    detected = [descriptions[flag] for flag in flags]
                    evidence = []
                    if "a" in flags:
                        evidence.append({
                            "indicator": "policy inception timing",
                            "inception_date": policy["inception_date"],
                            "incident_date": claim["incident_date"],
                        })
                    if "b" in flags:
                        incident = date.fromisoformat(claim["incident_date"])
                        prior_claim_dates = [
                            item["date"] for item in history
                            if 0 <= (incident - date.fromisoformat(item["date"])).days <= 365
                        ]
                        evidence.append({
                            "indicator": "prior claim frequency",
                            "historical_claim_dates": prior_claim_dates,
                        })
                    if "c" in flags:
                        evidence.append({
                            "indicator": "late reporting",
                            "incident_date": claim["incident_date"],
                            "reported_date": claim["reported_date"],
                        })
                    return {
                        **result,
                        "fraud_indicators": detected,
                        "fraud_evidence": evidence,
                        "historical_claim_count": len(history),
                        "message": (
                            "Detected indicators: " + "; ".join(detected) + ". "
                            + "Supporting dates: "
                            + "; ".join(
                                f"{item['indicator']} ({', '.join(f'{key}: {value}' for key, value in item.items() if key != 'indicator')})"
                                for item in evidence
                            )
                            + ". "
                            f"{'At least two indicators are required for SIU referral.' if len(flags) < 2 else 'Two or more indicators meet the referral threshold; this chat does not trigger a referral.'}"
                            if detected else "No configured fraud indicators were triggered. Chat does not initiate SIU referrals."
                        ),
                    }
                fields = ("claim_id", "product", "claim_type", "incident_date", "reported_date", "created_at", "updated_at", "claimed_amount", "status", "submission_date", "documents_received")
                info = {key: claim[key] for key in fields if key in claim}
                decisions = await pg_get_claim_decisions(claim_id)
                latest = decisions[0] if decisions else None
                info.update({
                    "decision": latest.get("decision") if latest else "not_assessed",
                    "recommended_payout": latest.get("payout_amount") if latest else None,
                    "approval_status": (latest.get("approval_status") or "not_reviewed") if latest else "not_assessed",
                    "processing_status": latest.get("processing_status") if latest else "not_assessed",
                })
                text = payload.message.lower()
                if any(term in text for term in ("policy date", "policy inception", "policy expiry", "policy start", "policy end")):
                    policy = await pg_get_policy(claim["policy_number"])
                    if "inception" in text or "start" in text:
                        answer = f"Policy inception date for {claim_id}: {policy.get('inception_date', 'unavailable')}."
                    elif "expir" in text or "end" in text:
                        answer = f"Policy expiry date for {claim_id}: {policy.get('expiry_date', 'unavailable')}."
                    else:
                        answer = (
                            f"Policy dates for {claim_id}: inception {policy.get('inception_date', 'unavailable')}; "
                            f"expiry {policy.get('expiry_date', 'unavailable')}."
                        )
                elif "created" in text or "creation date" in text:
                    answer = f"Claim created_at for {claim_id}: {info.get('created_at') or 'unavailable in the claim record'}."
                elif "updated" in text:
                    answer = f"Claim updated_at for {claim_id}: {info.get('updated_at') or 'unavailable in the claim record'}."
                elif "incident" in text and "date" in text:
                    answer = f"Incident date for {claim_id}: {info.get('incident_date', 'unavailable')}."
                elif "reported" in text and "date" in text:
                    answer = f"Reported date for {claim_id}: {info.get('reported_date', 'unavailable')}."
                elif "claim type" in text or "claim_type" in text:
                    answer = f"Claim type for {claim_id}: {info.get('claim_type', 'unavailable')}."
                elif "documents received" in text or "documents_received" in text or "received documents" in text:
                    received = info.get("documents_received", [])
                    answer = (
                        f"Documents received for {claim_id}: {', '.join(received)}."
                        if received else f"No received documents are recorded for {claim_id}."
                    )
                elif "column" in text or "field" in text:
                    answer = (
                        "I can answer these non-sensitive claim fields: claim_id, product, claim_type, "
                        "incident_date, reported_date, status, claimed_amount, created_at, updated_at, "
                        "documents_received, and policy inception_date/expiry_date. Sensitive identifiers "
                        "and encrypted personal details are not shared in chat."
                    )
                elif (
                    "which product" in text
                    or "what product" in text
                    or "which insurance" in text
                    or "what insurance" in text
                    or "insurance product" in text
                    or "type of insurance" in text
                    or "product does this claim" in text
                ):
                    answer = f"{claim_id} is a {info.get('product', 'product unavailable')} claim."
                elif "claimed amount" in text or "claim amount" in text or "amount" in text:
                    answer = f"The claimed amount recorded for {claim_id} is {info.get('claimed_amount', 'unavailable')}."
                    if info.get("recommended_payout") is not None:
                        answer += f" The recommended payout is {info['recommended_payout']}."
                    if "status" in text or "approval" in text:
                        answer += (
                            f" Claim status: {info.get('status', 'unavailable')}; "
                            f"processing: {info['processing_status']}; decision: {info['decision']}; "
                            f"approval: {info['approval_status']}."
                        )
                elif "approval" in text or "status" in text or "current status" in text:
                    answer = (
                        f"{claim_id} status: {info.get('status', 'unavailable')}; "
                        f"processing: {info['processing_status']}; "
                        f"decision: {info['decision']}; "
                        f"approval: {info['approval_status']}."
                    )
                else:
                    answer = (
                        f"Claim {claim_id}: {info.get('product', 'product unavailable')} · "
                        f"{info.get('claim_type', 'claim type unavailable')}; "
                        f"incident {info.get('incident_date', 'date unavailable')}; "
                        f"reported {info.get('reported_date', 'date unavailable')}; "
                        f"claimed {info.get('claimed_amount', 'unavailable')}; "
                        f"decision {info['decision']}; recommended payout {info.get('recommended_payout', 'unavailable')}; "
                        f"approval {info['approval_status']}."
                    )
                return {**result, "message": answer, "claim": info}
            decisions = await pg_get_claim_decisions(claim_id)
            if not decisions:
                if "needs_info" in payload.message.lower() or "needs info" in payload.message.lower():
                    required = REQUIRED.get((claim["product"], claim["claim_type"]), [])
                    missing = sorted(set(required) - set(claim.get("documents_received", [])))
                    return {
                        **result,
                        "missing_documents": missing,
                        "message": (
                            "No persisted triage decision was found. The claim record is missing: "
                            + ", ".join(missing)
                            if missing else
                            "No persisted triage decision was found, and the required documents are present. I have not run a new assessment."
                        ),
                    }
                return {**result, "message": "No persisted triage decision was found. I have not run a new assessment."}
            decision = decisions[0]
            clause_id = decision.get("primary_clause")
            clause = next((item for item in ClauseIndex().clauses if item.clause_id == clause_id), None)
            citations = [{"clause_id": clause.clause_id, "title": clause.title, "text": clause.text}] if clause else []
            saved = {key: decision[key] for key in ("decision", "payout_amount", "approved_by", "reviewer_note", "approval_status", "rationale", "missing_documents", "payout_breakdown") if key in decision}
            if "siu" in payload.message.lower():
                claim = await pg_get_claim(claim_id)
                policy = await pg_get_policy(claim["policy_number"])
                history = await pg_get_claim_history(claim["customer_id"], claim["incident_date"])
                flags = fraud_indicators(claim, policy, history)
                descriptions = {
                    "a": "incident within 15 days of policy inception",
                    "b": "three or more claims in the preceding 12 months",
                    "c": "reported more than 30 days after the incident",
                }
                saved["fraud_indicators"] = [
                    {"code": flag, "description": descriptions[flag]} for flag in flags
                ]
                saved["fraud_indicator_evidence"] = {
                    "policy_inception_date": policy["inception_date"] if "a" in flags else None,
                    "incident_date": claim["incident_date"] if "a" in flags or "c" in flags else None,
                    "reported_date": claim["reported_date"] if "c" in flags else None,
                    "historical_claims_in_prior_12_months": [
                        {"claim_id": item["claim_id"], "date": item["date"]}
                        for item in history
                        if 0 <= (date.fromisoformat(claim["incident_date"]) - date.fromisoformat(item["date"])).days <= 365
                    ] if "b" in flags else [],
                }
            decision_message = (
                f"{decision.get('rationale') or 'The saved decision record is shown below.'} "
                "This explanation reflects the latest persisted decision; it does not reassess or change the claim."
            )
            if "siu" in payload.message.lower():
                indicators = saved.get("fraud_indicators", [])
                indicator_text = "; ".join(
                    item["description"] for item in indicators
                ) or "No configured fraud indicators were found in current claim data."
                decision_message += f"\nDetected indicators: {indicator_text}"
                evidence = saved.get("fraud_indicator_evidence", {})
                if evidence:
                    decision_message += f"\nSupporting dates and history: {json.dumps(evidence, ensure_ascii=True)}"
                decision_message += "\nChat does not initiate or change SIU referrals."
            return {
                **result,
                "message": decision_message,
                "decision": saved,
                "citations": citations,
            }
        except (MCPUnavailable, KeyError, StopIteration) as exc:
            raise HTTPException(404 if isinstance(exc, (KeyError, StopIteration)) else 503, "Claim information could not be loaded") from exc
    if intent.intent == "PROCESS_GUIDANCE":
        text = payload.message.lower()
        if "late reporting" in text or "fraud indicator" in text:
            return {
                **result,
                "message": "Late reporting alone does not automatically void cover. It is one configured fraud indicator; SIU referral requires at least two indicators, and chat does not initiate a referral.",
            }
        if "labour" in text or "labor" in text:
            return {
                **result,
                "message": "For MOTOR repair claims, depreciation applies to parts only; labour is not depreciated.",
            }
        if "depreciation" in text:
            return {
                **result,
                "message": "For MOTOR repair claims, the depreciation rate depends on the recorded vehicle-age bracket and applies to parts, not labour. Select a claim to calculate its exact rate and amount.",
            }
        if "document" in text:
            required = REQUIRED.get(("MOTOR", "collision"))
            return {
                **result,
                "required_documents": required,
                "message": (
                    "A MOTOR collision claim requires repair estimate, driving licence, and registration certificate."
                    if "motor" in text and "collision" in text else
                    "When mandatory documents are missing, the workflow assigns NEEDS_INFO and requests the missing items. Select a claim to see its exact missing documents."
                ),
            }
        return {**result, "message": "Select a claim and use Start triage, or ask me to start triage in chat. You will be asked to confirm, and a handler approval is still required for coverage decisions."}
    return {**result, "message": "I cannot execute that action through chat. Use the existing triage and handler approval workflow."}

@app.post("/chat/confirm")
async def confirm_chat_triage(payload: ChatConfirmation, _principal: Principal = Depends(require_handler)):
    if not verify_chat_confirmation_token(payload.confirmation_token, _principal, payload.claim_id, payload.thread_id):
        raise HTTPException(403, "Chat confirmation is invalid, expired, or belongs to another request")
    try:
        await pg_get_claim(payload.claim_id)
    except KeyError as exc:
        raise HTTPException(404, "Claim could not be loaded") from exc
    except Exception as exc:
        raise HTTPException(503, "Claim could not be loaded") from exc
    return StreamingResponse(
        _stream_claim(payload.claim_id, payload.thread_id, _principal.subject),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

async def _stream_claim(claim_id: str, thread_id: str, requested_by: str = "chat"):
    job = await create_job(claim_id, requested_by, thread_id)
    async for frame in _job_event_stream(job["job_id"], 0):
        yield frame


def _job_response(job: dict) -> dict:
    return {key: job.get(key) for key in ("job_id", "claim_id", "thread_id", "state", "result", "error_message", "created_at", "updated_at")}


async def _enqueue_job(claim_id: str, principal: Principal, idempotency_key: str) -> dict:
    try:
        await pg_get_claim(claim_id)
    except KeyError as exc:
        raise HTTPException(404, "Claim could not be loaded") from exc
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(503, "Claim could not be loaded") from exc
    try:
        return await create_job(claim_id, principal.subject, idempotency_key)
    except IdempotencyConflict as exc:
        raise HTTPException(409, str(exc)) from exc


async def _job_event_stream(job_id: str, after_event_id: int):
    cursor = after_event_id
    try:
        while True:
            events = await events_after(job_id, cursor)
            for event in events:
                cursor = event["event_id"]
                payload = dict(event["payload"] or {})
                payload.update({"job_id": job_id, "message": event["message"], "timestamp": event["created_at"].isoformat()})
                if event["node"]:
                    payload["node"] = event["node"]
                if event["status"]:
                    payload["status"] = event["status"]
                yield f"id: {cursor}\nevent: {event['event_type']}\ndata: {json.dumps(payload)}\n\n"
            job = await get_job(job_id)
            if job is None or job["state"] in {"AWAITING_APPROVAL", "COMPLETED", "FAILED", "CANCELLED"}:
                return
            if not events:
                yield ": keep-alive\n\n"
                await asyncio.sleep(0.5)
    except Exception:
        logging.exception("Triage event stream failed for job %s", job_id)
        yield f"event: error\ndata: {json.dumps({'job_id':job_id,'message':'Job events are temporarily unavailable; reconnect with Last-Event-ID.'})}\n\n"


@app.post("/claims/{claim_id}/triage", status_code=202)
async def submit_triage(claim_id: str, idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=128), principal: Principal = Depends(require_handler)):
    try:
        job = await _enqueue_job(claim_id, principal, idempotency_key)
    except HTTPException:
        raise
    return _job_response(job)


@app.post("/triage/jobs", status_code=202)
async def create_triage_job(payload: TriageJobIn, idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=128), principal: Principal = Depends(require_handler)):
    job = await _enqueue_job(payload.claim_id, principal, idempotency_key)
    return _job_response(job)


@app.get("/triage/jobs/{job_id}")
async def triage_job_status(job_id: str, _principal: Principal = Depends(require_handler)):
    try:
        job = await get_job(job_id)
    except ValueError as exc:
        raise HTTPException(404, "Triage job not found") from exc
    if job is None or job.get("requested_by") != _principal.subject:
        raise HTTPException(404, "Triage job not found")
    return _job_response(job)


@app.get("/triage/jobs/{job_id}/result")
async def triage_job_result(job_id: str, _principal: Principal = Depends(require_handler)):
    try:
        job = await get_job(job_id)
    except ValueError as exc:
        raise HTTPException(404, "Triage job not found") from exc
    if job is None or job.get("requested_by") != _principal.subject:
        raise HTTPException(404, "Triage job not found")
    if job.get("result") is None:
        raise HTTPException(409, "Triage result is not available yet")
    return {"job_id": job_id, "state": job["state"], "result": job["result"]}


@app.get("/triage/jobs/{job_id}/events")
async def triage_job_events(job_id: str, last_event_id: str | None = Header(None, alias="Last-Event-ID"), _principal: Principal = Depends(require_handler)):
    try:
        job = await get_job(job_id)
        cursor = int(last_event_id or 0)
        if cursor < 0:
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, "Invalid job ID or Last-Event-ID") from exc
    if job is None or job.get("requested_by") != _principal.subject:
        raise HTTPException(404, "Triage job not found")
    return StreamingResponse(_job_event_stream(job_id, cursor), media_type="text/event-stream",
                             headers={"Cache-Control":"no-cache", "X-Accel-Buffering":"no"})


@app.post("/triage/jobs/{job_id}/cancel")
async def cancel_triage_job(job_id: str, principal: Principal = Depends(require_handler)):
    try:
        state = await cancel_job(job_id, principal.subject)
    except KeyError as exc:
        raise HTTPException(404, "Triage job not found") from exc
    except ValueError as exc:
        raise HTTPException(404, "Triage job not found") from exc
    return {"job_id":job_id,"state":state}


@app.post("/claims/{claim_id}/triage/run", status_code=202)
async def triage_run(claim_id: str, principal: Principal = Depends(require_handler)):
    return _job_response(await _enqueue_job(claim_id, principal, uuid.uuid4().hex))


@app.post("/triage/jobs/{job_id}/approval", status_code=202)
async def approve_job(job_id: str, approval: ApprovalIn,
                      idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=128),
                      principal: Principal = Depends(require_handler)):
    if not approval.expected_version:
        raise HTTPException(422, "Approval version is required")
    try:
        state = await queue_approval(job_id, principal.subject, approval.expected_version, approval.model_dump(), idempotency_key)
    except KeyError as exc:
        raise HTTPException(404, "Triage job not found") from exc
    except JobConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"job_id":job_id,"state":state}


@app.post("/approvals/{thread_id}", status_code=202)
async def approve(thread_id: str, approval: ApprovalIn,
                  idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=128),
                  principal: Principal = Depends(require_handler)):
    job = await get_job_by_thread(thread_id)
    if job is None:
        raise HTTPException(404, "No interrupted approval is available for this thread")
    if not approval.expected_version:
        raise HTTPException(422, "Approval version is required")
    try:
        state = await queue_approval(job["job_id"], principal.subject, approval.expected_version, approval.model_dump(), idempotency_key)
    except JobConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"job_id":job["job_id"],"state":state}
