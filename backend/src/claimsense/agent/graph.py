"""Durable ClaimSense LangGraph workflow with a human approval interrupt."""
from __future__ import annotations

import os
import time
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from claimsense.agent.llm_assessment import assess_exclusion
from claimsense.agent.rules import COVER, REQUIRED, calculate_payout, fraud_indicators
from claimsense.data import DATA_DIR
from claimsense.guards.screening import contains_pii, screen_claimant_text
from claimsense.mcp_client import call_mcp
from claimsense.observability import instrument_node
from claimsense.retrieval.clauses import ClauseIndex
from claimsense.retrieval.vector_store import search_policy_clauses


class ClaimState(TypedDict, total=False):
    claim_id: str; claim: dict; policy: dict; history: list[dict]
    screened: dict; indicators: list[str]; clauses: list[dict]; assessment: dict
    decision: str; primary_clause: str; cited_clauses: list[str]
    missing_documents: list[str]; payout_amount: int; payout_breakdown: dict
    rationale: str; guard_codes: list[str]; thread_id: str; reviewer_action: dict
    result: dict; error: str; started: float; tokens: int; cost_usd: float; stop_reason: str; step_count: int

async def load_claim(state: ClaimState) -> dict:
    claim = await call_mcp("get_claim_tool", {"claim_id": state["claim_id"]})
    policy = await call_mcp("get_policy_tool", {"policy_number": claim["policy_number"]})
    history = await call_mcp("get_claim_history_tool", {"claim_id": state["claim_id"], "before_date": claim["incident_date"]})
    return {"claim": claim, "policy": policy, "history": history, "started": time.perf_counter(), "step_count": 1}

def screen(state: ClaimState) -> dict:
    screened = screen_claimant_text(state["claim"].get("claimant_statement", ""))
    return {"screened": screened, "guard_codes": screened["codes"], "step_count": state.get("step_count", 0) + 1}

def fraud(state: ClaimState) -> dict:
    return {"indicators": fraud_indicators(state["claim"], state["policy"], state["history"]), "step_count": state.get("step_count", 0) + 1}

async def retrieve(state: ClaimState) -> dict:
    index = ClauseIndex()
    product = state["claim"]["product"]
    kind = state["claim"]["claim_type"]
    hits = await search_policy_clauses(
        f"{product} {kind} policy coverage exclusions settlement", product=product, k=20, data_dir=DATA_DIR
    )
    # Keep all product exclusions plus the general conditions for the assessment contract.
    primary_cover = COVER[(product, kind)]
    wanted = [
        clause
        for clause in index.clauses
        if clause.clause_id == primary_cover
        or clause.clause_id.startswith((product + "-4.", product + "-5.", "GEN-"))
    ]
    selected = {x.clause_id: x for x in hits + wanted}
    return {"clauses": [x.model_dump() for x in selected.values()], "step_count": state.get("step_count", 0) + 1}

