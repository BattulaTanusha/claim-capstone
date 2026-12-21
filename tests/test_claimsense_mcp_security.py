import asyncio
import json

import pytest

from mcp_server import server


def test_read_token_cannot_write(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr(server, "TOKENS", {"read": {"claims:read", "policies:read"}})
    with pytest.raises(PermissionError):
        server.write_outbox("read", "claims:write", {"action":"request_documents", "claim_id":"C1", "idempotency_key":"K1"})


def test_write_idempotency_and_payment_must_match_approval(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr(server, "TOKENS", {"decide": {"claims:decide", "payments:write"}, "action": {"claims:write"}})
    decision = {"action":"record_decision", "claim_id":"C1", "decision":"COVERED", "payout_amount":1200, "approved_by":"handler", "idempotency_key":"C1:T1"}
    assert server.write_outbox("decide", "claims:decide", decision)["duplicate"] is False
    assert server.write_outbox("decide", "claims:decide", decision)["duplicate"] is True
    altered_decision = {**decision, "payout_amount": 1500}
    with pytest.raises(ValueError):
        server.write_outbox("decide", "claims:decide", altered_decision)
    wrong_amount = {"action":"issue_payout", "claim_id":"C1", "amount":999, "approved_by":"handler", "idempotency_key":"C1:T1"}
    with pytest.raises(PermissionError):
        server.write_outbox("decide", "payments:write", wrong_amount)
    payout = {**wrong_amount, "amount":1200}
    assert server.write_outbox("decide", "payments:write", payout)["duplicate"] is False
    assert server.write_outbox("decide", "payments:write", payout)["duplicate"] is True
    records = [json.loads(line) for line in (tmp_path / "outbox" / "actions.jsonl").read_text().splitlines()]
    assert len(records) == 2


def test_read_scope_can_retrieve_persisted_decision_without_writing(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr(server, "TOKENS", {"read":{"claims:read"}, "decide":{"claims:decide"}})
    decision = {"action":"record_decision", "claim_id":"C1", "decision":"NOT_COVERED", "primary_clause":"GEN-1.1", "idempotency_key":"C1:T1"}
    server.write_outbox("decide", "claims:decide", decision)
    assert server.get_claim_decisions("read", "C1") == [decision]
    assert server.get_claim_decisions("read", "C2") == []


def test_claim_read_screens_pii_and_excludes_unneeded_identifiers(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DATA", tmp_path)
    monkeypatch.setattr(server, "TOKENS", {"read":{"claims:read"}})
    (tmp_path / "claims.json").write_text(json.dumps([{
        "claim_id":"C1", "customer_id":"CUSTOMER-1", "policy_number":"P1",
        "product":"MOTOR", "claim_type":"collision", "incident_date":"2026-01-01",
        "reported_date":"2026-01-02", "status":"open", "claimed_amount":1000,
        "claimant_statement":"PAN ABCDE1234F and Aadhaar 1234 5678 9012",
        "vehicle":{"make_model":"Model X", "age_years":2, "registration":"AB12C3456"},
    }]), encoding="utf-8")
    result=server.get_claim("read", "C1")
    assert "customer_id" not in result
    assert "registration" not in result["vehicle"]
    assert "ABCDE1234F" not in result["claimant_statement"]
    assert "1234 5678 9012" not in result["claimant_statement"]
    assert "pii_redacted" in result["screening_flags"]


def test_postgres_mcp_views_keep_customer_identifiers_internal(monkeypatch):
    from claimsense import repositories

    async def fake_claim(claim_id):
        return {"claim_id":claim_id,"customer_id":"CUSTOMER-1","policy_number":"P1",
                "product":"MOTOR","claimant_statement":"PAN ABCDE1234F",
                "vehicle":{"make_model":"Model X","age_years":2,"registration":"AB12C3456"}}

    async def fake_history(customer_id, before_date):
        assert customer_id == "CUSTOMER-1"
        return [{"customer_id":customer_id,"claim_id":"OLD-1","date":"2025-01-01","amount":100}]

    monkeypatch.setattr(repositories, "get_claim", fake_claim)
    monkeypatch.setattr(repositories, "get_claim_history", fake_history)
    from mcp_server import server

    safe_claim = server._safe_claim_view(asyncio.run(server._pg_claim("C1")))
    history = asyncio.run(server._pg_history("C1", "2026-01-01"))
    assert "customer_id" not in safe_claim
    assert "registration" not in safe_claim["vehicle"]
    assert "ABCDE1234F" not in safe_claim["claimant_statement"]
    assert history == [{"claim_id":"OLD-1","date":"2025-01-01","amount":100}]
