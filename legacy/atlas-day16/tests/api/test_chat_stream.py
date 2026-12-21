import json
import logging
from pathlib import Path
from time import sleep

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from atlas.api.app import create_app
from atlas.chains.history import SessionHistoryStore, user_id_from_bearer_token
from atlas.chains.models import ChatModels
from atlas.ingest import IngestSettings
from atlas.ingest.schemas import CorpusRecord
from atlas.llm.contracts import LLMReply
from atlas.llm.settings import LLMSettings
from atlas.prompts import prompt
from atlas.rag.chunk import Chunk
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit

TEST_BEARER_TOKEN = "test-team-token"


class FakeStore:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.filters: list[object] = []
        self.hit = Hit(
            Chunk(
                "kb:vpn:0",
                "VPN error 619 can be caused by blocked ports. [reference only]",
                {"doc_id": "kb:vpn", "title": "VPN troubleshooting", "owner": "it-ops"},
            ),
            0.9,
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
        self.filters.append(filters)
        if filters and filters.get("doc_id") != "kb:vpn":
            return []
        if filters and filters.get("owner") not in (None, "it-ops", ["it-ops"]):
            return []
        return [self.hit][:k]


class FakeLLM:
    model = "fake"

    def __init__(self) -> None:
        self.rewrite_messages: list[list[dict[str, str]]] = []

    async def complete(self, messages, *, schema, max_tokens, temperature):
        if schema.__name__ == "RewrittenQuery":
            self.rewrite_messages.append(list(messages))
            output = {"query": "VPN error 619 on Mac"}
        else:
            output = {"text": "Use the VPN profile [1].", "found": True}
        return LLMReply(
            json.dumps(output),
            "fake",
            10,
            5,
            "stop",
            1,
        )


class ExplodingStore:
    def search_v2(self, *args, **kwargs):
        raise RuntimeError("private index path")


class SlowStore(FakeStore):
    def search_v2(self, *args, **kwargs):
        sleep(0.15)
        return super().search_v2(*args, **kwargs)


def _models(*answers: dict[str, object]) -> ChatModels:
    return ChatModels(
        answer=GenericFakeChatModel(
            messages=iter(AIMessage(content=json.dumps(answer)) for answer in answers)
        ),
        rewrite=GenericFakeChatModel(messages=iter([])),
    )


def _app(
    tmp_path: Path,
    *,
    answers: tuple[dict[str, object], ...] = (
        {"text": "Use the VPN profile [1].", "found": True},
    ),
    store: object | None = None,
    rag_settings: RAGSettings | None = None,
    bearer_token: str = TEST_BEARER_TOKEN,
    timeout_seconds: float = 2,
):
    return create_app(
        IngestSettings(),
        llm_client=FakeLLM(),
        chat_models=_models(*answers),
        llm_settings=LLMSettings(model="fake", timeout_seconds=timeout_seconds),
        telemetry_path=tmp_path / "telemetry.jsonl",
        bearer_token=bearer_token,
        rag_store=store or FakeStore(),
        rag_settings=rag_settings,
        history_store=SessionHistoryStore(tmp_path / "conversations.sqlite3"),
    )


def _headers(token: str = TEST_BEARER_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_session(client: TestClient, token: str = TEST_BEARER_TOKEN) -> str:
    response = client.post("/chat/session", headers=_headers(token))
    assert response.status_code == 201
    return response.json()["session_id"]


def _events(text: str) -> list[tuple[str, dict[str, object]]]:
    parsed = []
    for frame in text.strip().split("\n\n"):
        lines = frame.splitlines()
        if (
            len(lines) >= 2
            and lines[0].startswith("event: ")
            and lines[1].startswith("data: ")
        ):
            parsed.append((lines[0][7:], json.loads(lines[1][6:])))
    return parsed


def test_chat_stream_emits_sources_answer_and_done_after_persistence(
    tmp_path: Path,
) -> None:
    store = FakeStore()
    app = _app(tmp_path, store=store)
    with TestClient(app) as client:
        session_id = _create_session(client)
        response = client.post(
            "/chat/stream",
            json={
                "message": "Why is VPN error 619 happening?",
                "session_id": session_id,
            },
            headers=_headers(),
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert (
        response.headers["x-atlas-prompt-id"]
        == prompt("ask", question="", context="")[1]
    )
    events = _events(response.text)
    names = [name for name, _ in events]
    assert names[0] == "status"
    assert names.index("sources") < names.index("token") < names.index("done")
    assert (
        "".join(
            cast_payload["text"] for name, cast_payload in events if name == "token"
        )
        == "Use the VPN profile [1]."
    )
    sources = next(payload["sources"] for name, payload in events if name == "sources")
    assert sources == [
        {
            "n": 1,
            "doc_id": "kb:vpn",
            "title": "VPN troubleshooting",
            "quote": "VPN error 619 can be caused by blocked ports. [reference only]",
        }
    ]
    assert events[-1][1]["citations"] == sources
    assert store.queries == ["Why is VPN error 619 happening?"]


def test_chat_stream_logs_safe_stage_timings(caplog, tmp_path: Path) -> None:
    caplog.set_level(logging.INFO, logger="atlas")
    app = _app(tmp_path)
    with TestClient(app) as client:
        session_id = _create_session(client)
        response = client.post(
            "/chat/stream",
            json={
                "message": "Why is VPN error 619 happening?",
                "session_id": session_id,
            },
            headers=_headers(),
        )

    assert response.status_code == 200
    for event in (
        "chat request received",
        "session history loaded",
        "retrieval chain started",
        "retrieval chain completed",
        "sources event emitted",
        "LLM generation started",
        "first answer token emitted",
        "done event emitted",
    ):
        assert event in caplog.text
    assert "Why is VPN error 619 happening?" not in caplog.text
    assert "Use the VPN profile [1]." not in caplog.text


def test_chat_stream_timeout_reports_retrieval_stage(caplog, tmp_path: Path) -> None:
    caplog.set_level(logging.INFO, logger="atlas")
    app = _app(tmp_path, store=SlowStore(), timeout_seconds=0.02)
    with TestClient(app) as client:
        session_id = _create_session(client)
        response = client.post(
            "/chat/stream",
            json={
                "message": "Why is VPN error 619 happening?",
                "session_id": session_id,
            },
            headers=_headers(),
        )

    events = _events(response.text)
    assert events[-1] == (
        "error",
        {"kind": "timeout", "message": "The model request timed out."},
    )
    assert "RAG chat stream timed out" in caplog.text
    assert "stage=retrieval" in caplog.text
    assert "Why is VPN error 619 happening?" not in caplog.text


def test_session_history_is_used_for_follow_up_and_rewrite_output_is_hidden(
    tmp_path: Path,
) -> None:
    store = FakeStore()
    app = _app(
        tmp_path,
        answers=(
            {"text": "Check the VPN gateway [1].", "found": True},
            {"text": "Use the VPN profile [1].", "found": True},
        ),
        store=store,
    )
    with TestClient(app) as client:
        session_id = _create_session(client)
        first = client.post(
            "/chat/stream",
            json={"message": "I get VPN error 619 at home.", "session_id": session_id},
            headers=_headers(),
        )
        second = client.post(
            "/chat/stream",
            json={"message": "And on a Mac?", "session_id": session_id},
            headers=_headers(),
        )

    assert first.status_code == second.status_code == 200
    tokens = [
        payload["text"] for name, payload in _events(second.text) if name == "token"
    ]
    assert "".join(tokens) == "Use the VPN profile [1]."
    assert "VPN error 619 on Mac" not in "".join(tokens)
    assert store.queries[-1] == "VPN error 619 on Mac"
    assert (
        len(
            app.state.history_store.load_history(
                user_id_from_bearer_token(TEST_BEARER_TOKEN), session_id
            )
        )
        == 4
    )


def test_stream_failure_and_invalid_citations_are_not_persisted(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        answers=({"text": "Unsupported claim [9].", "found": True},),
    )
    with TestClient(app) as client:
        session_id = _create_session(client)
        response = client.post(
            "/chat/stream",
            json={"message": "Give me a VPN answer", "session_id": session_id},
            headers=_headers(),
        )
        history = app.state.history_store.load_history(
            user_id_from_bearer_token(TEST_BEARER_TOKEN), session_id
        )

    events = _events(response.text)
    assert events[-1][0] == "error"
    assert "done" not in [name for name, _ in events]
    assert history == []


def test_generation_failure_does_not_save_history(tmp_path: Path) -> None:
    app = _app(tmp_path, answers=())
    with TestClient(app) as client:
        session_id = _create_session(client)
        response = client.post(
            "/chat/stream",
            json={"message": "Give me a VPN answer", "session_id": session_id},
            headers=_headers(),
        )
        history = app.state.history_store.load_history(
            user_id_from_bearer_token(TEST_BEARER_TOKEN), session_id
        )

    events = _events(response.text)
    assert events[-1][0] == "error"
    assert "done" not in [name for name, _ in events]
    assert history == []


def test_session_ownership_and_bearer_authorization(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        rag_settings=RAGSettings(
            token_owner_scopes=(("different-token", ("it-ops",)),)
        ),
    )
    with TestClient(app) as client:
        session_id = _create_session(client)
        unauthenticated = client.post(
            "/chat/stream",
            json={"message": "Ask about VPN access", "session_id": session_id},
        )
        other_user = client.post(
            "/chat/stream",
            json={"message": "Ask about VPN access", "session_id": session_id},
            headers=_headers("different-token"),
        )
        malformed = client.post(
            "/chat/stream",
            json={"message": "Ask about VPN access", "session_id": "not-a-uuid"},
            headers=_headers(),
        )
        missing_session = client.post(
            "/chat/stream",
            json={"message": "Ask about VPN access"},
            headers=_headers(),
        )

    assert unauthenticated.status_code == 401
    assert other_user.status_code == 404
    assert malformed.status_code == 422
    assert missing_session.status_code == 422


def test_owner_scope_applies_to_retrieval_and_document_access(tmp_path: Path) -> None:
    settings = RAGSettings(token_owner_scopes=(("owner-token", ("it-ops",)),))
    app = _app(tmp_path, rag_settings=settings, bearer_token="")
    with TestClient(app) as client:
        app.state.documents["ticket:42"] = CorpusRecord(
            id="ticket:42",
            source="csv",
            kind="ticket",
            title="VPN down",
            text="The VPN is down.",
            metadata={"owner": "finance"},
        )
        session_id = _create_session(client, "owner-token")
        denied = client.post(
            "/chat/stream",
            json={
                "message": "Ask about VPN",
                "session_id": session_id,
                "document_id": "ticket:42",
            },
            headers=_headers("owner-token"),
        )
        outside_owner = client.post(
            "/chat/stream",
            json={
                "message": "Ask about VPN",
                "session_id": session_id,
                "owner": "finance",
            },
            headers=_headers("owner-token"),
        )

    assert denied.status_code == 403
    assert outside_owner.status_code == 403


def test_retrieval_errors_are_not_exposed_in_sse(tmp_path: Path) -> None:
    app = _app(tmp_path, store=ExplodingStore())
    with TestClient(app) as client:
        session_id = _create_session(client)
        response = client.post(
            "/chat/stream",
            json={"message": "Ask about VPN access", "session_id": session_id},
            headers=_headers(),
        )

    assert response.status_code == 200
    assert "private index path" not in response.text
    assert "event: error" in response.text


def test_chat_session_requires_bearer_authentication(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        response = client.post("/chat/session")
    assert response.status_code == 401
