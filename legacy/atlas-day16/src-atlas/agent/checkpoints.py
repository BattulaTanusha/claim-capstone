"""SQLite checkpointer lifecycle for durable agent threads."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

DEFAULT_CHECKPOINT_DB_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "agent_checkpoints.sqlite3"
)
CHECKPOINT_DB_ENV = "ATLAS_AGENT_CHECKPOINT_DB"


def checkpoint_db_path(path: str | Path | None = None) -> Path:
    configured = path or os.getenv(CHECKPOINT_DB_ENV)
    return Path(configured) if configured else DEFAULT_CHECKPOINT_DB_PATH


@asynccontextmanager
async def open_saver(
    path: str | Path | None = None,
) -> AsyncIterator[AsyncSqliteSaver]:
    database = checkpoint_db_path(path)
    database.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(database)) as saver:
        await saver.setup()
        yield saver