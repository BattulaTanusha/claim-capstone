"""Small OpenAI-compatible JSON completion client."""
from __future__ import annotations

import json
import os
from typing import Any, TypeVar

import httpx
from langsmith import traceable
from pydantic import BaseModel, ValidationError

from claimsense.observability import langsmith_tracing_enabled

Model = TypeVar("Model", bound=BaseModel)


def _trace_llm_inputs(inputs: dict) -> dict:
    messages = inputs.get("messages", [])
    safe_messages = [
        {"role": message.get("role", "unknown"), "content": "[REDACTED]"}
        for message in messages
        if isinstance(message, dict)
    ]
    return {
        "model": os.getenv("LLM_MODEL", "gpt-4o-mini"),
        "response_schema": getattr(inputs.get("response_model"), "__name__", "structured"),
        "messages": safe_messages,
        "message_count": len(safe_messages),
        "input_characters": sum(len(str(message.get("content", ""))) for message in messages if isinstance(message, dict)),
    }


def _trace_llm_outputs(output: Any) -> dict:
    parsed, usage = output
    usage_metadata = {
        key: usage[key]
        for key in ("input_tokens", "output_tokens", "total_tokens")
        if key in usage
    }
    if "cost_usd" in usage:
        usage_metadata["total_cost"] = float(usage["cost_usd"])
    outputs = {
        "messages": [{"role": "assistant", "content": "[REDACTED]"}],
        "response_schema": type(parsed).__name__,
    }
    if usage_metadata:
        outputs["usage_metadata"] = usage_metadata
    return outputs


_MODEL_PROVIDER = "openai" if not os.getenv("LLM_BASE_URL") else "openai_compatible"


@traceable(
    name="structured_completion",
    run_type="llm",
    metadata={
        "ls_provider": _MODEL_PROVIDER,
        "ls_model_name": os.getenv("LLM_MODEL", "gpt-4o-mini"),
    },
    process_inputs=_trace_llm_inputs,
    process_outputs=_trace_llm_outputs,
)
async def _traced_structured_completion(
    response_model: type[Model], messages: list[dict[str, str]]
) -> tuple[Model, dict[str, int | float]]:
    return await _structured_completion_impl(response_model, messages)


async def structured_completion(
    response_model: type[Model], messages: list[dict[str, str]]
) -> tuple[Model, dict[str, int | float]]:
    if langsmith_tracing_enabled():
        return await _traced_structured_completion(response_model, messages)
    return await _structured_completion_impl(response_model, messages)


async def _structured_completion_impl(
    response_model: type[Model], messages: list[dict[str, str]]
) -> tuple[Model, dict[str, int | float]]:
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
    provider_usage = payload.get("usage")
    usage: dict[str, int | float] = {}
    if isinstance(provider_usage, dict):
        for provider_key, usage_key in (
            ("prompt_tokens", "input_tokens"),
            ("completion_tokens", "output_tokens"),
            ("total_tokens", "total_tokens"),
        ):
            token_count = provider_usage.get(provider_key)
            if isinstance(token_count, int) and not isinstance(token_count, bool) and token_count >= 0:
                usage[usage_key] = token_count
        reported_cost = provider_usage.get("cost_usd")
        if isinstance(reported_cost, (int, float)) and not isinstance(reported_cost, bool):
            usage["cost_usd"] = float(reported_cost)
    return parsed, usage