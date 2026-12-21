import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.api.schemas import IngestRequest
from atlas.ingest import IngestSettings


def test_ingest_and_documents_are_validated_and_bounded():
    active = 0
    peak_active = 0
    calls: dict[str, int] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        try:
            assert request.headers["Authorization"] == "Bearer test-token"
            await asyncio.sleep(0.01)
            path = request.url.path
            calls[path] = calls.get(path, 0) + 1
            if path == "/tickets/a" and calls[path] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            ticket_id = 1 if path == "/tickets/a" else 2
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": ticket_id,
                            "title": f"Ticket {ticket_id}",
                            "priority": "high",
                        }
                    ],
                    "next_page": None,
                },
            )
        finally:
            active -= 1

    settings = IngestSettings(
        api_base_url="https://upstream.example",
        api_token="test-token",
        api_retries=1,
        max_concurrency=1,
    )
    app = create_app(settings, transport=httpx.MockTransport(handler))

    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        response = client.post(
            "/ingest",
            json={"endpoints": ["/tickets/a", "/tickets/b"]},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["records_stored"] == 2
        assert body["retries"] == 1
        assert body["complete"] is True
        assert body["quality_gate_passed"] is True
        assert peak_active == 1

        documents = client.get("/documents", params={"limit": 1})
        assert documents.status_code == 200
        assert documents.json()["total"] == 2
        assert documents.json()["items"][0]["kind"] == "ticket"

        schema = client.get("/openapi.json").json()
        assert "/health" in schema["paths"]
        assert "/ingest" in schema["paths"]
        assert "/documents" in schema["paths"]
        assert schema["paths"]["/ingest"]["post"]["requestBody"]


def test_concurrency_limit_is_shared_between_requests():
    active = 0
    peak_active = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        try:
            await asyncio.sleep(0.01)
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": int(request.url.params["page"]),
                            "title": "Shared request cap",
                            "priority": "medium",
                        }
                    ],
                    "next_page": None,
                },
            )
        finally:
            active -= 1

    app = create_app(
        IngestSettings(
            api_base_url="https://upstream.example",
            max_concurrency=1,
        ),
        transport=httpx.MockTransport(handler),
    )

    async def send_requests() -> list[httpx.Response]:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://atlas.test",
            ) as client:
                return await asyncio.gather(
                    client.post("/ingest", json={}),
                    client.post("/ingest", json={}),
                )

    responses = asyncio.run(send_requests())
    assert [response.status_code for response in responses] == [200, 200]
    assert peak_active == 1


def test_ingest_without_upstream_is_unavailable():
    with TestClient(create_app(IngestSettings())) as client:
        response = client.post("/ingest", json={})
    assert response.status_code == 503


def test_ingest_rejects_non_local_or_traversing_endpoint_paths():
    with pytest.raises(ValueError, match="absolute paths"):
        IngestRequest(endpoints=["https://other.example/tickets"])
    with pytest.raises(ValueError, match="absolute paths"):
        IngestRequest(endpoints=["/../admin"])


def test_invalid_request_and_pagination_are_validated():
    with TestClient(create_app(IngestSettings())) as client:
        invalid_body = client.post("/ingest", json={"endpoints": []})
        invalid_query = client.get("/documents?limit=0")
    assert invalid_body.status_code == 422
    assert invalid_query.status_code == 422


def test_cors_allows_local_vite_origins_and_rejects_unknown_origins():
    with TestClient(create_app(IngestSettings())) as client:
        preflight = client.options(
            "/ingest",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        disallowed = client.get(
            "/documents",
            headers={"Origin": "https://untrusted.example"},
        )

    assert preflight.status_code == 200
    assert (
        preflight.headers["access-control-allow-origin"]
        == "http://localhost:5173"
    )
    assert "POST" in preflight.headers["access-control-allow-methods"]
    assert "content-type" in preflight.headers[
        "access-control-allow-headers"
    ].lower()
    assert "access-control-allow-origin" not in disallowed.headers


def test_quality_gate_failure_does_not_store_records():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "items": [{"id": "invalid", "title": "Bad ticket", "priority": "high"}],
                "next_page": None,
            },
        )

    settings = IngestSettings(api_base_url="https://upstream.example")
    with TestClient(
        create_app(settings, transport=httpx.MockTransport(handler))
    ) as client:
        response = client.post("/ingest", json={})
        documents = client.get("/documents")

    assert response.status_code == 409
    assert response.json()["quality_gate_passed"] is False
    assert response.json()["records_stored"] == 0
    assert documents.json()["total"] == 0


def test_non_retryable_upstream_error_is_reported_as_bad_gateway():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400)

    settings = IngestSettings(api_base_url="https://upstream.example")
    with TestClient(
        create_app(settings, transport=httpx.MockTransport(handler))
    ) as client:
        response = client.post("/ingest", json={})
    assert response.status_code == 502


def test_exhausted_upstream_retries_return_incomplete_result():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    settings = IngestSettings(
        api_base_url="https://upstream.example",
        api_retries=0,
    )
    with TestClient(
        create_app(settings, transport=httpx.MockTransport(handler))
    ) as client:
        response = client.post("/ingest", json={})

    assert response.status_code == 200
    assert response.json()["complete"] is False
    assert response.json()["failed_pages"] == {"api": "endpoint 1, page 1"}
