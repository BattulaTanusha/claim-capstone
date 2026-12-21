"""Retrieve sources and validate a structured, cited answer."""

import logging
import re
from dataclasses import dataclass
from time import perf_counter

from pydantic import BaseModel, ConfigDict, Field

from atlas.diagnostics import request_id_context
from atlas.llm.contracts import LLMClient
from atlas.llm.cost import Budget
from atlas.llm.settings import LLMSettings
from atlas.llm.structured import call_with_timeout
from atlas.llm.telemetry import RequestTelemetry
from atlas.prompts import prompt
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit, SearchFilters, Store

logger = logging.getLogger(__name__)
MIN_SCORE = 0.30
CITE = re.compile(r"\[(\d+)\]")
FOLLOW_UP_START = re.compile(
    r"^(?:and\b|also\b|but\b|what about\b|how about\b|on\b|then\b)",
    re.IGNORECASE,
)
FOLLOW_UP_REFERENCE = re.compile(
    r"\b(?:it|that|this|those|them|there|same|one)\b",
    re.IGNORECASE,
)
ACKNOWLEDGEMENT = re.compile(
    r"^(?:thanks?(?:\s+very much)?|thank you|got it|great|okay|ok|bye)[.!?]*$",
    re.IGNORECASE,
)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="Answer using numbered citations")
    found: bool = Field(description="Whether the sources answer the question")


NOT_FOUND = Answer(text="I can't find this in the knowledge base.", found=False)


class RewrittenQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=3, max_length=500)


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    rewritten_query: str
    hits: list[Hit]


def cited(text: str) -> set[int]:
    return {int(number) for number in CITE.findall(text)}


def check(answer: Answer, hits: list[Hit]) -> Answer:
    numbers = cited(answer.text)
    if not answer.found or not numbers or not numbers <= set(range(1, len(hits) + 1)):
        return NOT_FOUND
    return answer


def needs_query_rewrite(question: str, history: list[dict[str, str]] | None) -> bool:
    if history is None or not history:
        return False
    normalized = question.strip()
    if not normalized or ACKNOWLEDGEMENT.fullmatch(normalized):
        return False
    return bool(
        FOLLOW_UP_START.search(normalized) or FOLLOW_UP_REFERENCE.search(normalized)
    )


async def rewrite_query(
    llm: LLMClient,
    question: str,
    settings: LLMSettings,
    *,
    history: list[dict[str, str]] | None = None,
    rag_settings: RAGSettings | None = None,
    budget: Budget | None = None,
) -> str:
    retrieval_settings = rag_settings or RAGSettings(version="v1")
    if (
        retrieval_settings.version != "v2"
        or not retrieval_settings.rewrite_history
        or history is None
        or not needs_query_rewrite(question, history)
    ):
        return question

    turns = history[-8:]
    rewrite_prompt = [
        {
            "role": "system",
            "content": (
                "Rewrite the latest user message as a standalone knowledge-base "
                "search query using the conversation for context. Preserve exact "
                "codes and product names. Return only the query in the required schema."
            ),
        },
        *turns,
        {"role": "user", "content": question},
    ]
    rewritten, _ = await call_with_timeout(
        llm,
        rewrite_prompt,
        RewrittenQuery,
        budget or Budget(settings.cost_cap_usd),
        RequestTelemetry.start(settings.model, "ask-rewrite@v1"),
        timeout_seconds=settings.timeout_seconds,
        max_attempts=settings.max_attempts,
        max_output_tokens=min(settings.max_output_tokens, 100),
    )
    return RewrittenQuery.model_validate(rewritten).query


async def retrieve_hits(
    store: Store,
    query: str,
    *,
    filters: SearchFilters | None = None,
    rag_settings: RAGSettings | None = None,
) -> list[Hit]:
    import asyncio

    retrieval_settings = rag_settings or RAGSettings(version="v1")
    started = perf_counter()
    request_id = request_id_context.get()
    logger.info(
        "retrieval worker started request_id=%s version=%s",
        request_id,
        retrieval_settings.version,
    )
    if retrieval_settings.version == "v2":
        hits = await asyncio.to_thread(
            store.search_v2,
            query,
            k=retrieval_settings.top_n,
            candidates=retrieval_settings.candidates,
            filters=filters,
            rerank_enabled=retrieval_settings.use_reranker,
            reranker_model=retrieval_settings.reranker_model,
        )
    else:
        hits = await asyncio.to_thread(store.search, query, filters=filters)
    logger.info(
        "retrieval worker completed request_id=%s hits=%d elapsed_ms=%.1f",
        request_id,
        len(hits),
        (perf_counter() - started) * 1000,
    )
    if not hits or (retrieval_settings.version == "v1" and hits[0].score < MIN_SCORE):
        return []
    return hits


def format_docs(hits: list[Hit]) -> str:
    return "\n".join(
        f'<source id="{index}" title="{hit.chunk.metadata["title"]}">\n'
        f"{hit.chunk.text}\n</source>"
        for index, hit in enumerate(hits, start=1)
    )


def build_prompt(question: str, hits: list[Hit]) -> tuple[str, str]:
    return prompt("ask", question=question, context=format_docs(hits))


async def retrieve(
    llm: LLMClient,
    store: Store,
    question: str,
    settings: LLMSettings,
    *,
    filters: SearchFilters | None = None,
    history: list[dict[str, str]] | None = None,
    rag_settings: RAGSettings | None = None,
    budget: Budget | None = None,
) -> RetrievalResult:
    rewritten_query = await rewrite_query(
        llm,
        question,
        settings,
        history=history,
        rag_settings=rag_settings,
        budget=budget,
    )
    hits = await retrieve_hits(
        store,
        rewritten_query,
        filters=filters,
        rag_settings=rag_settings,
    )
    return RetrievalResult(rewritten_query=rewritten_query, hits=hits)


async def ask(
    llm: LLMClient,
    store: Store,
    question: str,
    settings: LLMSettings,
    *,
    filters: SearchFilters | None = None,
    history: list[dict[str, str]] | None = None,
    rag_settings: RAGSettings | None = None,
) -> tuple[Answer, list[Hit], str | None]:
    budget = Budget(settings.cost_cap_usd)
    retrieval = await retrieve(
        llm,
        store,
        question,
        settings,
        filters=filters,
        history=history,
        rag_settings=rag_settings,
        budget=budget,
    )
    hits = retrieval.hits
    if not hits:
        return NOT_FOUND, [], None
    text, prompt_id = build_prompt(question, hits)
    telemetry = RequestTelemetry.start(settings.model, prompt_id)
    answer, _ = await call_with_timeout(
        llm,
        [{"role": "user", "content": text}],
        Answer,
        budget,
        telemetry,
        timeout_seconds=settings.timeout_seconds,
        max_attempts=settings.max_attempts,
        max_output_tokens=settings.max_output_tokens,
    )
    logger.info("ask prompt_id=%s hits=%s", prompt_id, [hit.chunk.id for hit in hits])
    return check(Answer.model_validate(answer), hits), hits, prompt_id
