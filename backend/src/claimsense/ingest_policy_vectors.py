"""Create/update policy clause embeddings in PostgreSQL with pgvector."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from dotenv import load_dotenv

from claimsense.database import close_pool
from claimsense.retrieval.vector_store import ingest_policy_clauses


async def _run() -> None:
    load_dotenv("backend/.env")
    result = await ingest_policy_clauses(Path(os.getenv("DATA_DIR", "data")))
    print(json.dumps(result, indent=2))


def main() -> None:
    try:
        asyncio.run(_run())
    finally:
        asyncio.run(close_pool())


if __name__ == "__main__":
    main()
