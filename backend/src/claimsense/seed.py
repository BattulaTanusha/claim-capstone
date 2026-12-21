"""Idempotent import of generated application JSON into PostgreSQL."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from claimsense.database import close_pool, get_pool
from claimsense.privacy import decrypt_json, decrypt_text, encrypt_json, encrypt_text


def _migrations_dir() -> Path:
    configured = Path(os.getenv("CLAIMSENSE_MIGRATIONS_DIR", "migrations"))
    candidates = (configured, Path(__file__).resolve().parents[3] / "migrations")
    for candidate in candidates:
        if candidate.is_dir() and list(candidate.glob("*.sql")):
            return candidate
    raise FileNotFoundError("Could not find SQL migrations directory")


def _read(data_dir: Path, name: str) -> list[dict[str, Any]]:
    value = json.loads((data_dir / name).read_text(encoding="utf-8"))
    if not isinstance(value, list):
        raise ValueError(f"{name} must contain a JSON array")
    return value


def _date(value: str) -> date:
    return date.fromisoformat(value)


async def apply_migrations() -> None:
    pool = await get_pool()
    async with pool.acquire() as connection:
        for migration in sorted(_migrations_dir().glob("*.sql")):
            async with connection.transaction():
                has_migration_table = await connection.fetchval("SELECT to_regclass('schema_migrations') IS NOT NULL")
                if has_migration_table and await connection.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM schema_migrations WHERE version=$1)", migration.stem
                ):
                    continue
                await connection.execute(migration.read_text(encoding="utf-8"))
                await connection.execute(
                    "INSERT INTO schema_migrations(version) VALUES ($1) ON CONFLICT DO NOTHING", migration.stem
                )


async def seed_json(data_dir: Path) -> dict[str, dict[str, int]]:
    await apply_migrations()
    customers = _read(data_dir, "customers.json")
    policies = _read(data_dir, "policies.json")
    claims = _read(data_dir, "claims.json")
    history = _read(data_dir, "claim_history.json")
    if len({item["customer_id"] for item in customers}) != len(customers):
        raise ValueError("Duplicate customer_id values in customers.json")
    if len({item["policy_number"] for item in policies}) != len(policies):
        raise ValueError("Duplicate policy_number values in policies.json")
    if len({item["claim_id"] for item in claims}) != len(claims):
        raise ValueError("Duplicate claim_id values in claims.json")

    counts = {name: {"inserted": 0, "updated": 0, "skipped": 0} for name in ("customers", "policies", "claims", "claim_documents", "claim_history")}
    pool = await get_pool()
    async with pool.acquire() as connection, connection.transaction():
        for item in customers:
            key = item["customer_id"]
            existing = await connection.fetchrow("SELECT * FROM customers WHERE customer_id=$1", key)
            if existing and all(
                decrypt_text(existing[f"{field}_ciphertext"], f"customer:{key}:{field}") == str(item[field])
                for field in ("name", "city", "email", "phone", "pan", "aadhaar")
            ):
                counts["customers"]["skipped"] += 1
                continue
            await connection.execute("""INSERT INTO customers
                (customer_id,name_ciphertext,city_ciphertext,email_ciphertext,phone_ciphertext,pan_ciphertext,aadhaar_ciphertext)
                VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (customer_id) DO UPDATE SET
                name_ciphertext=EXCLUDED.name_ciphertext,city_ciphertext=EXCLUDED.city_ciphertext,
                email_ciphertext=EXCLUDED.email_ciphertext,phone_ciphertext=EXCLUDED.phone_ciphertext,
                pan_ciphertext=EXCLUDED.pan_ciphertext, aadhaar_ciphertext=EXCLUDED.aadhaar_ciphertext,updated_at=now()""",
                key, *(encrypt_text(str(item[field]), f"customer:{key}:{field}") for field in ("name", "city", "email", "phone", "pan", "aadhaar")))
            counts["customers"]["updated" if existing else "inserted"] += 1

        for item in policies:
            key = item["policy_number"]
            existing = await connection.fetchrow("SELECT * FROM policies WHERE policy_number=$1", key)
            if existing and all((
                existing["customer_id"] == item["customer_id"], existing["product"] == item["product"],
                existing["inception_date"] == _date(item["inception_date"]), existing["expiry_date"] == _date(item["expiry_date"]),
                float(existing["sum_insured"]) == float(item["sum_insured"]),
                float(existing["deductible"]) == float(item["deductible"]), existing["currency"].strip() == item["currency"],
            )):
                counts["policies"]["skipped"] += 1
                continue
            await connection.execute("""INSERT INTO policies
                (policy_number,customer_id,product,inception_date,expiry_date,sum_insured,deductible,currency)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (policy_number) DO UPDATE SET
                customer_id=EXCLUDED.customer_id,product=EXCLUDED.product,inception_date=EXCLUDED.inception_date,
                expiry_date=EXCLUDED.expiry_date,sum_insured=EXCLUDED.sum_insured,deductible=EXCLUDED.deductible,
                currency=EXCLUDED.currency,updated_at=now()""", key, item["customer_id"], item["product"],
                _date(item["inception_date"]), _date(item["expiry_date"]), item["sum_insured"], item["deductible"], item["currency"])
            counts["policies"]["updated" if existing else "inserted"] += 1

        for item in claims:
            key = item["claim_id"]
            docs = item.get("documents_received", []) or []
            if isinstance(docs, str):
                docs = [docs]
            extra = {field: value for field, value in item.items() if field not in {
                "claim_id", "policy_number", "customer_id", "product", "claim_type", "incident_date",
                "reported_date", "status", "claimed_amount", "claimant_statement", "documents_received"}}
            existing = await connection.fetchrow("""SELECT c.*,
                ARRAY(SELECT d.document_type FROM claim_documents d WHERE d.claim_id=c.claim_id
                    AND d.document_status='received' ORDER BY d.document_type) AS documents_received
                FROM claims c WHERE c.claim_id=$1""", key)
            unchanged = existing is not None and all((
                existing["policy_number"] == item["policy_number"], existing["customer_id"] == item["customer_id"],
                existing["product"] == item["product"], existing["claim_type"] == item["claim_type"],
                existing["incident_date"] == _date(item["incident_date"]), existing["reported_date"] == _date(item["reported_date"]),
                existing["status"] == item["status"], float(existing["claimed_amount"]) == float(item["claimed_amount"]),
                decrypt_text(existing["claimant_statement_ciphertext"], f"claim:{key}:statement") == str(item.get("claimant_statement", "")),
                decrypt_json(existing["details_ciphertext"], f"claim:{key}:details") == extra,
            ))
            if unchanged:
                counts["claims"]["skipped"] += 1
            else:
                await connection.execute("""INSERT INTO claims
                    (claim_id,policy_number,customer_id,product,claim_type,incident_date,reported_date,status,
                     claimed_amount,claimant_statement_ciphertext,details_ciphertext)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) ON CONFLICT (claim_id) DO UPDATE SET
                    policy_number=EXCLUDED.policy_number,customer_id=EXCLUDED.customer_id,product=EXCLUDED.product,
                    claim_type=EXCLUDED.claim_type,incident_date=EXCLUDED.incident_date,reported_date=EXCLUDED.reported_date,
                    status=EXCLUDED.status,claimed_amount=EXCLUDED.claimed_amount,
                    claimant_statement_ciphertext=EXCLUDED.claimant_statement_ciphertext,
                    details_ciphertext=EXCLUDED.details_ciphertext,updated_at=now()""", key, item["policy_number"],
                    item["customer_id"], item["product"], item["claim_type"], _date(item["incident_date"]),
                    _date(item["reported_date"]), item["status"], item["claimed_amount"],
                    encrypt_text(str(item.get("claimant_statement", "")), f"claim:{key}:statement"), encrypt_json(extra, f"claim:{key}:details"))
                counts["claims"]["updated" if existing else "inserted"] += 1
            for document in docs:
                document = str(document)
                doc_status = await connection.fetchval("SELECT document_status FROM claim_documents WHERE claim_id=$1 AND document_type=$2", key, document)
                if doc_status == "received":
                    counts["claim_documents"]["skipped"] += 1
                    continue
                await connection.execute("""INSERT INTO claim_documents
                    (claim_document_id,claim_id,document_type,document_status,received_at)
                    VALUES (gen_random_uuid(),$1,$2,'received',now())
                    ON CONFLICT (claim_id,document_type) DO UPDATE SET document_status='received',received_at=now(),updated_at=now()""", key, document)
                counts["claim_documents"]["updated" if doc_status else "inserted"] += 1

        for item in history:
            key = item.get("id", f"{item['customer_id']}:{item['claim_id']}")
            existing = await connection.fetchrow("SELECT * FROM claim_history WHERE history_id=$1", key)
            if existing and all((
                existing["customer_id"] == item["customer_id"], existing["historical_claim_id"] == item["claim_id"],
                existing["claim_date"] == _date(item["date"]), existing["claim_type"] == item["type"],
                float(existing["amount"]) == float(item["amount"]), existing["status"] == item["status"],
            )):
                counts["claim_history"]["skipped"] += 1
                continue
            await connection.execute("""INSERT INTO claim_history
                (history_id,customer_id,historical_claim_id,claim_date,claim_type,amount,status)
                VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (history_id) DO UPDATE SET
                customer_id=EXCLUDED.customer_id,historical_claim_id=EXCLUDED.historical_claim_id,
                claim_date=EXCLUDED.claim_date,claim_type=EXCLUDED.claim_type,amount=EXCLUDED.amount,
                status=EXCLUDED.status,updated_at=now()""", key, item["customer_id"], item["claim_id"],
                _date(item["date"]), item["type"], item["amount"], item["status"])
            counts["claim_history"]["updated" if existing else "inserted"] += 1
    return counts


async def _main() -> None:
    load_dotenv()
    result = await seed_json(Path(os.getenv("DATA_DIR", "./data")))
    print(json.dumps(result, indent=2))
    await close_pool()


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()