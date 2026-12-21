"""Authenticated grounded questions with source attribution."""

import asyncio
import hmac
import logging

from fastapi import APIRouter, HTTPException, Request, status
from openai import APIError, APITimeoutError
from pydantic import BaseModel, ConfigDict, Field

from atlas.llm.contracts import LLMClient, LLMProviderError
from atlas.llm.cost import BudgetExceeded, UnsupportedModelPricing
from atlas.llm.structured import LLMOutputError, ModelRefusal, TruncatedOutput
from atlas.rag.ask import ask, cited
from atlas.rag.store import Store

logger = logging.getLogger(__name__)
router = APIRouter(tags=["question answering"])


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=3, max_length=500)
    owner: str | None = Field(default=None, min_length=1, max_length=100)
    category: str | None = Field(default=None, min_length=1, max_length=100)
    history: list["ChatTurn"] = Field(default_factory=list, max_length=12)


class ChatTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(min_length=1, max_length=2000)


class Citation(BaseModel):
    n: int
    doc_id: str
    title: str
    quote: str


class AskResponse(BaseModel):
    answer: str
    found: bool
    citations: list[Citation]
    prompt_id: str | None


@router.post("/ask", response_model=AskResponse)
async def ask_route(body: AskRequest, request: Request) -> AskResponse:
    expected: str | None = request.app.state.bearer_token
    rag_settings = request.app.state.rag_settings
    if not expected and not rag_settings.token_owner_scopes:
        raise HTTPException(503, "Chat authentication is not configured")
    scheme, separator, supplied = request.headers.get("authorization", "").partition(
        " "
    )
    shared_token_valid = bool(
        expected
        and separator
        and scheme.casefold() == "bearer"
        and hmac.compare_digest(supplied, expected)
    )
    scoped_owners = (
        rag_settings.owners_for_token(supplied)
        if separator and scheme.casefold() == "bearer"
        else None
    )
    if not shared_token_valid and scoped_owners is None:
        raise HTTPException(
            401,
            "A valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if scoped_owners is not None and body.owner and body.owner not in scoped_owners:
        raise HTTPException(403, "The requested owner is outside this token's scope")
    llm: LLMClient | None = request.app.state.llm
    if llm is None:
        raise HTTPException(503, "OpenAI is not configured; set OPENAI_API_KEY")
    filters: dict[str, str | list[str]] = {
        key: value
        for key, value in {"owner": body.owner, "category": body.category}.items()
        if value is not None
    }
    if scoped_owners is not None:
        filters["owner"] = body.owner or list(scoped_owners)
    try:
        store = request.app.state.rag_store
        if store is None:
            store = await asyncio.to_thread(Store)
        answer, hits, prompt_id = await ask(
            llm,
            store,
            body.question,
            request.app.state.llm_settings,
            filters=filters,
            history=[turn.model_dump() for turn in body.history],
            rag_settings=rag_settings,
        )
    except BudgetExceeded as exc:
        raise HTTPException(429, str(exc)) from exc
    except UnsupportedModelPricing as exc:
        raise HTTPException(
            503, "No token pricing is configured for the selected model"
        ) from exc
    except (LLMOutputError, ModelRefusal, TruncatedOutput) as exc:
        raise HTTPException(502, "The model did not return a usable answer") from exc
    except (TimeoutError, APITimeoutError) as exc:
        raise HTTPException(504, "The model request timed out") from exc
    except (APIError, LLMProviderError) as exc:
        raise HTTPException(502, "The model provider request failed") from exc
    except Exception as exc:
        logger.exception("Retrieval failed")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The retrieval index is unavailable"
        ) from exc
    citations = (
        [
            Citation(
                n=number,
                doc_id=hits[number - 1].chunk.metadata["doc_id"],
                title=hits[number - 1].chunk.metadata["title"],
                quote=hits[number - 1].chunk.text,
            )
            for number in sorted(cited(answer.text))
        ]
        if answer.found
        else []
    )
    return AskResponse(
        answer=answer.text, found=answer.found, citations=citations, prompt_id=prompt_id
    )
