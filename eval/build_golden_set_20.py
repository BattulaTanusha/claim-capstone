"""Create a fixed, balanced 20-case subset for baseline/improvement comparisons."""
from __future__ import annotations

import json
from pathlib import Path

GENERATED_IDS = (
    "CLM-20260033", "CLM-20260002", "CLM-20260007", "CLM-20260006", "CLM-20260001",
    "CLM-20260019", "CLM-20260042", "CLM-20260003", "CLM-20260014", "CLM-20260024",
    "CLM-20260040", "CLM-20260022", "CLM-20260054", "CLM-20260025",
    "CLM-20260066", "CLM-20260043", "CLM-20260018", "CLM-20260020",
)


def main() -> None:
    source = Path("eval/golden_set.jsonl")
    cases = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_id = {case["claim_id"]: case for case in cases}
    missing = [claim_id for claim_id in GENERATED_IDS if claim_id not in by_id]
    if missing:
        raise RuntimeError(f"Fixed evaluation cases are missing: {', '.join(missing)}")
    generated = [by_id[claim_id] for claim_id in GENERATED_IDS]
    adversarial = [case for case in cases if case.get("case_type") == "adversarial"]
    if len(adversarial) != 2:
        raise RuntimeError(f"Expected two authored adversarial cases; found {len(adversarial)}")
    rows = generated + adversarial
    if len(rows) != 20:
        raise RuntimeError(f"Expected exactly 20 cases; found {len(rows)}")
    outcomes = {case["decision"] for case in generated}
    if outcomes != {"COVERED", "NOT_COVERED", "NEEDS_INFO", "REFER_SIU"}:
        raise RuntimeError(f"Fixed set does not include every decision outcome: {outcomes}")
    output = Path("eval/golden_set_20.jsonl")
    output.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in rows),
        encoding="utf-8",
    )
    print(f"Wrote {len(rows)} fixed cases: {len(generated)} generated and {len(adversarial)} adversarial.")


if __name__ == "__main__":
    main()
