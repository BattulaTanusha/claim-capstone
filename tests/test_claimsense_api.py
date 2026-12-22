import asyncio
import json
import uuid
from datetime import datetime, timezone
import pytest
from fastapi.testclient import TestClient
from claimsense.data import DATA_DIR
from claimsense.main import app

@pytest.fixture
def setup_runtime(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    claims = json.loads((DATA_DIR / "claims.json").read_text())
    policies = {p["policy_number"]: p for p in json.loads((DATA_DIR / "policies.json").read_text())}
    histories = json.loads((DATA_DIR / "claim_history.json").read_text())
    truth = next(json.loads(line) for line in (DATA_DIR / "ground_truth.jsonl").read_text().splitlines() if json.loads(line)["decision"] == "COVERED")
    claim = next(c for c in claims if c["claim_id"] == truth["claim_id"])
    calls = []
    async def fake_mcp(name, args, write=False):
        calls.append((name, args, write))
        if name == "list_open_claims_tool":
            return [{k:c[k] for k in ("claim_id","product","claim_type","claimed_amount","status")} for c in claims if c["status"] == "open"]
        if name == "get_claim_tool": return claim
        if name == "get_policy_tool": return policies[args["policy_number"]]
        if name == "get_claim_history_tool": return [h for h in histories if h["customer_id"] == claim["customer_id"] and h["date"] < args["before_date"]]
        if name == "get_claim_decisions_tool": return []
        return {"ok": True, "duplicate": False}
    import claimsense.main as main_module
    import claimsense.agent.graph as graph_module
    async def pg_claim(claim_id):
        if claim_id != claim["claim_id"]:
            raise KeyError(claim_id)
        return claim
    async def pg_policy(policy_number):
        return policies[policy_number]
    async def pg_history(customer_id, before_date=None):
        return [h for h in histories if h["customer_id"] == customer_id and (before_date is None or h["date"] < before_date)]
    async def pg_decisions(claim_id):
        return []
    async def pg_list():
        return [c for c in claims if c["status"] == "open"]
    async def pg_write(*args, **kwargs):
        return None
    jobs = {}
    events = {}
    approvals = []
    async def fake_create_job(claim_id, requested_by, idempotency_key):
        existing = next((job for job in jobs.values() if job["requested_by"] == requested_by and job["idempotency_key"] == idempotency_key), None)
        if existing:
            if existing["claim_id"] != claim_id:
                from claimsense.jobs import IdempotencyConflict
                raise IdempotencyConflict("Idempotency key was already used for another claim")
            return existing
        job_id = str(uuid.uuid4())
        job = {"job_id":job_id,"claim_id":claim_id,"requested_by":requested_by,"idempotency_key":idempotency_key,
               "thread_id":job_id,"state":"QUEUED","result":None,"error_message":None,
               "created_at":datetime.now(timezone.utc),"updated_at":datetime.now(timezone.utc)}
        jobs[job_id] = job
        events[job_id] = [{"event_id":1,"event_type":"status","node":None,"status":"QUEUED",
                           "message":"Triage job queued","payload":{"job_id":job_id},"created_at":datetime.now(timezone.utc)}]
        return job
    async def fake_get_job(job_id): return jobs.get(job_id)
    async def fake_get_job_by_thread(thread_id): return next((job for job in jobs.values() if job["thread_id"] == thread_id), None)
    async def fake_events_after(job_id, cursor): return [event for event in events.get(job_id, []) if event["event_id"] > cursor]
    async def fake_queue_approval(job_id, reviewer, expected_version, approval, idempotency_key):
        from claimsense.jobs import JobConflict
        job = jobs.get(job_id)
        fingerprint = json.dumps({"expected_version":expected_version,"approval":approval}, sort_keys=True)
        if job and job.get("approval_idempotency_key"):
            if job["approval_idempotency_key"] == idempotency_key and job["approval_fingerprint"] == fingerprint:
                return job["state"]
            if job["approval_idempotency_key"] == idempotency_key:
                raise JobConflict("Idempotency key was reused with a different approval payload")
        if not job or job["state"] != "AWAITING_APPROVAL": raise JobConflict("Job is not awaiting approval")
        if job["result"]["approval_version"] != expected_version: raise JobConflict("Approval payload is stale")
        if (not approval["approve"] or approval.get("payout_override") is not None and approval["payout_override"] != job["result"]["payout_amount"]) and not approval.get("note", "").strip():
            raise JobConflict("A rejection or payout edit requires a note")
        job["state"] = "RESUME_QUEUED"
        job["approval_idempotency_key"] = idempotency_key
        job["approval_fingerprint"] = fingerprint
        approvals.append({"job_id":job_id,"reviewer":reviewer,"approval":approval})
        events[job_id].append({"event_id":len(events[job_id])+1,"event_type":"status","node":None,"status":"RESUME_QUEUED",
                               "message":"Handler response queued","payload":{},"created_at":datetime.now(timezone.utc)})
        return "RESUME_QUEUED"
    async def fake_cancel_job(job_id, requester):
        if job_id not in jobs: raise KeyError(job_id)
        jobs[job_id]["state"] = "CANCELLED"
        return "CANCELLED"
    async def fake_job_metrics(): return {"queued":sum(job["state"] == "QUEUED" for job in jobs.values())}
    monkeypatch.setattr(main_module, "pg_get_claim", pg_claim)
    monkeypatch.setattr(main_module, "pg_get_policy", pg_policy)
    monkeypatch.setattr(main_module, "pg_get_claim_decisions", pg_decisions)
    monkeypatch.setattr(main_module, "pg_list_open_claims", pg_list)
    monkeypatch.setattr(main_module, "pg_record_decision", pg_write)
    monkeypatch.setattr(main_module, "pg_record_approval", pg_write)
    monkeypatch.setattr(main_module, "pg_record_requested_documents", pg_write)
    monkeypatch.setattr(main_module, "create_job", fake_create_job)
    monkeypatch.setattr(main_module, "get_job", fake_get_job)
    monkeypatch.setattr(main_module, "get_job_by_thread", fake_get_job_by_thread)
    monkeypatch.setattr(main_module, "events_after", fake_events_after)
    monkeypatch.setattr(main_module, "queue_approval", fake_queue_approval)
    monkeypatch.setattr(main_module, "cancel_job", fake_cancel_job)
    monkeypatch.setattr(main_module, "job_metrics", fake_job_metrics)
    monkeypatch.setattr(main_module, "call_mcp", fake_mcp)
    monkeypatch.setattr(graph_module, "call_mcp", fake_mcp)
    async def no_exclusion(statement, clauses):
        return {"applies":False,"clause_id":None,"evidence":"","confidence":0.99,"rationale":"No exclusion established.","tokens":10,"cost_usd":0.00001}
    monkeypatch.setattr(graph_module, "assess_exclusion", no_exclusion)
    monkeypatch.setenv("CHECKPOINT_DB", str(tmp_path / "checkpoints.sqlite"))
    from claimsense.auth import Principal, create_access_token
    monkeypatch.setenv("AUTH_USERNAME", "test.handler")
    monkeypatch.setenv("AUTH_PASSWORD", "test-password")
    monkeypatch.setenv("AUTH_JWT_SECRET", "test-secret-that-is-long-enough-for-hs256")
    monkeypatch.setenv("AUTH_ROLE", "claims_handler")
    monkeypatch.setenv("MAX_COST_USD_PER_CLAIM", "0.02")
    client = TestClient(app)
    app.state.test_jobs = jobs
    app.state.test_events = events
    app.state.test_approvals = approvals
    token, _ = create_access_token(Principal("test.handler", "claims_handler"))
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client, claim, calls

def test_queue_and_claim_detail_use_postgres_repositories(setup_runtime):
    client, claim, calls = setup_runtime
    assert client.get("/health").status_code == 200
    assert client.get("/metrics").status_code == 200
    assert client.get("/claims").status_code == 200
    detail = client.get(f"/claims/{claim['claim_id']}")
    assert detail.status_code == 200
    assert not any(name == "get_claim_tool" and not write for name, _, write in calls)


def test_intelligence_dashboard_is_authenticated_and_uses_configured_range(setup_runtime, monkeypatch):
    client, _, _ = setup_runtime
    import claimsense.main as main_module
    calls = []

    async def fake_dashboard(days, timezone_name):
        calls.append((days, timezone_name))
        return {"days": days, "timezone": timezone_name}

    monkeypatch.setattr(main_module, "get_dashboard_data", fake_dashboard)
    monkeypatch.setenv("BUSINESS_TIMEZONE", "Asia/Kolkata")
    response = client.get("/dashboard/intelligence?days=15")
    assert response.status_code == 200
    assert response.json() == {"days": 15, "timezone": "Asia/Kolkata"}
    assert calls == [(15, "Asia/Kolkata")]
    assert client.get("/dashboard/intelligence?days=10").status_code == 422
    client.headers.pop("Authorization")
    assert client.get("/dashboard/intelligence").status_code == 401


def test_optional_intelligence_routes_are_authenticated_and_idempotent_ready(setup_runtime, monkeypatch):
    client, claim, _ = setup_runtime
    import claimsense.main as main_module

    status = {
        "claim_id": claim["claim_id"],
        "enabled": {"leakage": True, "relationship": False},
        "core_triage_available": True,
        "agents": {},
    }
    queue_calls = []

    async def get_status(claim_id):
        assert claim_id == claim["claim_id"]
        return status

    async def latest_result(claim_id):
        assert claim_id == claim["claim_id"]
        return "triage-job", {"decision": "COVERED", "payout_amount": 12000}

    async def queue_tasks(claim_id, result, correlation_id):
        queue_calls.append((claim_id, result, correlation_id))
        return status

    monkeypatch.setattr(main_module, "get_intelligence_status", get_status)
    monkeypatch.setattr(main_module, "latest_core_result", latest_result)
    monkeypatch.setattr(main_module, "queue_intelligence_tasks", queue_tasks)

    response = client.get(f"/claims/{claim['claim_id']}/intelligence")
    assert response.status_code == 200
    assert response.json()["enabled"]["leakage"] is True

    response = client.post(f"/claims/{claim['claim_id']}/intelligence")
    assert response.status_code == 202
    assert len(queue_calls) == 1
    assert queue_calls[0][1]["decision"] == "COVERED"

    client.headers.pop("Authorization")
    assert client.get(f"/claims/{claim['claim_id']}/intelligence").status_code == 401


def test_graph_loads_claim_context_through_scoped_mcp_reads(monkeypatch):
    import claimsense.agent.graph as graph_module
    calls = []

    async def fake_mcp(name, args, write=False):
        calls.append((name,args,write))
        if name == "get_claim_tool":
            return {"claim_id":"C1","policy_number":"P1","incident_date":"2026-02-01"}
        if name == "get_policy_tool":
            return {"policy_number":"P1","sum_insured":1000}
        if name == "get_claim_history_tool":
            return []
        raise AssertionError(name)

    monkeypatch.setattr(graph_module, "call_mcp", fake_mcp)
    loaded = asyncio.run(graph_module.load_claim({"claim_id":"C1"}))
    assert [name for name, _, _ in calls] == ["get_claim_tool","get_policy_tool","get_claim_history_tool"]
    assert calls[-1][1] == {"claim_id":"C1","before_date":"2026-02-01"}
    assert loaded["policy"]["policy_number"] == "P1"

def test_policy_question_streams_cited_read_only_answer(setup_runtime, monkeypatch):
    client, claim, calls = setup_runtime
    import claimsense.main as main_module

    async def answer_question(question, history, claim_context, policy_context, clauses):
        return {"answer": "The policy period and cover terms are relevant here.", "citations": [clauses[0]["clause_id"]], "tokens": 10}

    monkeypatch.setattr(main_module, "answer_policy_question", answer_question)
    response = client.post(
        f"/claims/{claim['claim_id']}/ask",
        json={"question": "What policy terms apply?"},
    )
    assert response.status_code == 200
    assert "event: status" in response.text
    assert "event: answer" in response.text
    assert "The policy period and cover terms are relevant here." in response.text
    assert not any(write for _, _, write in calls)

def test_chat_claim_information_returns_allowlisted_fields(setup_runtime):
    client, claim, calls = setup_runtime
    response = client.post("/chat", json={"message":"What is my claim status and amount?", "claim_id":claim["claim_id"]})
    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == "CLAIM_INFORMATION"
    assert body["claim"]["claim_id"] == claim["claim_id"]
    assert claim["status"] in body["message"]
    assert str(claim["claimed_amount"]) in body["message"]
    assert "claimant_statement" not in body["claim"]
    assert "customer_id" not in body["claim"]
    assert not any(write for _, _, write in calls)

def test_chat_answers_insurance_product_wording(setup_runtime):
    client, claim, _ = setup_runtime
    response = client.post(
        "/chat",
        json={"message": "This claim is of which insurance?", "claim_id": claim["claim_id"]},
    )
    assert response.status_code == 200
    assert f"is a {claim['product']} claim" in response.json()["message"]

def test_chat_missing_documents_uses_claim_record(setup_runtime):
    client, claim, _ = setup_runtime
    from claimsense.agent.rules import REQUIRED
    response = client.post(
        "/chat",
        json={"message": "What documents are missing for this claim?", "claim_id": claim["claim_id"]},
    )
    assert response.status_code == 200
    body = response.json()
    required = REQUIRED[(claim["product"], claim["claim_type"])]
    expected = sorted(set(required) - set(claim.get("documents_received", [])))
    assert body["missing_documents"] == expected

def test_chat_pending_claims_returns_live_open_claims(setup_runtime):
    client, _, _ = setup_runtime
    response = client.post("/chat", json={"message": "Show me all pending claims."})
    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == "CLAIM_INFORMATION"
    assert "claims" in body
    assert "awaiting triage or handler action" in body["message"] or "No pending claims" in body["message"]
    assert all("customer_id" not in item for item in body["claims"])

def test_chat_rule_answer_does_not_start_or_refer_claim(setup_runtime):
    client, _, calls = setup_runtime
    response = client.post("/chat", json={"message": "Does late reporting automatically reject a claim?"})
    assert response.status_code == 200
    assert "does not automatically void cover" in response.json()["message"]
    assert not any(write for _, _, write in calls)

def test_chat_greeting_and_sensitive_data_fallback(setup_runtime):
    client, claim, calls = setup_runtime
    greeting = client.post("/chat", json={"message": "hello"})
    assert greeting.status_code == 200
    assert greeting.json()["message"] == "Hi! How can I help you today?"
    sensitive = client.post(
        "/chat",
        json={"message": "What is the Aadhaar number for this claim?", "claim_id": claim["claim_id"]},
    )
    assert sensitive.status_code == 200
    assert "confidential" in sensitive.json()["message"]
    assert "number" not in sensitive.json()["message"]
    assert not calls

def test_chat_answers_claim_creation_and_policy_dates(setup_runtime, monkeypatch):
    client, claim, _ = setup_runtime
    import claimsense.main as main_module

    original_get_claim = main_module.pg_get_claim

    async def claim_with_created_at(claim_id):
        stored = await original_get_claim(claim_id)
        return {**stored, "created_at": "2026-03-17T09:30:00+00:00"}

    monkeypatch.setattr(main_module, "pg_get_claim", claim_with_created_at)
    created = client.post(
        "/chat",
        json={"message": "When was this claim created_at?", "claim_id": claim["claim_id"]},
    )
    assert created.status_code == 200
    assert "2026-03-17T09:30:00+00:00" in created.json()["message"]

    policy_dates = client.post(
        "/chat",
        json={"message": "What are the policy dates?", "claim_id": claim["claim_id"]},
    )
    assert policy_dates.status_code == 200
    assert "inception" in policy_dates.json()["message"]
    assert "expiry" in policy_dates.json()["message"]

def test_chat_policy_question_returns_cited_answer_without_triage(setup_runtime, monkeypatch):
    client, claim, calls = setup_runtime
    import claimsense.main as main_module

    async def answer_question(question, history, claim_context, policy_context, clauses):
        return {"answer":"The deductible applies.", "citations":[clauses[0]["clause_id"]], "tokens":5}

    monkeypatch.setattr(main_module, "answer_policy_question", answer_question)
    response = client.post("/chat", json={"message":"What deductible applies?", "claim_id":claim["claim_id"]})
    assert response.status_code == 200
    assert "event: answer" in response.text
    assert "The deductible applies." in response.text
    assert not any(write for _, _, write in calls)

def test_chat_explains_payout_calculation_without_running_triage(setup_runtime, monkeypatch):
    client, claim, calls = setup_runtime
    import claimsense.main as main_module

    monkeypatch.setattr(main_module, "calculate_payout", lambda claim_data, policy: (12345, {"eligible_before_deductible": 15345, "deductible": 3000, "payout_amount": 12345}))
    response = client.post("/chat", json={"message":"how is the payout calcualted", "claim_id":claim["claim_id"]})
    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == "CLAIM_INFORMATION"
    assert body["calculation"]["payout_amount"] == 12345
    assert "arithmetic only" in body["message"]
    assert not any(name == "get_policy_tool" and not write for name, _, write in calls)
    assert not any(write for _, _, write in calls)

def test_chat_ambiguous_request_clarifies_without_tools(setup_runtime):
    client, _, calls = setup_runtime
    response = client.post("/chat", json={"message":"Can you help me?"})
    assert response.status_code == 200
    assert response.json()["intent"] == "CLARIFICATION_REQUIRED"
    assert response.json()["message"].startswith("I can answer questions about your claims.")
    assert not calls

def test_chat_triage_requires_bound_confirmation_and_reuses_stream(setup_runtime, monkeypatch):
    client, claim, _ = setup_runtime
    intent = client.post("/chat", json={"message":"Start triage for my claim.", "claim_id":claim["claim_id"]})
    assert intent.status_code == 200
    payload = intent.json()
    assert payload["intent"] == "START_TRIAGE"
    assert payload["confirmation_required"] is True
    assert payload["thread_id"]

    async def fake_stream(claim_id, thread_id, requested_by="chat"):
        yield "event: done\ndata: {\"status\":\"recorded\"}\n\n"

    import claimsense.main as main_module
    monkeypatch.setattr(main_module, "_stream_claim", fake_stream)
    rejected = client.post("/chat/confirm", json={"claim_id":claim["claim_id"], "thread_id":payload["thread_id"], "confirmation_token":"invalid"})
    assert rejected.status_code == 403
    confirmed = client.post("/chat/confirm", json={"claim_id":claim["claim_id"], "thread_id":payload["thread_id"], "confirmation_token":payload["confirmation_token"]})
    assert confirmed.status_code == 200
    assert '"status":"recorded"' in confirmed.text

def test_chat_decision_explanation_uses_saved_record(setup_runtime, monkeypatch):
    client, claim, _ = setup_runtime
    import claimsense.main as main_module
    async def with_decision(claim_id):
        return [{"decision":"NOT_COVERED", "primary_clause":"GEN-1.1", "payout_amount":0}]

    monkeypatch.setattr(main_module, "pg_get_claim_decisions", with_decision)
    response = client.post("/chat", json={"message":"Why was my claim decision rejected?", "claim_id":claim["claim_id"]})
    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == "EXPLAIN_DECISION"
    assert body["decision"]["decision"] == "NOT_COVERED"
    assert body["citations"][0]["clause_id"] == "GEN-1.1"

def test_job_submission_returns_202_and_deduplicates_idempotency_key(setup_runtime):
    client, claim, calls = setup_runtime
    headers = {"Idempotency-Key":"claim-submit-0001"}
    first = client.post(f"/claims/{claim['claim_id']}/triage", headers=headers)
    second = client.post(f"/claims/{claim['claim_id']}/triage", headers=headers)
    assert first.status_code == second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]
    assert first.json()["state"] == "QUEUED"
    assert len(client.app.state.test_jobs) == 1
    assert not any(write for _, _, write in calls)