async def assess(state: ClaimState) -> dict:
    claim, policy = state["claim"], state["policy"]
    flags = state["indicators"]
    missing = sorted(set(REQUIRED[(claim["product"], claim["claim_type"])]) - set(claim.get("documents_received", [])))
    primary = COVER[(claim["product"], claim["claim_type"])]
    decision, rationale, cited, payout, breakdown = "COVERED", "The claim meets the policy requirements.", [primary], 0, {}
    if len(flags) >= 2:
        decision, primary, cited, rationale = "REFER_SIU", "GEN-3.1", ["GEN-3.1"], "Two or more fraud indicators require SIU review."
    elif not (policy["inception_date"] <= claim["incident_date"] <= policy["expiry_date"]):
        decision, primary, cited, rationale = "NOT_COVERED", "GEN-1.1", ["GEN-1.1"], "The incident falls outside the policy period."
    else:
        prod = claim["product"]
        exclusion_clauses = [c for c in state["clauses"] if c["clause_id"].startswith(prod + "-4.")]
        llm_result = await assess_exclusion(state["screened"]["text"], exclusion_clauses)
        if llm_result["applies"]:
            decision, primary, cited = "NOT_COVERED", llm_result["clause_id"], [llm_result["clause_id"]]
            rationale = llm_result["rationale"]
        elif prod == "TRAVEL" and claim["claim_type"] == "baggage_delay" and int(claim.get("trip", {}).get("baggage_delay_hours", 0)) < 12:
            decision, primary, cited, rationale = "NOT_COVERED", "TRAVEL-2.2", ["TRAVEL-2.2"], "Baggage delay is below the 12-hour cover threshold."
        elif missing:
            decision, primary, cited, rationale = "NEEDS_INFO", "GEN-2.1", ["GEN-2.1"], "Required supporting documents are missing."
        else:
            payout, breakdown = calculate_payout(claim, policy)
            if prod == "MOTOR": cited += ["MOTOR-5.1"] + (["MOTOR-5.2"] if breakdown.get("depreciation_amount", 0) else [])
            elif prod == "HOME": cited += ["HOME-5.1"] + (["HOME-5.2"] if breakdown.get("jewellery_claimed", 0) > 50000 else [])
            elif claim["claim_type"] != "baggage_delay": cited += ["TRAVEL-5.1"]
    if decision != "NEEDS_INFO": missing = []
    return {"decision": decision, "primary_clause": primary, "cited_clauses": list(dict.fromkeys(cited)), "missing_documents": missing, "payout_amount": payout, "payout_breakdown": breakdown, "rationale": rationale, "tokens": int(llm_result.get("tokens", 0)) if "llm_result" in locals() else 0, "cost_usd": float(llm_result.get("cost_usd", 0)) if "llm_result" in locals() else 0.0, "step_count": state.get("step_count", 0) + 1}

def validate(state: ClaimState) -> dict:
    valid = {c["clause_id"] for c in state["clauses"]}
    cited = state["cited_clauses"]
    if not set(cited).issubset(valid): raise ValueError("Citation validation failed")
    if contains_pii(state["rationale"]): raise ValueError("PII detected in rationale; refusing to expose result")
    if state["decision"] == "COVERED":
        expected, _ = calculate_payout(state["claim"], state["policy"])
        if expected != state["payout_amount"]: raise ValueError("Payout validation failed")
    result = {"claim_id": state["claim_id"], "decision": state["decision"], "payout_amount": state["payout_amount"], "primary_clause": state["primary_clause"], "cited_clauses": cited, "missing_documents": state["missing_documents"], "fraud_indicators": state["indicators"], "rationale": state["rationale"], "status": "awaiting_approval", "payout_breakdown": state["payout_breakdown"], "guard_codes": state["guard_codes"], "thread_id": state["thread_id"], "tokens": state.get("tokens", 0), "cost_usd": state.get("cost_usd", 0.0), "latency_ms": round((time.perf_counter() - state.get("started", time.perf_counter())) * 1000), "stop_reason": state.get("stop_reason"), "steps": state.get("step_count", 0) + 1, "clause_evidence": [c for c in state["clauses"] if c["clause_id"] in cited]}
    return {"result": result, "step_count": state.get("step_count", 0) + 1}

def route_after_validate(state: ClaimState) -> str:
    max_cost = float(os.getenv("MAX_COST_USD_PER_CLAIM", "0.02"))
    max_steps = int(os.getenv("MAX_STEPS", "12"))
    max_tokens = int(os.getenv("MAX_TOKENS_PER_CLAIM", "8000"))
    tail_steps = 2 if state["decision"] in ("COVERED", "NOT_COVERED") else 1
    if (state.get("cost_usd", 0.0) > max_cost or state.get("tokens", 0) > max_tokens
            or state.get("step_count", 0) + tail_steps > max_steps):
        return "halt"
    return "approval_gate" if state["decision"] in ("COVERED", "NOT_COVERED") else "act"

def halt(state: ClaimState) -> dict:
    if state.get("cost_usd", 0.0) > float(os.getenv("MAX_COST_USD_PER_CLAIM", "0.02")):
        reason = "cost_budget_exceeded"
    elif state.get("tokens", 0) > int(os.getenv("MAX_TOKENS_PER_CLAIM", "8000")):
        reason = "token_budget_exceeded"
    else:
        reason = "step_budget_exceeded"
    return {"stop_reason": reason, "result": dict(state["result"], status="halted", stop_reason=reason, steps=state.get("step_count", 0) + 1), "step_count": state.get("step_count", 0) + 1}

