"""Client for OpenAI-compatible text embedding APIs."""
from __future__ import annotations

import os

import httpx


def configured_embedding_model() -> str:
    return os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")


async def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    base_url = (os.getenv("EMBEDDING_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    endpoint = base_url if base_url.endswith("/embeddings") else f"{base_url}/embeddings"
    api_key = os.getenv("EMBEDDING_API_KEY") or os.getenv("OPENAI_API_KEY")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: dict = {"model": configured_embedding_model(), "input": texts}
    dimensions = os.getenv("EMBEDDING_DIMENSIONS")
    if dimensions:
        payload["dimensions"] = int(dimensions)
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(endpoint, headers=headers, json=payload)
        response.raise_for_status()
    items = response.json().get("data", [])
    if len(items) != len(texts):
        raise ValueError("Embedding service returned a different number of vectors than inputs")
    items.sort(key=lambda item: item.get("index", 0))
    vectors = [item.get("embedding") for item in items]
    if any(not isinstance(vector, list) or not vector for vector in vectors):
        raise ValueError("Embedding service returned an empty or invalid vector")
    dimensions_seen = {len(vector) for vector in vectors}
    if len(dimensions_seen) != 1:
        raise ValueError("Embedding service returned inconsistent vector dimensions")
    if dimensions and dimensions_seen != {int(dimensions)}:
        raise ValueError("Embedding service vector dimension did not match EMBEDDING_DIMENSIONS")
    return [[float(value) for value in vector] for vector in vectors]