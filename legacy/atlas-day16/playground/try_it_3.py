import asyncio
import random

import httpx


class FetchPacer:
    """Standalone exercise for capped fetches, strict 429s, and retries."""

    def __init__(self, max_in_flight: int = 10, delay: float = 0.1) -> None:
        self.max_in_flight = max_in_flight
        self.delay = delay
        self.now = 0
        self.status_429_count = 0
        self.retry_count = 0

    async def handler(self, request: httpx.Request) -> httpx.Response:
        if self.now >= self.max_in_flight:
            self.status_429_count += 1
            return httpx.Response(429, request=request)

        self.now += 1
        try:
            await asyncio.sleep(self.delay)
            return httpx.Response(
                200,
                json={"path": request.url.path},
                request=request,
            )
        finally:
            self.now -= 1

    async def make_client(
        self, limit: int
    ) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(self.handler),
            limits=httpx.Limits(
                max_connections=limit,
                max_keepalive_connections=limit,
            ),
            base_url="https://mock.local",
        )

    async def aget(self, client: httpx.AsyncClient, path: str) -> httpx.Response:
        response = await client.get(path)
        response.raise_for_status()
        return response

    async def aget_with_retry(
        self,
        client: httpx.AsyncClient,
        path: str,
        tries: int = 8,
    ) -> httpx.Response:
        for attempt in range(tries):
            try:
                return await self.aget(client, path)
            except httpx.HTTPStatusError as error:
                if error.response.status_code != 429 or attempt == tries - 1:
                    raise

                self.retry_count += 1
                # Jittered backoff is intentionally outside the caller semaphore.
                await asyncio.sleep(0.15 + random.uniform(0.0, 0.20))

        raise RuntimeError("retry loop ended unexpectedly")

    async def fetch_many(
        self,
        client: httpx.AsyncClient,
        ids: list[int],
        limit: int,
    ) -> list[httpx.Response]:
        semaphore = asyncio.Semaphore(limit)

        async def one(item: int) -> httpx.Response:
            async with semaphore:
                return await self.aget(client, f"/items/{item}")

        return await asyncio.gather(*(one(item) for item in ids))

    async def fetch_many_retry(
        self,
        client: httpx.AsyncClient,
        ids: list[int],
        limit: int,
    ) -> list[httpx.Response]:
        semaphore = asyncio.Semaphore(limit)

        async def one(item: int) -> httpx.Response:
            path = f"/items/{item}"
            for attempt in range(8):
                try:
                    # Semaphore encloses only the request, not the backoff.
                    async with semaphore:
                        return await self.aget(client, path)
                except httpx.HTTPStatusError as error:
                    if (
                        error.response.status_code != 429
                        or attempt == 7
                    ):
                        raise

                    self.retry_count += 1
                    await asyncio.sleep(0.15 + random.uniform(0.0, 0.20))

            raise RuntimeError("retry loop ended unexpectedly")

        return await asyncio.gather(*(one(item) for item in ids))


async def main() -> None:
    for cap in (10, 20):
        fetcher = FetchPacer(max_in_flight=10)
        async with await fetcher.make_client(cap) as client:
            try:
                rows = await fetcher.fetch_many(
                    client,
                    list(range(100)),
                    limit=cap,
                )
                print(
                    f"cap {cap}: {len(rows)} items, "
                    f"{fetcher.status_429_count} x 429"
                )
            except httpx.HTTPStatusError as error:
                print(
                    f"cap {cap}: failed with {error.response.status_code} "
                    f"({fetcher.status_429_count} x 429 so far)"
                )

    fetcher = FetchPacer(max_in_flight=10)
    async with await fetcher.make_client(20) as client:
        rows = await fetcher.fetch_many_retry(
            client,
            list(range(100)),
            limit=20,
        )
    print(
        f"cap 20 + retry: {len(rows)} items, "
        f"{fetcher.status_429_count} x 429, "
        f"{fetcher.retry_count} retries"
    )


if __name__ == "__main__":
    asyncio.run(main())
