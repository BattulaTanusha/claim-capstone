"""Persistent, user-scoped conversation history for LCEL chains."""

import asyncio
import hashlib
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from uuid import UUID, uuid4

from langchain_core.runnables import Runnable

from atlas.rag.store import SearchFilters

DEFAULT_HISTORY_DB_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "conversation_history.sqlite3"
)


class InvalidSessionId(ValueError):
    """The supplied session ID is not a valid server-created UUID."""


class SessionNotFound(LookupError):
    """The session does not exist or is not owned by the requesting user."""


def user_id_from_bearer_token(token: str) -> str:
    """Return a stable pseudonymous ID for a bearer token already authenticated."""
    if not isinstance(token, str) or not token:
        raise ValueError("An authenticated bearer token is required")
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return f"bearer-sha256:{digest}"


class SessionHistoryStore:
    """SQLite-backed sessions; callers must supply the authenticated user ID."""

    def __init__(self, path: str | Path | None = None) -> None:
        configured_path = path or os.getenv("ATLAS_CONVERSATION_DB")
        self.path = (
            Path(configured_path) if configured_path else DEFAULT_HISTORY_DB_PATH
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    message_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(session_id)
                        ON DELETE CASCADE
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS conversation_messages_session_order
                ON conversation_messages (session_id, message_id)
                """
            )

    def create_session(self, user_id: str) -> str:
        _validate_user_id(user_id)
        session_id = str(uuid4())
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO sessions (session_id, user_id, created_at) VALUES (?, ?, ?)",
                (session_id, user_id, _now()),
            )
        return session_id

    def load_history(self, user_id: str, session_id: str) -> list[dict[str, str]]:
        _validate_user_id(user_id)
        normalized_session_id = _validate_session_id(session_id)
        with self._connection() as connection:
            owner = connection.execute(
                "SELECT 1 FROM sessions WHERE session_id = ? AND user_id = ?",
                (normalized_session_id, user_id),
            ).fetchone()
            if owner is None:
                raise SessionNotFound("Session was not found")
            rows = connection.execute(
                """
                SELECT role, content FROM conversation_messages
                WHERE session_id = ? ORDER BY message_id
                """,
                (normalized_session_id,),
            ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in rows]

    def append_turn(
        self,
        user_id: str,
        session_id: str,
        human_message: str,
        assistant_message: str,
    ) -> None:
        _validate_user_id(user_id)
        normalized_session_id = _validate_session_id(session_id)
        if not human_message.strip() or not assistant_message.strip():
            raise ValueError("Conversation messages must not be empty")
        with self._connection() as connection:
            owner = connection.execute(
                "SELECT 1 FROM sessions WHERE session_id = ? AND user_id = ?",
                (normalized_session_id, user_id),
            ).fetchone()
            if owner is None:
                raise SessionNotFound("Session was not found")
            timestamp = _now()
            connection.executemany(
                """
                INSERT INTO conversation_messages
                    (session_id, role, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (normalized_session_id, "user", human_message, timestamp),
                    (normalized_session_id, "assistant", assistant_message, timestamp),
                ],
            )


@dataclass(frozen=True, slots=True)
class HistorySettings:
    token_budget: int = 1500

    def __post_init__(self) -> None:
        if self.token_budget < 1:
            raise ValueError("Conversation history token budget must be positive")

    @classmethod
    def from_env(cls) -> "HistorySettings":
        return cls(token_budget=int(os.getenv("ATLAS_HISTORY_TOKEN_BUDGET", "1500")))


def trim_history(
    history: list[dict[str, str]], token_budget: int = 1500
) -> list[dict[str, str]]:
    """Keep the newest complete messages that fit the approximate token budget."""
    if token_budget < 1:
        raise ValueError("Conversation history token budget must be positive")
    kept: list[dict[str, str]] = []
    tokens = 0
    for message in reversed(history):
        role = message.get("role")
        content = message.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str):
            raise ValueError("Conversation history contains an invalid message")
        cost = _message_tokens(role, content)
        if tokens + cost <= token_budget:
            kept.append(message)
            tokens += cost
            continue
        if not kept:
            available_chars = max(0, (token_budget - 4) * 4)
            if available_chars:
                kept.append({"role": role, "content": content[-available_chars:]})
        break
    return list(reversed(kept))


def history_token_count(history: list[dict[str, str]]) -> int:
    return sum(_message_tokens(item["role"], item["content"]) for item in history)


async def invoke_session_chain(
    chain: Runnable[dict[str, object], dict[str, object]],
    store: SessionHistoryStore,
    *,
    user_id: str,
    session_id: str,
    message: str,
    settings: HistorySettings | None = None,
    filters: SearchFilters | None = None,
) -> dict[str, object]:
    """Load trimmed history, invoke the chain, and persist only a valid result."""
    inputs = await load_session_inputs(
        store,
        user_id=user_id,
        session_id=session_id,
        message=message,
        settings=settings,
        filters=filters,
    )
    result = await chain.ainvoke(inputs)
    await persist_session_result(
        store,
        user_id=user_id,
        session_id=session_id,
        message=message,
        result=result,
    )
    return result


async def load_session_inputs(
    store: SessionHistoryStore,
    *,
    user_id: str,
    session_id: str,
    message: str,
    settings: HistorySettings | None = None,
    filters: SearchFilters | None = None,
) -> dict[str, object]:
    """Load a session's owned, trimmed history and construct chain inputs."""
    _validate_user_id(user_id)
    if not isinstance(message, str) or not message.strip():
        raise ValueError("A non-empty user message is required")
    configured = settings or HistorySettings.from_env()
    history = await asyncio.to_thread(store.load_history, user_id, session_id)
    inputs: dict[str, object] = {
        "question": message,
        "history": trim_history(history, configured.token_budget),
    }
    if filters is not None:
        inputs["filters"] = filters
    return inputs


async def persist_session_result(
    store: SessionHistoryStore,
    *,
    user_id: str,
    session_id: str,
    message: str,
    result: dict[str, object],
) -> None:
    """Persist a user/assistant turn only after a validated chain result exists."""
    answer = result.get("answer")
    if not isinstance(answer, str) or not result.get("validated_answer"):
        raise TypeError("RAG chain did not return a validated answer")
    await asyncio.to_thread(
        store.append_turn,
        user_id,
        session_id,
        message,
        answer,
    )


def _validate_session_id(session_id: str) -> str:
    if not isinstance(session_id, str):
        raise InvalidSessionId("A session ID is required")
    try:
        parsed = UUID(session_id)
    except ValueError as exc:
        raise InvalidSessionId("Session ID must be a server-created UUID") from exc
    if str(parsed) != session_id.casefold():
        raise InvalidSessionId("Session ID must be a server-created UUID")
    return str(parsed)


def _validate_user_id(user_id: str) -> None:
    if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 256:
        raise ValueError("A valid authenticated user ID is required")


def _message_tokens(role: str, content: str) -> int:
    return 4 + ceil(len(content.encode("utf-8")) / 4)


def _now() -> str:
    return datetime.now(UTC).isoformat()


__all__ = [
    "DEFAULT_HISTORY_DB_PATH",
    "HistorySettings",
    "InvalidSessionId",
    "SessionHistoryStore",
    "SessionNotFound",
    "history_token_count",
    "invoke_session_chain",
    "load_session_inputs",
    "persist_session_result",
    "trim_history",
    "user_id_from_bearer_token",
]
