import importlib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.ingest import IngestSettings
from atlas.rag.settings import RAGSettings


def test_owner_scopes_load_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ATLAS_RAG_TOKEN_OWNER_SCOPES",
        '{"ops-token":["it-ops"]}',
    )

    settings = RAGSettings.from_env()

    assert settings.owners_for_token("ops-token") == ("it-ops",)


def test_scoped_token_cannot_request_another_owner() -> None:
    app = create_app(
        IngestSettings(),
        rag_settings=RAGSettings(
            token_owner_scopes=(("ops-token", ("it-ops",)),),
        ),
    )

    with TestClient(app) as client:
        response = client.post(
            "/ask",
            json={"question": "Show me finance tickets", "owner": "finance"},
            headers={"Authorization": "Bearer ops-token"},
        )

    assert response.status_code == 403


def test_scoped_token_may_search_only_its_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_filters: list[dict[str, str | list[str]]] = []

    async def fake_ask(
        *args: object, **kwargs: object
    ) -> tuple[object, list[object], None]:
        captured_filters.append(kwargs["filters"])
        return SimpleNamespace(text="No matching records.", found=False), [], None

    ask_module = importlib.import_module("atlas.api.routes.ask")
    monkeypatch.setattr(ask_module, "ask", fake_ask)
    app = create_app(
        IngestSettings(),
        llm_client=object(),
        rag_settings=RAGSettings(
            token_owner_scopes=(("ops-token", ("it-ops",)),),
        ),
    )

    with TestClient(app) as client:
        response = client.post(
            "/ask",
            json={"question": "Show me IT tickets", "owner": "it-ops"},
            headers={"Authorization": "Bearer ops-token"},
        )

    assert response.status_code == 200
    assert captured_filters == [{"owner": "it-ops"}]


def test_category_filter_does_not_replace_scoped_owner_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_filters: list[dict[str, str | list[str]]] = []

    async def fake_ask(
        *args: object, **kwargs: object
    ) -> tuple[object, list[object], None]:
        captured_filters.append(kwargs["filters"])
        return SimpleNamespace(text="No matching records.", found=False), [], None

    ask_module = importlib.import_module("atlas.api.routes.ask")
    monkeypatch.setattr(ask_module, "ask", fake_ask)
    app = create_app(
        IngestSettings(),
        llm_client=object(),
        rag_settings=RAGSettings(
            token_owner_scopes=(("ops-token", ("it-ops",)),),
        ),
    )

    with TestClient(app) as client:
        response = client.post(
            "/ask",
            json={"question": "Show me finance tickets", "category": "finance"},
            headers={"Authorization": "Bearer ops-token"},
        )

    assert response.status_code == 200
    assert captured_filters == [{"category": "finance", "owner": ["it-ops"]}]
