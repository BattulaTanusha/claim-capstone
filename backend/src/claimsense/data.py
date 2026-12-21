"""DATA_DIR-backed read-only access to generated ClaimSense records."""
import json, os
from pathlib import Path
from typing import Any

DATA_DIR = Path(os.getenv("DATA_DIR", "./data"))

def load_json(name: str) -> Any:
    path = DATA_DIR / name
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing. Run scripts/generate_claims_data.py first.")
    return json.loads(path.read_text(encoding="utf-8"))

def records() -> tuple[list[dict], list[dict], list[dict]]:
    return load_json("claims.json"), load_json("policies.json"), load_json("claim_history.json")

def claim_bundle(claim_id: str) -> tuple[dict, dict, list[dict]]:
    claims, policies, history = records()
    claim = next((x for x in claims if x["claim_id"] == claim_id), None)
    if claim is None: raise KeyError(claim_id)
    policy = next((x for x in policies if x["policy_number"] == claim["policy_number"]), None)
    if policy is None: raise KeyError(f"Policy for {claim_id} not found")
    prior = [x for x in history if x["customer_id"] == claim["customer_id"]]
    return claim, policy, prior
