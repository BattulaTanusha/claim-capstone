"""Shared asynchronous PostgreSQL connection pool for application data."""
from __future__ import annotations

import os
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import asyncpg

_pool: asyncpg.Pool | None = None


def database_url() -> str:
    value = os.getenv("DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("DATABASE_URL is required for ClaimSense application data")
    value = value.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlsplit(value)
    if parsed.username is None:
        return value

    userinfo = quote(unquote(parsed.username), safe="")
    if parsed.password is not None:
        userinfo += ":" + quote(unquote(parsed.password), safe="")
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if parsed.port is not None:
        host += f":{parsed.port}"
    return urlunsplit((parsed.scheme, f"{userinfo}@{host}", parsed.path, parsed.query, parsed.fragment))


async def open_pool(url: str | None = None) -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(url or database_url(), min_size=1, max_size=10)
    return _pool


async def get_pool() -> asyncpg.Pool:
    return await open_pool()


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None