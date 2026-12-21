import json

from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.ingest import IngestSettings
from atlas.llm.contracts import LLMReply
from atlas.llm.settings import LLMSettings
from atlas.rag.chunk import Chunk
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit


class FakeStore:
    def __init__(self, score=0.8):
        self.score = score
        self.filters = None
        self.last_question = None

    def search(self, question, *, filters=None):
        self.last_question = question
        self.filters = filters
        return [
            Hit(
                Chunk(
                    "kb:1:0",
                    "VPN > Setup\nUse the client.",
                    {"doc_id": "kb:1", "title": "VPN > Setup"},
                ),
                self.score,
            )
        ]

    def search_v2(
        self,
        question,
        *,
        k=4,
        candidates=20,
        filters=None,
        rerank_enabled=True,
        reranker_model="cross-encoder/ms-marco-MiniLM-L-6-v2",
    ):
        return self.search(question, filters=filters)[:k]


class FakeLLM:
    model = "fake"

    def __init__(self, answer, rewritten_query="VPN setup"):
        self.answer = answer
        self.rewritten_query = rewritten_query
        self.calls = 0

    async def complete(self, messages, *, schema, max_tokens, temperature):
        self.calls += 1
        if schema.__name__ == "RewrittenQuery":
            return LLMReply(
                json.dumps({"query": self.rewritten_query}), "fake", 10, 5, "stop", 1
            )
        return LLMReply(json.dumps(self.answer), "fake", 10, 10, "stop", 1)


def client_for(llm, store):
    return TestClient(
        create_app(
            IngestSettings(),
            llm_client=llm,
            llm_settings=LLMSettings(model="fake"),
            bearer_token="test-token",
            rag_store=store,
            rag_settings=RAGSettings(version="v1"),
        )
    )


def test_ask_auth_citations_and_filters():
    llm = FakeLLM({"text": "Use the client [1].", "found": True})
    store = FakeStore()
    with client_for(llm, store) as client:
        assert client.post("/ask", json={"question": "VPN setup"}).status_code == 401
        response = client.post(
            "/ask",
            headers={"Authorization": "Bearer test-token"},
            json={"question": "VPN setup", "owner": "it-ops"},
        )
    assert response.status_code == 200
    assert response.json()["citations"][0]["doc_id"] == "kb:1"
    assert response.json()["prompt_id"].startswith("ask@v1#")
    assert store.filters == {"owner": "it-ops"}


def test_ask_refuses_low_scores_without_model_call():
    llm = FakeLLM({})
    with client_for(llm, FakeStore(0.1)) as client:
        response = client.post(
            "/ask",
            headers={"Authorization": "Bearer test-token"},
            json={"question": "Capital of Mars?"},
        )
    assert response.json()["found"] is False
    assert response.json()["citations"] == []
    assert llm.calls == 0


def test_ask_rejects_invented_citations():
    llm = FakeLLM({"text": "Use the client [9].", "found": True})
    with client_for(llm, FakeStore()) as client:
        response = client.post(
            "/ask",
            headers={"Authorization": "Bearer test-token"},
            json={"question": "VPN setup"},
        )
    assert response.json()["found"] is False
    assert response.json()["citations"] == []


def test_v2_rewrites_follow_up_before_searching():
    llm = FakeLLM(
        {"text": "Use the client [1].", "found": True},
        rewritten_query="How do I install VPN on macOS?",
    )
    store = FakeStore()
    with TestClient(
        create_app(
            IngestSettings(),
            llm_client=llm,
            llm_settings=LLMSettings(model="fake"),
            bearer_token="test-token",
            rag_store=store,
            rag_settings=RAGSettings(version="v2"),
        )
    ) as client:
        response = client.post(
            "/ask",
            headers={"Authorization": "Bearer test-token"},
            json={
                "question": "and on macOS?",
                "history": [
                    {"role": "user", "content": "How do I install VPN?"},
                    {"role": "assistant", "content": "Use Software Center [1]."},
                ],
            },
        )
    assert response.status_code == 200
    assert store.last_question == "How do I install VPN on macOS?"
    assert llm.calls == 2
