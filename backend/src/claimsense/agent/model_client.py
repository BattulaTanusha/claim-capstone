"""Small OpenAI-compatible JSON completion client."""
from __future__ import annotations

import json
import os
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

Model = TypeVar("Model", bound=BaseModel)


async def structured_completion(
    response_model: type[Model], messages: list[dict[str, str]]
) -> tuple[Model, dict[str, int]]:
    api_key = os.getenv("OPENAI_API_KEY", "")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required for model assessment")

    base_url = (os.getenv("LLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    if base_url.endswith("/chat/completions"):
        endpoint = base_url
    elif base_url.endswith("/v1"):
        endpoint = f"{base_url}/chat/completions"
    else:
        endpoint = f"{base_url}/v1/chat/completions"
    output_limit = min(
        int(os.getenv("LLM_MAX_COMPLETION_TOKENS", "2048")),
        int(os.getenv("MAX_TOKENS_PER_CLAIM", "8000")),
    )
    if output_limit < 1:
        raise ValueError("Model completion token limits must be positive")

    async with httpx.AsyncClient(timeout=45) as client:
        response = await client.post(
            endpoint,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": os.getenv("LLM_MODEL", "gpt-4o-mini"),
                "messages": [
                    *messages,
                    {
                        "role": "system",
                        "content": "Return JSON matching this response schema: "
                        + json.dumps(response_model.model_json_schema()),
                    },
                ],
                "temperature": 0,
                "max_tokens": output_limit,
                "response_format": {"type": "json_object"},
            },
        )
    response.raise_for_status()
    payload = response.json()
    content = payload["choices"][0]["message"]["content"]
    try:
        parsed = response_model.model_validate(json.loads(content))
    except (KeyError, IndexError, TypeError, json.JSONDecodeError, ValidationError) as exc:
        raise RuntimeError("Model returned an invalid structured response") from exc
    usage = payload.get("usage") or {}
    return parsed, {
        "input_tokens": int(usage.get("prompt_tokens", 0) or 0),
        "output_tokens": int(usage.get("completion_tokens", 0) or 0),
    }