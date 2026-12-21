"""Validated support-ticket summarization endpoint."""

import asyncio
import logging
from time import perf_counter

from fastapi import APIRouter, HTTPException, Request, status
from openai import APIError, APITimeoutError

from atlas.api.schemas import SummarizeIn, SummarizeOut
from atlas.ingest.schemas import CorpusRecord
from atlas.llm.contracts import ChatMessage, LLMClient, LLMProviderError
from atlas.llm.cost import Budget, BudgetExceeded, UnsupportedModelPricing
from atlas.llm.schemas import TicketSummary
from atlas.llm.settings import LLMSettings
from atlas.llm.structured import (
    LLMOutputError,
    ModelRefusal,
    TruncatedOutput,
    call_with_timeout,
)
from atlas.llm.telemetry import RequestTelemetry, TelemetryWriter
from atlas.prompts import prompt

logger = logging.getLogger(__name__)
router = APIRouter(tags=["summarization"])

@router.post(
    "/summarize",
    response_model=SummarizeOut,
    responses={
        404: {"description": "The requested ingested document does not exist"},
        429: {"description": "The per-request model cost cap was reached"},
        502: {"description": "The model returned invalid or unusable output"},
        503: {"description": "No model provider is configured"},
        504: {"description": "The model request timed out"},
    },
)
async def summarize(body: SummarizeIn, request: Request) -> SummarizeOut:
    settings: LLMSettings = request.app.state.llm_settings
    system_prompt, prompt_id = prompt("summarize")
    telemetry = RequestTelemetry.start(settings.model, prompt_id)
    started = perf_counter()
    writer: TelemetryWriter = request.app.state.telemetry_writer
    llm: LLMClient | None = request.app.state.llm
    budget = Budget(settings.cost_cap_usd)
    outcome = "provider_unavailable"

    try:
        if body.document_id is not None:
            documents: dict[str, CorpusRecord] = request.app.state.documents
            record = documents.get(body.document_id)
            if record is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"document {body.document_id!r} not found",
                )
            context = [f"Title: {record.title}", f"Description: {record.text}"]
            for name in ("priority", "category", "status", "tags"):
                value = record.metadata.get(name)
                if value:
                    if name == "tags":
                        value = value.replace(",", ", ")
                    context.append(f"{name.title()}: {value}")
            text = "\n".join(context)
        else:
            text = body.text

        if llm is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="OpenAI is not configured; set OPENAI_API_KEY",
            )
        if text is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="provide a ticket text or document_id",
            )

        messages: list[ChatMessage] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text},
        ]
        summary, _ = await call_with_timeout(
            llm,
            messages,
            TicketSummary,
            budget,
            telemetry,
            timeout_seconds=settings.timeout_seconds,
            max_attempts=settings.max_attempts,
            max_output_tokens=settings.max_output_tokens,
        )
        telemetry.model = llm.model
        outcome = "ok"
        telemetry.outcome = outcome
        return SummarizeOut(
            summary=TicketSummary.model_validate(summary.model_dump()),
            telemetry=telemetry,
        )
    except HTTPException as exc:
        outcome = f"http_{exc.status_code}"
        raise
    except BudgetExceeded as exc:
        outcome = "cost_cap_reached"
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except UnsupportedModelPricing as exc:
        outcome = "unsupported_model_pricing"
        logger.error("LLM pricing is not configured: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No token pricing is configured for the selected model",
        ) from exc
    except (LLMOutputError, ModelRefusal, TruncatedOutput) as exc:
        outcome = "invalid_output"
        logger.warning("Ticket summary could not be validated: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The model did not return a usable ticket summary",
        ) from exc
    except (TimeoutError, APITimeoutError) as exc:
        outcome = "timeout"
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="The model request timed out",
        ) from exc
    except (APIError, LLMProviderError) as exc:
        outcome = "provider_error"
        logger.exception("Model provider request failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The model provider request failed",
        ) from exc
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        telemetry.outcome = outcome
        telemetry.latency_ms = int((perf_counter() - started) * 1000)
        writer.write(telemetry)
