import asyncio
import json

import httpx
import pytest
from openai import AsyncOpenAI

from atlas.llm.contracts import LLMReply
from atlas.llm.provider import OpenAICompatible
from atlas.llm.schemas import TicketSummary


def _completion(
    *,
    choices: list[dict[str, object]],
    usage: dict[str, int] | None = None,
) -> dict[str, object]:
    result: dict[str, object] = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4o-mini",
        "choices": choices,
    }
    if usage is not None:
        result["usage"] = usage
    return result


def test_openai_compatible_adapter_sends_schema_and_normalizes_reply() -> None:
    observed: dict[str, object] = {}
    summary = {
        "severity": "medium",
        "category": "network",
        "entities": [],
        "summary": "The VPN connection is degraded.",
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        observed.update(json.loads(request.content))
        return httpx.Response(
            200,
            json=_completion(
                choices=[
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(summary),
                            "refusal": None,
                        },
                        "finish_reason": "stop",
                    }
                ],
                usage={
                    "prompt_tokens": 44,
                    "completion_tokens": 18,
                    "total_tokens": 62,
                },
            ),
        )

    async def run() -> LLMReply:
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        sdk = AsyncOpenAI(
            api_key="test-key",
            base_url="https://mock.example/v1",
            http_client=http_client,
            max_retries=0,
        )
        adapter = OpenAICompatible(sdk, "gpt-4o-mini")
        try:
            return await adapter.complete(
                [{"role": "user", "content": "Summarize this ticket"}],
                schema=TicketSummary,
                max_tokens=200,
                temperature=0,
            )
        finally:
            await adapter.aclose()

    reply = asyncio.run(run())

    assert reply.text == json.dumps(summary)
    assert reply.model == "gpt-4o-mini"
    assert reply.input_tokens == 44
    assert reply.output_tokens == 18
    assert observed["temperature"] == 0
    assert observed["max_tokens"] == 200
    format_spec = observed["response_format"]
    assert isinstance(format_spec, dict)
    assert format_spec["type"] == "json_schema"
    schema_spec = format_spec["json_schema"]
    assert isinstance(schema_spec, dict)
    assert schema_spec["strict"] is True


def test_openai_compatible_stream_yields_incremental_text() -> None:
    observed: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed.update(json.loads(request.content))
        chunks = [
            {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": "The VPN"},
                        "finish_reason": None,
                    }
                ],
            },
            {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": " is disconnecting."},
                        "finish_reason": None,
                    }
                ],
            },
            {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "stop"}
                ],
            },
        ]
        body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
        body += "data: [DONE]\n\n"
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=body.encode(),
        )

    async def run() -> list[str]:
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        sdk = AsyncOpenAI(
            api_key="test-key",
            base_url="https://mock.example/v1",
            http_client=http_client,
            max_retries=0,
        )
        adapter = OpenAICompatible(sdk, "gpt-4o-mini")
        try:
            return [
                token
                async for token in adapter.stream(
                    [{"role": "user", "content": "Why is the VPN down?"}],
                    max_tokens=128,
                    temperature=0.2,
                )
            ]
        finally:
            await adapter.aclose()

    assert asyncio.run(run()) == ["The VPN", " is disconnecting."]
    assert observed["stream"] is True
    assert observed["max_tokens"] == 128
    assert observed["temperature"] == 0.2


@pytest.mark.parametrize(
    ("completion", "message"),
    [
        (_completion(choices=[]), "no completion choices"),
        (
            _completion(
                choices=[
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "{}"},
                        "finish_reason": "stop",
                    }
                ]
            ),
            "omitted token usage",
        ),
    ],
)
def test_openai_compatible_rejects_incomplete_provider_responses(
    completion: dict[str, object], message: str
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion)

    async def run() -> None:
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        sdk = AsyncOpenAI(
            api_key="test-key",
            base_url="https://mock.example/v1",
            http_client=http_client,
            max_retries=0,
        )
        adapter = OpenAICompatible(sdk, "gpt-4o-mini")
        try:
            await adapter.complete(
                [{"role": "user", "content": "Summarize this ticket"}],
                schema=TicketSummary,
                max_tokens=200,
                temperature=0,
            )
        finally:
            await adapter.aclose()

    with pytest.raises(RuntimeError, match=message):
        asyncio.run(run())