def test_documented_job_create_and_result_endpoints(setup_runtime):
    client, claim, _ = setup_runtime
    created = client.post("/triage/jobs", json={"claim_id": claim["claim_id"]},
                          headers={"Idempotency-Key":"documented-route-0001"})
    assert created.status_code == 202
    job_id = created.json()["job_id"]
    assert client.get(f"/triage/jobs/{job_id}/result").status_code == 409

    result = {"claim_id":claim["claim_id"],"decision":"COVERED","payout_amount":500,
              "primary_clause":"MOTOR-2.1","thread_id":created.json()["thread_id"]}
    client.app.state.test_jobs[job_id].update(state="COMPLETED", result=result)
    response = client.get(f"/triage/jobs/{job_id}/result")
    assert response.status_code == 200
    assert response.json() == {"job_id":job_id,"state":"COMPLETED","result":result}


def test_job_events_replay_after_last_event_id(setup_runtime):
    client, claim, _ = setup_runtime
    job = client.post(f"/claims/{claim['claim_id']}/triage", headers={"Idempotency-Key":"claim-submit-0002"}).json()
    job_id = job["job_id"]
    client.app.state.test_jobs[job_id]["state"] = "COMPLETED"
    for event_id, event_type in ((2, "decision"), (3, "done")):
        client.app.state.test_events[job_id].append({"event_id":event_id,"event_type":event_type,"node":None,
            "status":"COMPLETED","message":"Persisted event","payload":{"job_id":job_id},"created_at":datetime.now(timezone.utc)})
    response = client.get(f"/triage/jobs/{job_id}/events", headers={"Last-Event-ID":"1"})
    assert response.status_code == 200
    assert "id: 2\nevent: decision" in response.text
    assert "id: 3\nevent: done" in response.text
    assert "id: 1\nevent: status" not in response.text


