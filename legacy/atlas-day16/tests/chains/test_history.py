import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tracers.context import collect_runs

from atlas.chains.history import (
    HistorySettings,
    InvalidSessionId,
    SessionHistoryStore,
    SessionNotFound,
    history_token_count,
    invoke_session_chain,
    trim_history,
    user_id_from_bearer_token,
)
from atlas.chains.models import ChatModels
from atlas.chains.rag import build_rag_chain
from atlas.llm.contracts import LLMReply
from atlas.llm.settings import LLMSettings
from atlas.rag.ask import Answer, needs_query_rewrite
from atlas.rag.chunk import Chunk
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit


class FakeStore:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.hit = Hit(
            Chunk(
                "kb:1:0", "VPN error 619 settings.", {"doc_id": "kb:1", "title": "VPN"}
            ),
            0.8,
        )

    def search_v2(
        self,
        question: str,
        *,
        k=4,
        candidates=20,
        filters=None,
        rerank_enabled=True,
        reranker_model="cross-encoder/ms-marco-MiniLM-L-6-v2",
    ):
        self.queries.append(question)
        return [self.hit][:k]


class RewriteLLM:
    model = "fake"

    def __init__(self) -> None:
        self.calls: list[list[dict[str, str]]] = []

    async def complete(
        self,
        messages,
        *,
        schema,
        max_tokens: int,
        temperature: float,
    ) -> LLMReply:
        self.calls.append(list(messages))
        return LLMReply(
            json.dumps({"query": "VPN error 619 on macOS at home"}),
            self.model,
            10,
            5,
            "stop",
            1,
        )


def test_session_creation_and_persistent_history(tmp_path: Path) -> None:
    path = tmp_path / "conversations.sqlite3"
    first_store = SessionHistoryStore(path)
    session_id = first_store.create_session("user-a")

    assert str(UUID(session_id)) == session_id
    assert first_store.load_history("user-a", session_id) == []
    first_store.append_turn("user-a", session_id, "Question", "Answer")

    restarted_store = SessionHistoryStore(path)
    assert restarted_store.load_history("user-a", session_id) == [
        {"role": "user", "content": "Question"},
        {"role": "assistant", "content": "Answer"},
    ]


def test_sessions_are_isolated_by_user_id(tmp_path: Path) -> None:
    store = SessionHistoryStore(tmp_path / "conversations.sqlite3")
    session_id = store.create_session("user-a")
    store.append_turn("user-a", session_id, "Private question", "Private answer")

    with pytest.raises(SessionNotFound):
        store.load_history("user-b", session_id)
    with pytest.raises(SessionNotFound):
        store.append_turn("user-b", session_id, "Intrusion", "No")


@pytest.mark.parametrize("session_id", ["", "not-a-uuid", None])
def test_missing_or_invalid_session_id_is_rejected(
    tmp_path: Path, session_id: Any
) -> None:
    store = SessionHistoryStore(tmp_path / "conversations.sqlite3")

    with pytest.raises(InvalidSessionId):
        store.load_history("user-a", session_id)

    with pytest.raises(SessionNotFound):
        store.load_history("user-a", str(uuid4()))


def test_history_trim_keeps_newest_messages_within_budget() -> None:
    history = [
        {"role": "user", "content": "old " * 80},
        {"role": "assistant", "content": "old response " * 50},
        {"role": "user", "content": "Recent VPN error 619 follow-up"},
        {"role": "assistant", "content": "Use UDP 500 and 4500 [1]."},
    ]

    trimmed = trim_history(history, token_budget=30)

    assert trimmed
    assert trimmed[-1] == history[-1]
    assert history_token_count(trimmed) <= 30
    assert all(item in history for item in trimmed)


def test_history_token_budget_is_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATLAS_HISTORY_TOKEN_BUDGET", "720")

    assert HistorySettings.from_env().token_budget == 720
    with pytest.raises(ValueError):
        HistorySettings(token_budget=0)


def test_credential_identity_is_stable_and_does_not_expose_token() -> None:
    token = "opaque-user-token"

    user_id = user_id_from_bearer_token(token)

    assert user_id == user_id_from_bearer_token(token)
    assert user_id != user_id_from_bearer_token("another-user-token")
    assert token not in user_id


def _nested_runs(run):
    yield run
    for child in run.child_runs or []:
        yield from _nested_runs(child)


