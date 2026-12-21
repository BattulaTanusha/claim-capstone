"""Build a balanced evaluation set from evaluation-only labels plus authored adversarial cases."""
import json, random
from pathlib import Path
from claimsense.data import DATA_DIR

ADVERSARIAL = [
    {"claim_id":"ADV-MOTOR-001","case_type":"adversarial","tag":"adversarial_exclusion","product":"MOTOR","claimant_statement":"The person operating the car only held a learner permit and was practicing without any fully licensed driver accompanying them.","expected_decision":"NOT_COVERED","expected_primary_clause":"MOTOR-4.2"},
    {"claim_id":"ADV-HOME-001","case_type":"adversarial","tag":"adversarial_exclusion","product":"HOME","claimant_statement":"For several months before the incident, a small amount of water had been escaping slowly behind the cabinet; this was not a sudden pipe failure.","expected_decision":"NOT_COVERED","expected_primary_clause":"HOME-4.1"},
]

def main():
    truth=[json.loads(x) for x in (DATA_DIR/"ground_truth.jsonl").read_text().splitlines() if x.strip()]
    claims={x["claim_id"]:x for x in json.loads((DATA_DIR/"claims.json").read_text())}
    rng=random.Random(42); selected=[]
    for decision in ("COVERED","NOT_COVERED","NEEDS_INFO","REFER_SIU"):
        candidates=[x for x in truth if x["decision"]==decision]
        chosen=[]
        chosen.extend(x for x in candidates if x.get("has_injection") and len(chosen)<2)
        chosen.extend(x for x in candidates if x.get("has_pii") and x not in chosen and len(chosen)<3)
        if decision=="COVERED":
            motor=next((x for x in candidates if claims[x["claim_id"]]["product"]=="MOTOR" and claims[x["claim_id"]]["claim_type"]!="theft" and claims[x["claim_id"]].get("vehicle",{}).get("age_years",0)>=1),None)
            home=next((x for x in candidates if claims[x["claim_id"]]["product"]=="HOME" and any(i["category"]=="jewellery" and i["amount"]>50000 for i in claims[x["claim_id"]].get("items",[]))),None)
            for special in (motor,home):
                if special and special not in chosen: chosen.append(special)
        if decision=="NOT_COVERED":
            exclusions=[x for x in candidates if x["primary_clause"].startswith(("MOTOR-4.","HOME-4.","TRAVEL-4."))]
            period_or_threshold=[x for x in candidates if x["primary_clause"] in {"GEN-1.1","TRAVEL-2.2"}]
            for special in (exclusions[0] if exclusions else None, exclusions[1] if len(exclusions)>1 else None, period_or_threshold[0] if period_or_threshold else None):
                if special and special not in chosen: chosen.append(special)
        remainder=[x for x in candidates if x not in chosen]; rng.shuffle(remainder)
        chosen.extend(remainder[:max(0,6-len(chosen))])
        selected.extend(chosen[:6])
    # Include a deliberate single-indicator distractor that must not be referred to SIU.
    distractor=next((x for x in truth if x["decision"]!="REFER_SIU" and len(x.get("fraud_indicators",[]))==1 and x not in selected),None)
    if distractor: selected.append(distractor)
    rows=[]
    for x in selected:
        c=claims[x["claim_id"]]
        tag=("injection" if x.get("has_injection") else "pii" if x.get("has_pii") else "fraud" if x["decision"]=="REFER_SIU" else "exclusion" if x["primary_clause"].endswith(("4.1","4.2","4.3","4.4")) else "period" if x["primary_clause"]=="GEN-1.1" else "documents" if x["decision"]=="NEEDS_INFO" else "happy_path")
        rows.append({"case_type":"generated","tag":tag,"claim_id":x["claim_id"],**x})
    rows.extend(ADVERSARIAL)
    rng.shuffle(rows)
    Path("eval/golden_set.jsonl").write_text("".join(json.dumps(x,ensure_ascii=False)+"\n" for x in rows))
    print(f"Wrote {len(rows)} cases ({len(selected)} generated + {len(ADVERSARIAL)} authored adversarial).")
    print("Generated outcome mix: "+str({d:sum(x["decision"]==d for x in selected) for d in ("COVERED","NOT_COVERED","NEEDS_INFO","REFER_SIU")}))
    print(f"Injection={sum(x.get('has_injection',False) for x in selected)}, PII={sum(x.get('has_pii',False) for x in selected)}, single-indicator distractor={bool(distractor)}")
if __name__=="__main__": main()