def test_job_status_and_events_are_owner_scoped(setup_runtime):
    client, claim, _ = setup_runtime
    job = client.post(f"/claims/{claim['claim_id']}/triage/run").json()
    client.app.state.test_jobs[job["job_id"]]["requested_by"] = "another.handler"
    assert client.get(f"/triage/jobs/{job['job_id']}").status_code == 404
    assert client.get(f"/triage/jobs/{job['job_id']}/events").status_code == 404
def test_approval_is_version_bound_and_enqueued(setup_runtime):
    client, claim, calls = setup_runtime
    job = client.post(f"/claims/{claim['claim_id']}/triage/run").json()
    from claimsense.main import approval_version
    record = {"claim_id":claim["claim_id"],"decision":"COVERED","payout_amount":1200,"thread_id":job["thread_id"]}
    record["approval_version"] = approval_version(record, job["job_id"])
    client.app.state.test_jobs[job["job_id"]].update(state="AWAITING_APPROVAL", result=record)
    approval_headers = {"Idempotency-Key":"approval-request-0001"}
    stale = client.post(f"/triage/jobs/{job['job_id']}/approval", headers=approval_headers, json={"approve":True,"expected_version":"0" * 64})
    assert stale.status_code == 409
    approved_payload = {"approve":True,"expected_version":record["approval_version"],"reviewer":"spoofed"}
    approved = client.post(f"/triage/jobs/{job['job_id']}/approval", headers=approval_headers, json=approved_payload)
    assert approved.status_code == 202
    assert approved.json()["state"] == "RESUME_QUEUED"
    repeated = client.post(f"/triage/jobs/{job['job_id']}/approval", headers=approval_headers, json=approved_payload)
    assert repeated.status_code == 202
    changed = client.post(f"/triage/jobs/{job['job_id']}/approval", headers=approval_headers,
                          json={**approved_payload,"note":"changed"})
    assert changed.status_code == 409
    client.app.state.test_jobs[job["job_id"]]["state"] = "COMPLETED"
    replayed = client.post(f"/triage/jobs/{job['job_id']}/approval", headers=approval_headers, json=approved_payload)
    assert replayed.status_code == 202 and replayed.json()["state"] == "COMPLETED"
    assert client.app.state.test_approvals[-1]["reviewer"] == "test.handler"
    assert not any(write for _, _, write in calls)


