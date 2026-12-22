"""ClaimSense API: MCP-backed reads/writes and resumable LangGraph triage."""
from __future__ import annotations
import asyncio, json, logging, os, uuid
from pathlib import Path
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
    record_decision as pg_record_decision, record_approval as pg_record_approval,
    record_requested_documents as pg_record_requested_documents)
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
    if intent.intent == "CLARIFICATION_REQUIRED":
        result["message"] = "Could you clarify what you would like to know or do?"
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
                    return {
                        **result,
                        "message": (
                            f"For {claim_id}, the estimated payout is {amount} {policy.get('currency', '')}. "
                            "The calculation applies the eligible amount after applicable caps or depreciation, "
                            "then subtracts the deductible (not below zero). This is arithmetic only, not a "
                            "coverage decision or approved payment."
                        ),
                        "calculation": breakdown,
                        "citations": [
                            {"clause_id": clause.clause_id, "title": clause.title, "text": clause.text}
                            for clause in settlement_clauses[:4]
                        ],
                    }
                fields = ("claim_id", "product", "claim_type", "claimed_amount", "status", "submission_date", "incident_date", "documents_received")
                info = {key: claim[key] for key in fields if key in claim}
                return {**result, "message": "Here is the recorded claim information.", "claim": info}
            decisions = await pg_get_claim_decisions(claim_id)
            if not decisions:
                return {**result, "message": "No persisted triage decision was found. I have not run a new assessment."}
            decision = decisions[0]
            clause_id = decision.get("primary_clause")
            clause = next((item for item in ClauseIndex().clauses if item.clause_id == clause_id), None)
            citations = [{"clause_id": clause.clause_id, "title": clause.title, "text": clause.text}] if clause else []
            saved = {key: decision[key] for key in ("decision", "payout_amount", "approved_by", "reviewer_note") if key in decision}
            return {
                **result,
                "message": "This explanation reflects the latest persisted decision record; it does not reassess the claim.",
                "decision": saved,
                "citations": citations,
            }
        except (MCPUnavailable, KeyError, StopIteration) as exc:
            raise HTTPException(404 if isinstance(exc, (KeyError, StopIteration)) else 503, "Claim information could not be loaded") from exc
    if intent.intent == "PROCESS_GUIDANCE":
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
