"""OpenAI-compatible adapter implementing Atlas's provider-independent LLM API."""

from collections.abc import AsyncGenerator, Sequence
from time import perf_counter
from typing import cast

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel

from atlas.llm.contracts import ChatMessage, LLMProviderError, LLMReply


class OpenAICompatible:
    """One adapter for OpenAI and services with an OpenAI-compatible API."""

    def __init__(self, client: AsyncOpenAI, model: str) -> None:
        self.client = client
        self.model = model

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        schema: type[BaseModel],
        max_tokens: int,
        temperature: float,
    ) -> LLMReply:
        started = perf_counter()
        response = await self.client.chat.completions.create(
            model=self.model,
            messages=cast(list[ChatCompletionMessageParam], list(messages)),
            max_tokens=max_tokens,
            temperature=temperature,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__.lower(),
                    "strict": True,
                    "schema": schema.model_json_schema(),
                },
            },
        )
        elapsed_ms = int((perf_counter() - started) * 1000)
        if not response.choices:
            raise LLMProviderError(
                "The model provider returned no completion choices"
            )
        if response.usage is None:
            raise LLMProviderError("The model provider omitted token usage")

        choice = response.choices[0]
        return LLMReply(
            text=choice.message.content or "",
            model=response.model,
            input_tokens=response.usage.prompt_tokens,
            output_tokens=response.usage.completion_tokens,
            finish_reason=choice.finish_reason or "unknown",
            latency_ms=elapsed_ms,
            refusal=choice.message.refusal,
        )

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
    ) -> AsyncGenerator[str, None]:
        response = await self.client.chat.completions.create(
            model=self.model,
            messages=cast(list[ChatCompletionMessageParam], list(messages)),
            max_tokens=max_tokens,
            temperature=temperature,
            stream=True,
        )
        try:
            async for chunk in response:
                if not chunk.choices:
                    continue
                content = chunk.choices[0].delta.content
                if content:
                    yield content
        finally:
            await response.close()

    async def aclose(self) -> None:
        await self.client.close()