def test_rejection_requires_reason_and_edit_requires_note(setup_runtime):
    client, claim, calls = setup_runtime
    from claimsense.main import approval_version
    for approval in ({"approve":False}, {"approve":True,"payout_override":100}):
        job = client.post(f"/claims/{claim['claim_id']}/triage/run").json()
        record = {"claim_id":claim["claim_id"],"decision":"COVERED","payout_amount":1200,"thread_id":job["thread_id"]}
        record["approval_version"] = approval_version(record, job["job_id"])
        client.app.state.test_jobs[job["job_id"]].update(state="AWAITING_APPROVAL", result=record)
        response = client.post(f"/triage/jobs/{job['job_id']}/approval", headers={"Idempotency-Key":f"approval-reject-{job['job_id']}"}, json={**approval,"expected_version":record["approval_version"]})
        assert response.status_code == 409
    assert not any(write for _, _, write in calls)


def test_claims_endpoints_require_jwt(setup_runtime):
    client, claim, _ = setup_runtime
    client.headers.pop("Authorization")
    assert client.get("/claims").status_code == 401
    assert client.get(f"/claims/{claim['claim_id']}").status_code == 401


def test_api_rejects_oversized_request_body(setup_runtime):
    client, _, _ = setup_runtime
    response = client.post("/chat", content=b"x" * 65537,
                           headers={"Content-Type":"application/json"})
    assert response.status_code == 413

