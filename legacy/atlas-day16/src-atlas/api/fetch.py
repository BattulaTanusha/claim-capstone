"""Asynchronous, bounded, retrying reads from configured REST endpoints."""

import asyncio
import random
from collections.abc import Mapping
from dataclasses import dataclass

import httpx

from atlas.ingest.settings import IngestSettings
from atlas.ingest.sources import (
    RETRYABLE_STATUS_CODES,
    RestSource,
    SourceLoadError,
    SourceRejection,
)


class UpstreamPayloadError(ValueError):
    """The upstream returned a response that does not match its contract."""


@dataclass(frozen=True, slots=True)
class EndpointResult:
    rows: list[Mapping[str, object] | SourceRejection]
    failed_page: int | str | None
    retries: int


async def fetch_endpoint(
    client: httpx.AsyncClient,
    endpoint: str,
    *,
    semaphore: asyncio.Semaphore,
    settings: IngestSettings,
) -> EndpointResult:
    """Fetch all pages for one endpoint, limiting only active network calls."""
    rows: list[Mapping[str, object] | SourceRejection] = []
    failed_page: int | str | None = None
    retry_count = 0
    page: int | str | None = 1
    visited: set[int | str] = set()

    while page is not None:
        if page in visited:
            raise SourceLoadError(f"REST API repeated pagination cursor: {page}")
        visited.add(page)
        response: httpx.Response | None = None

        for attempt in range(settings.api_retries + 1):
            try:
                async with semaphore:
                    response = await client.get(endpoint, params={"page": page})
            except httpx.TransportError:
                response = None

            if response is not None and response.status_code not in RETRYABLE_STATUS_CODES:
                response.raise_for_status()
                break

            if attempt == settings.api_retries:
                failed_page = page
                break

            retry_count += 1
            retry_after = RestSource._retry_after(response, settings.retry_cap_seconds)
            if retry_after is None:
                ceiling = min(
                    settings.retry_cap_seconds,
                    settings.retry_base_seconds * (2**attempt),
                )
                retry_after = random.uniform(0, ceiling)
            await asyncio.sleep(retry_after)

        if failed_page is not None:
            break
        if response is None:
            raise SourceLoadError("REST request completed without a response")

        try:
            body = response.json()
        except ValueError as exc:
            raise UpstreamPayloadError(
                f"REST page {page} returned invalid JSON"
            ) from exc
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            raise UpstreamPayloadError(
                f"REST page {page} must contain an 'items' list"
            )
        next_page = body.get("next_page")
        if next_page is not None and (
            isinstance(next_page, bool) or not isinstance(next_page, (int, str))
        ):
            raise UpstreamPayloadError(
                f"REST page {page} has an invalid next_page cursor"
            )
        if isinstance(next_page, str) and not next_page.strip():
            raise UpstreamPayloadError(
                f"REST page {page} has a blank next_page cursor"
            )
        for item in body["items"]:
            if isinstance(item, Mapping):
                rows.append(item)
            else:
                rows.append(SourceRejection("api", None, "API item must be a JSON object"))
        page = next_page

    return EndpointResult(rows, failed_page, retry_count)
