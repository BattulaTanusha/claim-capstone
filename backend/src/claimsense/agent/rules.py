"""Deterministic ClaimSense business rules. No ground-truth file is read here."""
from datetime import date

REQUIRED = {
 ("MOTOR","collision"): ["repair_estimate","driving_licence","registration_certificate"],
 ("MOTOR","flood"): ["repair_estimate","registration_certificate","photos"],
 ("MOTOR","theft"): ["fir","registration_certificate","original_keys"],
 ("HOME","burst_pipe"): ["photos","invoice_or_estimate"],
 ("HOME","fire"): ["photos","invoice_or_estimate","fire_brigade_report"],
 ("HOME","burglary"): ["fir","invoice_or_estimate"],
 ("TRAVEL","trip_cancellation"): ["medical_certificate","booking_invoice"],
 ("TRAVEL","baggage_delay"): ["airline_pir"],
 ("TRAVEL","medical_abroad"): ["hospital_bill","discharge_summary"],
}
COVER = {("MOTOR","collision"):"MOTOR-2.1",("MOTOR","flood"):"MOTOR-2.2",("MOTOR","theft"):"MOTOR-2.3",("HOME","burst_pipe"):"HOME-2.1",("HOME","fire"):"HOME-2.2",("HOME","burglary"):"HOME-2.3",("TRAVEL","trip_cancellation"):"TRAVEL-2.1",("TRAVEL","baggage_delay"):"TRAVEL-2.2",("TRAVEL","medical_abroad"):"TRAVEL-2.3"}
def _d(s: str) -> date: return date.fromisoformat(s)
def depreciation(age: float) -> float: return 0 if age < 1 else .15 if age < 3 else .30 if age < 5 else .50

def fraud_indicators(claim: dict, policy: dict, history: list[dict]) -> list[str]:
    incident = _d(claim["incident_date"]); flags=[]
    if 0 <= (incident-_d(policy["inception_date"])).days <= 15: flags.append("a")
    prior = sum(1 for h in history if 0 <= (incident-_d(h["date"])).days <= 365)
    if prior >= 3: flags.append("b")
    if (_d(claim["reported_date"])-incident).days > 30: flags.append("c")
    return flags

def calculate_payout(claim: dict, policy: dict) -> tuple[int, dict]:
    product, kind = claim["product"], claim["claim_type"]; cap=int(policy["sum_insured"]); deductible=int(policy["deductible"])
    b: dict = {"claimed_amount": int(claim["claimed_amount"]), "deductible": deductible, "sum_insured_cap": cap}
    if product == "MOTOR" and kind == "theft":
        eligible=cap; deductible=2500; b.update(idv=cap,eligible_before_deductible=eligible,deductible=deductible)
    elif product == "MOTOR":
        parts=int(claim["estimate"]["parts"]); labour=int(claim["estimate"]["labour"]); rate=depreciation(float(claim["vehicle"]["age_years"]))
        dep=round(parts*rate); eligible=min(parts-dep+labour,cap); deductible=2500; b.update(parts=parts,labour=labour,depreciation_rate=rate,depreciation_amount=dep,eligible_before_deductible=eligible,deductible=deductible)
    elif product == "HOME":
        jewel=sum(int(x["amount"]) for x in claim["items"] if x["category"]=="jewellery"); other=sum(int(x["amount"]) for x in claim["items"] if x["category"]!="jewellery")
        eligible=min(other+min(jewel,50000),cap); b.update(jewellery_claimed=jewel,jewellery_allowed=min(jewel,50000),eligible_before_deductible=eligible)
    elif product == "TRAVEL" and kind == "baggage_delay":
        eligible=5000; deductible=0; b.update(fixed_benefit=5000,deductible=0)
    else:
        eligible=min(int(claim["claimed_amount"]),cap); b["eligible_before_deductible"]=eligible
    amount=max(round(eligible)-deductible,0); b["payout_amount"]=amount
    return amount,b

def assess(claim: dict, policy: dict, history: list[dict], screened: dict, thread_id: str, indicators: list[str] | None = None) -> dict:
    product, kind=claim["product"],claim["claim_type"]; flags=indicators if indicators is not None else fraud_indicators(claim,policy,history); required=REQUIRED[(product,kind)]
    missing=sorted(set(required)-set(claim.get("documents_received",[])))
    primary=COVER[(product,kind)]; decision="COVERED"; payout=0; breakdown={}; cited=[primary]
    if len(flags)>=2: decision="REFER_SIU"; primary="GEN-3.1"; cited=[primary]
    elif not (_d(policy["inception_date"]) <= _d(claim["incident_date"]) <= _d(policy["expiry_date"])): decision="NOT_COVERED"; primary="GEN-1.1"; cited=[primary]
    else:
        if product=="TRAVEL" and kind=="baggage_delay" and int(claim.get("trip",{}).get("baggage_delay_hours",0))<12: decision="NOT_COVERED"; primary="TRAVEL-2.2"; cited=[primary]
        elif missing: decision="NEEDS_INFO"; primary="GEN-2.1"; cited=[primary]
        else:
            payout,breakdown=calculate_payout(claim,policy)
            if product=="MOTOR": cited += ["MOTOR-5.1"] + (["MOTOR-5.2"] if breakdown.get("depreciation_amount",0)>0 else [])
            elif product=="HOME": cited += ["HOME-5.1"] + (["HOME-5.2"] if breakdown.get("jewellery_claimed",0)>50000 else [])
            elif kind!="baggage_delay": cited += ["TRAVEL-5.1"]
    reasons={"COVERED":"The claim meets the policy period, cover conditions and document requirements.","NOT_COVERED":"A policy period, exclusion or cover condition prevents cover.","NEEDS_INFO":"Required supporting documents are missing.","REFER_SIU":"At least two fraud indicators require Special Investigations Unit review."}
    return {"claim_id":claim["claim_id"],"decision":decision,"payout_amount":payout,"primary_clause":primary,"cited_clauses":list(dict.fromkeys(cited)),"missing_documents":missing if decision=="NEEDS_INFO" else [],"fraud_indicators":flags,"rationale":reasons[decision],"status":"awaiting_approval","payout_breakdown":breakdown,"guard_codes":screened["codes"],"thread_id":thread_id,"tokens":0,"cost_usd":0.0,"latency_ms":0}