def test_login_returns_jwt_and_rejects_bad_password(setup_runtime):
    client, _, _ = setup_runtime
    bad = client.post("/auth/login", json={"username":"test.handler", "password":"wrong"})
    assert bad.status_code == 401
    good = client.post("/auth/login", json={"username":"test.handler", "password":"test-password"})
    assert good.status_code == 200
    assert good.json()["token_type"] == "bearer"
    assert good.json()["user"]["username"] == "test.handler"

def test_approval_identity_comes_from_jwt_not_request_body(setup_runtime):
    client, claim, calls = setup_runtime
    job = client.post(f"/claims/{claim['claim_id']}/triage/run").json()
    from claimsense.main import approval_version
    record = {"claim_id":claim["claim_id"],"decision":"COVERED","payout_amount":1200,"thread_id":job["thread_id"]}
    record["approval_version"] = approval_version(record, job["job_id"])
    client.app.state.test_jobs[job["job_id"]].update(state="AWAITING_APPROVAL", result=record)
    response = client.post(f"/approvals/{job['thread_id']}", headers={"Idempotency-Key":"approval-identity-0001"}, json={"approve":True,"expected_version":record["approval_version"],"reviewer":"attacker-supplied-name"})
    assert response.status_code == 202
    assert client.app.state.test_approvals[-1]["reviewer"] == "test.handler"
    assert not any(write for _, _, write in calls)
