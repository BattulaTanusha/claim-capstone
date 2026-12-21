"""Provider-independent contracts for language-model calls."""

from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

type ChatMessage = dict[str, str]


class LLMProviderError(RuntimeError):
    """The provider response was missing required completion data."""


@dataclass(frozen=True, slots=True)
class LLMReply:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    finish_reason: str
    latency_ms: int
    refusal: str | None = None


class LLMClient(Protocol):
    """The application depends on this interface, not a provider SDK."""

    model: str

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        schema: type[BaseModel],
        max_tokens: int,
        temperature: float,
    ) -> LLMReply: ...


@runtime_checkable
class LLMStreamingClient(Protocol):
    """Streaming text-completion capability used by the chat endpoint."""

    model: str

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
    ) -> AsyncGenerator[str, None]: ...