def approval_gate(state: ClaimState) -> dict:
    action = interrupt({"thread_id": state["thread_id"], "action": state["decision"], "payload": state["result"]})
    return {"reviewer_action": action, "step_count": state.get("step_count", 0) + 1}

def _action_reference(action: str, key: str, receipt: Any) -> dict:
    receipt = receipt if isinstance(receipt, dict) else {}
    return {"action": action, "reference": str(receipt.get("action_reference", key)),
            "timestamp": str(receipt.get("action_timestamp", ""))}

async def act(state: ClaimState) -> dict:
    d = state["decision"]
    references = []
    if d == "NEEDS_INFO":
        key = f"{state['claim_id']}:NEEDS_INFO"
        receipt = await call_mcp("request_documents_tool", {"claim_id": state["claim_id"], "documents": state["missing_documents"], "idempotency_key": key}, write=True)
        references.append(_action_reference("request_documents", key, receipt))
        status = "info_requested"
    elif d == "REFER_SIU":
        key = f"{state['claim_id']}:REFER_SIU"
        receipt = await call_mcp("refer_to_siu_tool", {"claim_id": state["claim_id"], "indicators": state["indicators"], "idempotency_key": key}, write=True)
        references.append(_action_reference("refer_to_siu", key, receipt))
        status = "referred"
    else:
        approval = state["reviewer_action"]
        if not approval.get("approve"):
            result = dict(state["result"], status="rejected", handler_action="rejected",
                          approved_by=approval["reviewer"], handler_action_at=approval.get("approval_timestamp"),
                          steps=state.get("step_count", 0) + 1)
            return {"result": result}
        reviewer = approval["reviewer"]
        amount = approval.get("payout_override") if approval.get("payout_override") is not None else state["payout_amount"]
        if amount < 0 or (amount != state["payout_amount"] and not approval.get("note", "").strip()):
            raise ValueError("Edited payout requires a non-negative amount and reviewer note")
        key = f"{state['claim_id']}:{state['thread_id']}"
        decision_receipt = await call_mcp("record_decision_tool", {"claim_id": state["claim_id"], "decision": d, "primary_clause": state["primary_clause"], "payout_amount": amount, "approved_by": reviewer, "reviewer_note": approval.get("note", ""), "idempotency_key": key}, write=True)
        references.append(_action_reference("record_decision", key, decision_receipt))
        if d == "COVERED":
            payout_receipt = await call_mcp("issue_payout_tool", {"claim_id": state["claim_id"], "amount": amount, "approved_by": reviewer, "idempotency_key": key}, write=True)
            references.append(_action_reference("issue_payout", key, payout_receipt))
        breakdown = dict(state["payout_breakdown"])
        if amount != state["payout_amount"]: breakdown["reviewer_override"] = amount
        return {"result": dict(state["result"], payout_amount=amount, payout_breakdown=breakdown, status="recorded",
                               handler_action="approved", approved_by=reviewer,
                               handler_action_at=approval.get("approval_timestamp"), action_references=references,
                               steps=state.get("step_count", 0) + 1), "step_count": state.get("step_count", 0) + 1}
    return {"result": dict(state["result"], status=status, action_references=references,
                           steps=state.get("step_count", 0) + 1), "step_count": state.get("step_count", 0) + 1}

def build_graph(checkpointer: Any):
    graph = StateGraph(ClaimState)
    nodes = {
        "load_claim": load_claim,
        "screen_input": screen,
        "fraud_check": fraud,
        "retrieve_clauses": retrieve,
        "assess": assess,
        "validate_output": validate,
        "approval_gate": approval_gate,
        "act": act,
        "halt": halt,
    }
    for name, node in nodes.items():
        graph.add_node(name, instrument_node(name, node))
    graph.add_edge(START, "load_claim"); graph.add_edge("load_claim", "screen_input"); graph.add_edge("screen_input", "fraud_check")
    graph.add_edge("fraud_check", "retrieve_clauses"); graph.add_edge("retrieve_clauses", "assess"); graph.add_edge("assess", "validate_output")
    graph.add_conditional_edges("validate_output", route_after_validate, {"approval_gate":"approval_gate", "act":"act", "halt":"halt"})
    graph.add_edge("approval_gate", "act"); graph.add_edge("act", END); graph.add_edge("halt", END)
    return graph.compile(checkpointer=checkpointer)