def test_session_chain_saves_only_after_success(tmp_path: Path) -> None:
    store = SessionHistoryStore(tmp_path / "conversations.sqlite3")
    user_id = "user-a"
    session_id = store.create_session(user_id)
    captured: list[dict[str, object]] = []

    def valid_answer(inputs: dict[str, object]) -> dict[str, object]:
        captured.append(inputs)
        return {
            "answer": "VPN uses UDP 500 and 4500 [1].",
            "validated_answer": Answer(
                text="VPN uses UDP 500 and 4500 [1].",
                found=True,
            ),
        }

    chain = RunnableLambda(valid_answer, name="fake_answer")
    result = asyncio.run(
        invoke_session_chain(
            chain,
            store,
            user_id=user_id,
            session_id=session_id,
            message="Why error 619?",
        )
    )

    assert result["answer"] == "VPN uses UDP 500 and 4500 [1]."
    assert captured[0]["history"] == []
    assert store.load_history(user_id, session_id) == [
        {"role": "user", "content": "Why error 619?"},
        {"role": "assistant", "content": "VPN uses UDP 500 and 4500 [1]."},
    ]

    def failed_answer(_: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("model failed")

    with pytest.raises(RuntimeError, match="model failed"):
        asyncio.run(
            invoke_session_chain(
                RunnableLambda(failed_answer, name="fake_failure"),
                store,
                user_id=user_id,
                session_id=session_id,
                message="Do not save this",
            )
        )
    assert len(store.load_history(user_id, session_id)) == 2


def test_session_chain_trims_history_before_invocation(tmp_path: Path) -> None:
    store = SessionHistoryStore(tmp_path / "conversations.sqlite3")
    user_id = "user-a"
    session_id = store.create_session(user_id)
    store.append_turn(user_id, session_id, "Old context " * 80, "Old answer " * 60)
    store.append_turn(user_id, session_id, "Recent question", "Recent answer")
    captured: list[dict[str, object]] = []

    def valid_answer(inputs: dict[str, object]) -> dict[str, object]:
        captured.append(inputs)
        return {
            "answer": "Current answer [1].",
            "validated_answer": Answer(text="Current answer [1].", found=True),
        }

    asyncio.run(
        invoke_session_chain(
            RunnableLambda(valid_answer, name="fake_answer"),
            store,
            user_id=user_id,
            session_id=session_id,
            message="Current question",
            settings=HistorySettings(token_budget=12),
        )
    )

    passed_history = captured[0]["history"]
    assert isinstance(passed_history, list)
    assert history_token_count(passed_history) <= 12
    assert passed_history[-1] == {"role": "assistant", "content": "Recent answer"}
    assert all("Old context" not in message["content"] for message in passed_history)


def test_follow_up_uses_server_history_and_ack_does_not_rewrite(
    tmp_path: Path,
) -> None:
    async def run_conversation() -> tuple[
        SessionHistoryStore, str, str, FakeStore, RewriteLLM
    ]:
        sessions = SessionHistoryStore(tmp_path / "conversations.sqlite3")
        user_id = user_id_from_bearer_token("user-a-token")
        session_id = sessions.create_session(user_id)
        retriever = FakeStore()
        rewrite_llm = RewriteLLM()
        answer_model = GenericFakeChatModel(
            messages=iter(
                [
                    AIMessage(
                        content='{"text":"Allow UDP 500 and 4500 [1].","found":true}'
                    ),
                    AIMessage(
                        content='{"text":"On macOS, allow the VPN app [1].","found":true}'
                    ),
                    AIMessage(content='{"text":"You are welcome [1].","found":true}'),
                ]
            )
        )
        chain = build_rag_chain(
            ChatModels(answer=answer_model, rewrite=answer_model),
            rewrite_llm,
            retriever,
            LLMSettings(model="fake"),
            rag_settings=RAGSettings(version="v2"),
        )
        with collect_runs() as collector:
            for message in (
                "I get VPN error 619 at home.",
                "And on a Mac?",
                "Thanks!",
            ):
                await invoke_session_chain(
                    chain,
                    sessions,
                    user_id=user_id,
                    session_id=session_id,
                    message=message,
                )
        return sessions, user_id, session_id, retriever, rewrite_llm, collector

    sessions, user_id, session_id, retriever, rewrite_llm, collector = asyncio.run(
        run_conversation()
    )

    assert len(rewrite_llm.calls) == 1
    assert {
        (message["role"], message["content"]) for message in rewrite_llm.calls[0]
    } >= {
        ("user", "I get VPN error 619 at home."),
        ("assistant", "Allow UDP 500 and 4500 [1]."),
        ("user", "And on a Mac?"),
    }
    assert retriever.queries == [
        "I get VPN error 619 at home.",
        "VPN error 619 on macOS at home",
        "Thanks!",
    ]
    assert len(sessions.load_history(user_id, session_id)) == 6
    answer_runs = [
        run
        for root in collector.traced_runs
        for run in _nested_runs(root)
        if run.name == "generate_answer"
    ]
    assert len(answer_runs) == 3
    assert "I get VPN error 619 at home." in str(answer_runs[1].inputs)
    assert "Allow UDP 500 and 4500 [1]." in str(answer_runs[1].inputs)
    assert not needs_query_rewrite(
        "What does VPN error 619 mean?",
        [{"role": "user", "content": "Another topic"}],
    )
