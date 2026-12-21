import asyncio

import httpx
import pytest

from atlas.api.fetch import UpstreamPayloadError, fetch_endpoint
from atlas.ingest import IngestSettings
from atlas.ingest.sources import SourceLoadError, SourceRejection


def test_fetch_paginates_and_marks_non_object_items_as_rejected():
    async def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params["page"]
        if page == "1":
            return httpx.Response(
                200,
                json={"items": [{"id": 1}, "not-an-object"], "next_page": 2},
            )
        return httpx.Response(200, json={"items": [{"id": 2}], "next_page": None})

    async def fetch():
        async with httpx.AsyncClient(
            base_url="https://upstream.example",
            transport=httpx.MockTransport(handler),
        ) as client:
            return await fetch_endpoint(
                client,
                "/tickets",
                semaphore=asyncio.Semaphore(2),
                settings=IngestSettings(api_retries=0),
            )

    result = asyncio.run(fetch())
    assert result.rows[0] == {"id": 1}
    assert isinstance(result.rows[1], SourceRejection)
    assert result.rows[2] == {"id": 2}
    assert result.failed_page is None


def test_fetch_retries_transport_errors_without_holding_the_semaphore():
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary failure", request=request)
        return httpx.Response(200, json={"items": [], "next_page": None})

    async def fetch():
        async with httpx.AsyncClient(
            base_url="https://upstream.example",
            transport=httpx.MockTransport(handler),
        ) as client:
            return await fetch_endpoint(
                client,
                "/tickets",
                semaphore=asyncio.Semaphore(1),
                settings=IngestSettings(
                    api_retries=1,
                    retry_base_seconds=0,
                    retry_cap_seconds=0,
                ),
            )

    result = asyncio.run(fetch())
    assert result.retries == 1
    assert result.failed_page is None
    assert calls == 2


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(200, content=b"not-json"), "invalid JSON"),
        (httpx.Response(200, json={"wrong": []}), "must contain an 'items' list"),
        (
            httpx.Response(200, json={"items": [], "next_page": True}),
            "invalid next_page cursor",
        ),
        (
            httpx.Response(200, json={"items": [], "next_page": " "}),
            "blank next_page cursor",
        ),
    ],
)
def test_fetch_rejects_malformed_upstream_payload(response, error):
    async def handler(request: httpx.Request) -> httpx.Response:
        return response

    async def fetch():
        async with httpx.AsyncClient(
            base_url="https://upstream.example",
            transport=httpx.MockTransport(handler),
        ) as client:
            return await fetch_endpoint(
                client,
                "/tickets",
                semaphore=asyncio.Semaphore(1),
                settings=IngestSettings(api_retries=0),
            )

    with pytest.raises(UpstreamPayloadError, match=error):
        asyncio.run(fetch())


def test_fetch_rejects_repeated_pagination_cursors():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"items": [], "next_page": request.url.params["page"]},
        )

    async def fetch():
        async with httpx.AsyncClient(
            base_url="https://upstream.example",
            transport=httpx.MockTransport(handler),
        ) as client:
            return await fetch_endpoint(
                client,
                "/tickets",
                semaphore=asyncio.Semaphore(1),
                settings=IngestSettings(api_retries=0),
            )

    with pytest.raises(SourceLoadError, match="repeated pagination cursor"):
        asyncio.run(fetch())
