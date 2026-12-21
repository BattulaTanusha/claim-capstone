"""Bounded structured model calls with validation-feedback retries."""

import asyncio
import json
from collections.abc import Sequence

from pydantic import BaseModel, ValidationError

from atlas.llm.contracts import ChatMessage, LLMClient, LLMReply
from atlas.llm.cost import Budget, estimate_input_tokens
from atlas.llm.telemetry import RequestTelemetry


class TruncatedOutput(RuntimeError):
    """The model stopped because its configured output-token limit was reached."""


class ModelRefusal(RuntimeError):
    """The model refused to produce the requested summary."""


class LLMOutputError(RuntimeError):
    """The model returned invalid structured output after all retries."""


async def structured_call(
    llm: LLMClient,
    messages: Sequence[ChatMessage],
    schema: type[BaseModel],
    budget: Budget,
    telemetry: RequestTelemetry,
    *,
    max_attempts: int,
    max_output_tokens: int,
) -> tuple[BaseModel, list[LLMReply]]:
    current_messages = list(messages)
    replies: list[LLMReply] = []

    for _ in range(max_attempts):
        budget.reserve(
            llm.model,
            estimate_input_tokens(current_messages, schema),
            max_output_tokens,
        )
        telemetry.attempts += 1
        reply = await llm.complete(
            current_messages,
            schema=schema,
            max_tokens=max_output_tokens,
            temperature=0.0,
        )
        replies.append(reply)
        telemetry.record_reply(reply, budget)

        if reply.finish_reason == "length":
            raise TruncatedOutput(
                f"Model output was truncated after {reply.output_tokens} tokens"
            )
        if reply.refusal:
            raise ModelRefusal("The model refused the summarization request")

        try:
            return schema.model_validate_json(reply.text), replies
        except ValidationError as exc:
            if len(replies) == max_attempts:
                break
            errors = [
                {"location": error["loc"], "type": error["type"]}
                for error in exc.errors(include_url=False, include_input=False)
            ]
            current_messages.extend(
                [
                    {"role": "assistant", "content": reply.text},
                    {
                        "role": "user",
                        "content": (
                            "The previous response did not match the required "
                            f"schema: {json.dumps(errors)}. Reply with only valid JSON."
                        ),
                    },
                ]
            )

    raise LLMOutputError(
        f"Model output failed {schema.__name__} validation after "
        f"{len(replies)} attempts"
    )


async def call_with_timeout(
    llm: LLMClient,
    messages: Sequence[ChatMessage],
    schema: type[BaseModel],
    budget: Budget,
    telemetry: RequestTelemetry,
    *,
    timeout_seconds: float,
    max_attempts: int,
    max_output_tokens: int,
) -> tuple[BaseModel, list[LLMReply]]:
    async with asyncio.timeout(timeout_seconds):
        return await structured_call(
            llm,
            messages,
            schema,
            budget,
            telemetry,
            max_attempts=max_attempts,
            max_output_tokens=max_output_tokens,
        )
