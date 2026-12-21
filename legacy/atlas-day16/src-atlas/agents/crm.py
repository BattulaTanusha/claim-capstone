"""Persistent local CRM adapter with idempotent ticket-note creation."""

import os
import sqlite3
from pathlib import Path
from typing import TypedDict

DEFAULT_CRM_DB_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "atlas_fake_crm.sqlite3"
)
CRM_DB_ENV = "ATLAS_FAKE_CRM_DB"


class CRMNote(TypedDict):
    id: int
    ticket_id: str
    content: str
    idempotency_key: str
    created_at: str


class FakeCRM:
    """SQLite-backed local CRM substitute used by Atlas and its tests."""

    def __init__(self, database: str | Path | None = None) -> None:
        configured = database or os.getenv(CRM_DB_ENV)
        self.database = Path(configured) if configured else DEFAULT_CRM_DB_PATH

    def _connect(self) -> sqlite3.Connection:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.database), timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS crm_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id TEXT NOT NULL,
                content TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT (
                    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                )
            )
            """
        )
        return connection

    @staticmethod
    def _as_note(row: sqlite3.Row) -> CRMNote:
        return {
            "id": int(row["id"]),
            "ticket_id": str(row["ticket_id"]),
            "content": str(row["content"]),
            "idempotency_key": str(row["idempotency_key"]),
            "created_at": str(row["created_at"]),
        }

    def create_note(
        self, ticket_id: str, content: str, idempotency_key: str
    ) -> CRMNote:
        if not ticket_id.strip():
            raise ValueError("ticket_id must not be blank")
        if not content.strip():
            raise ValueError("content must not be blank")
        if not idempotency_key.strip():
            raise ValueError("idempotency_key must not be blank")

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO crm_notes (ticket_id, content, idempotency_key)
                VALUES (?, ?, ?)
                ON CONFLICT(idempotency_key) DO NOTHING
                """,
                (ticket_id, content, idempotency_key),
            )
            row = connection.execute(
                "SELECT * FROM crm_notes WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row is None:
                raise RuntimeError("CRM note was not available after creation")
            return self._as_note(row)

    def get_notes(self, ticket_id: str) -> list[CRMNote]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM crm_notes WHERE ticket_id = ? ORDER BY id",
                (ticket_id,),
            ).fetchall()
            return [self._as_note(row) for row in rows]

    def get_note_count(self, ticket_id: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM crm_notes WHERE ticket_id = ?",
                (ticket_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("CRM note count query returned no result")
            return int(row["count"])
