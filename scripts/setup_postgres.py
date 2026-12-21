"""Create the ClaimSense database and load application JSON into PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
import re
from getpass import getpass
from pathlib import Path
from urllib.parse import quote

import asyncpg
from claimsense.database import close_pool
from claimsense.retrieval.vector_store import ingest_policy_clauses
from claimsense.seed import seed_json
from dotenv import load_dotenv


async def setup(host: str, port: int, username: str, database: str, data_dir: Path) -> None:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database):
        raise ValueError("Database name must be a simple PostgreSQL identifier")
    load_dotenv("backend/.env")
    encryption_key = os.getenv("PII_ENCRYPTION_KEY", "")
    if len(encryption_key) < 32 or encryption_key.startswith("generate-"):
        raise RuntimeError("Set a stable PII_ENCRYPTION_KEY of at least 32 characters in backend/.env first")

    password = getpass(f"Password for PostgreSQL user {username}@{host}:{port}: ")
    admin = await asyncpg.connect(host=host, port=port, user=username, password=password, database="postgres")
    try:
        version = await admin.fetchval("SHOW server_version")
        if not str(version).startswith("18."):
            raise RuntimeError(f"Expected PostgreSQL 18; connected server reports {version}")
        exists = await admin.fetchval("SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname=$1)", database)
        if not exists:
            await admin.execute(f'CREATE DATABASE "{database}"')
            print(f"Created database: {database}")
        else:
            print(f"Database already exists; preserving it and applying idempotent schema/seed: {database}")
    finally:
        await admin.close()

    os.environ["DATABASE_URL"] = (
        f"postgresql://{quote(username, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{quote(database, safe='')}"
    )
    try:
        counts = await seed_json(data_dir)
        for entity, result in counts.items():
            print(f"{entity}: inserted={result['inserted']} updated={result['updated']} skipped={result['skipped']}")
        vectors = await ingest_policy_clauses(data_dir)
        print(f"policy_clause_embeddings: model={vectors['model']} inserted={vectors['inserted']} updated={vectors['updated']} skipped={vectors['skipped']} deleted={vectors['deleted']}")
    finally:
        await close_pool()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--user", default="postgres")
    parser.add_argument("--database", default="claimsense")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    asyncio.run(setup(args.host, args.port, args.user, args.database, args.data_dir))


if __name__ == "__main__":
    main()
