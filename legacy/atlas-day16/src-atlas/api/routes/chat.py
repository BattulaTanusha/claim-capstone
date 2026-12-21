"""Authenticated, session-backed RAG streaming endpoint."""

import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import AsyncGenerator, Mapping
from time import perf_counter
from typing import cast
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from openai import APIError, APITimeoutError

from atlas.api.chat_auth import ChatPrincipal, authenticate_chat_request
from atlas.api.schemas import ChatSessionOut, ChatStreamIn
from atlas.chains.history import (
    InvalidSessionId,
    SessionHistoryStore,
    SessionNotFound,
    load_session_inputs,
    persist_session_result,
)
from atlas.chains.models import ChatModels
from atlas.chains.rag import build_rag_chain
from atlas.chains.tracing import chat_trace_config
from atlas.diagnostics import request_id_context
from atlas.ingest.schemas import CorpusRecord
from atlas.llm.contracts import LLMClient
from atlas.llm.settings import LLMSettings
from atlas.prompts import prompt
from atlas.rag.ask import Answer
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit, SearchFilters, Store

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])
_TEXT_FIELD = re.compile(r'"text"\s*:\s*"')


def _event(name: str, payload: dict[str, object]) -> str:
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _history_store(request: Request) -> SessionHistoryStore:
    store: SessionHistoryStore | None = request.app.state.history_store
    if store is not None:
        return store
    async with request.app.state.history_store_lock:
        store = request.app.state.history_store
        if store is None:
            store = await asyncio.to_thread(SessionHistoryStore)
            request.app.state.history_store = store
    return store


def _filters_for_request(
    body: ChatStreamIn,
    principal: ChatPrincipal,
    record: CorpusRecord | None,
) -> SearchFilters:
    filters: SearchFilters = {}
    if body.owner is not None:
        filters["owner"] = body.owner
    if body.category is not None:
        filters["category"] = body.category
    if principal.owner_scopes is not None:
        if body.owner is not None and body.owner not in principal.owner_scopes:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "The requested owner is outside this token's scope",
            )
        filters["owner"] = body.owner or list(principal.owner_scopes)
    if body.document_id is not None:
        if record is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "The requested support document does not exist",
            )
        if (
            principal.owner_scopes is not None
            and record.metadata.get("owner") not in principal.owner_scopes
        ):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "The requested document is outside this token's scope",
            )
        filters["doc_id"] = body.document_id
    return filters


def _citation_references(
    hits: list[Hit],
    citations: list[int] | None = None,
) -> list[dict[str, object]]:
    allowed = set(citations) if citations is not None else None
    references: list[dict[str, object]] = []
    for number, hit in enumerate(hits, start=1):
        if allowed is not None and number not in allowed:
            continue
        references.append(
            {
                "n": number,
                "doc_id": hit.chunk.metadata.get("doc_id", hit.chunk.id),
                "title": hit.chunk.metadata.get("title", ""),
                "quote": hit.chunk.text,
            }
        )
    return references


def _chunk_content(value: object) -> str:
    content = (
        value.get("content")
        if isinstance(value, Mapping)
        else getattr(value, "content", None)
    )
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block["text"]
            for block in content
            if isinstance(block, Mapping) and isinstance(block.get("text"), str)
        )
    return ""


class _AnswerTextDecoder:
    """Extract the structured JSON answer text without exposing JSON syntax."""

    def __init__(self) -> None:
        self._buffer = ""
        self._reading_text = False
        self._complete = False
        self.emitted = ""

    def feed(self, chunk: str) -> str:
        if self._complete:
            return ""
        self._buffer += chunk
        if not self._reading_text:
            match = _TEXT_FIELD.search(self._buffer)
            if match is None:
                return ""
            self._buffer = self._buffer[match.end() :]
            self._reading_text = True

        output: list[str] = []
        index = 0
        while index < len(self._buffer):
            char = self._buffer[index]
            if char == '"':
                self._complete = True
                index += 1
                break
            if char == "\\":
                if index + 1 >= len(self._buffer):
                    break
                escape = self._buffer[index + 1]
                simple = {
                    '"': '"',
                    "\\": "\\",
                    "/": "/",
                    "b": "\b",
                    "f": "\f",
                    "n": "\n",
                    "r": "\r",
                    "t": "\t",
                }
                if escape in simple:
                    output.append(simple[escape])
                    index += 2
                    continue
                if escape == "u":
                    if len(self._buffer) - index < 6:
                        break
                    try:
                        output.append(chr(int(self._buffer[index + 2 : index + 6], 16)))
                    except ValueError:
                        break
                    index += 6
                    continue
                break
            output.append(char)
            index += 1

        self._buffer = self._buffer[index:]
        text = "".join(output)
        self.emitted += text
        return text


@router.post(
    "/chat/session",
    response_model=ChatSessionOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"description": "A valid bearer token is required"},
        503: {"description": "Chat authentication is not configured"},
    },
)
async def create_chat_session(request: Request) -> ChatSessionOut:
    principal = authenticate_chat_request(request)
    try:
        store = await _history_store(request)
        session_id = await asyncio.to_thread(store.create_session, principal.user_id)
    except sqlite3.Error as exc:
        logger.exception("Could not create chat session")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Conversation storage is unavailable",
        ) from exc
    return ChatSessionOut(session_id=UUID(session_id))


@router.post(
    "/chat/stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-Sent Events: status, sources, token, done, and error",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        401: {"description": "A valid bearer token is required"},
        404: {"description": "The session or requested document does not exist"},
        503: {"description": "Chat authentication or model provider is not configured"},
    },
)
async def stream_chat(body: ChatStreamIn, request: Request) -> StreamingResponse:
    request_id = uuid4().hex
    logger.info("chat request received request_id=%s", request_id)
    principal = authenticate_chat_request(request)
    settings: LLMSettings = request.app.state.llm_settings
    rag_settings: RAGSettings = request.app.state.rag_settings
    llm: LLMClient | None = request.app.state.llm
    models: ChatModels | None = request.app.state.chat_models
    if llm is None or models is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "RAG chat is not configured; set OPENAI_API_KEY",
        )

    record: CorpusRecord | None = None
    if body.document_id is not None:
        async with request.app.state.documents_lock:
            record = request.app.state.documents.get(body.document_id)
    filters = _filters_for_request(body, principal, record)

    try:
        store: Store | None = request.app.state.rag_store
        if store is None:
            store_started = perf_counter()
            logger.info("RAG store initialization started request_id=%s", request_id)
            store = await asyncio.to_thread(Store)
            logger.info(
                "RAG store initialization completed request_id=%s elapsed_ms=%.1f",
                request_id,
                (perf_counter() - store_started) * 1000,
            )
        history_store = await _history_store(request)
        history_started = perf_counter()
        logger.info("session history load started request_id=%s", request_id)
        inputs = await load_session_inputs(
            history_store,
            user_id=principal.user_id,
            session_id=str(body.session_id),
            message=body.message,
            filters=filters,
        )
        logger.info(
            "session history loaded request_id=%s elapsed_ms=%.1f",
            request_id,
            (perf_counter() - history_started) * 1000,
        )
    except InvalidSessionId as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid session ID"
        ) from exc
    except SessionNotFound as exc:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Chat session was not found"
        ) from exc
    except sqlite3.Error as exc:
        logger.exception("Could not load chat history")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Conversation storage is unavailable",
        ) from exc
    except Exception as exc:
        logger.exception("Could not prepare RAG chat request")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The retrieval service is unavailable",
        ) from exc

    chain = build_rag_chain(
        models,
        llm,
        store,
        settings,
        rag_settings=rag_settings,
    )
    logger.info("RAG chain constructed request_id=%s", request_id)
    trace_config = chat_trace_config(principal.user_id, str(body.session_id))
    _, prompt_id = prompt("ask", question="", context="")

    async def events() -> AsyncGenerator[str, None]:
        context_token = request_id_context.set(request_id)
        stream_started = perf_counter()
        stage_started = stream_started
        stage = "chain_start"
        outcome = "incomplete"
        first_token_seen = False
        decoder = _AnswerTextDecoder()
        result: dict[str, object] | None = None
        try:
            yield _event("status", {"status": "started"})
            async with asyncio.timeout(settings.timeout_seconds):
                async for event in chain.astream_events(
                    inputs,
                    version="v2",
                    config=trace_config,
                ):
                    event_name = event.get("event")
                    name = event.get("name")
                    data = cast(dict[str, object], event.get("data", {}))
                    tags = event.get("tags", [])
                    if event_name == "on_chain_start" and name == "rewrite":
                        stage = "query_rewrite"
                        stage_started = perf_counter()
                        logger.info("query rewrite started request_id=%s", request_id)
                    elif event_name == "on_chain_end" and name == "rewrite":
                        logger.info(
                            "query rewrite completed request_id=%s elapsed_ms=%.1f",
                            request_id,
                            (perf_counter() - stage_started) * 1000,
                        )
                    elif event_name == "on_chain_start" and name == "atlas_retriever":
                        stage = "retrieval"
                        stage_started = perf_counter()
                        logger.info("retrieval chain started request_id=%s", request_id)
                    if event_name == "on_chain_end" and name == "atlas_retriever":
                        hits = cast(list[Hit], data.get("output", []))
                        stage = "sources"
                        logger.info(
                            "retrieval chain completed request_id=%s hits=%d elapsed_ms=%.1f",
                            request_id,
                            len(hits),
                            (perf_counter() - stage_started) * 1000,
                        )
                        sources = _citation_references(hits)
                        logger.info(
                            "sources event emitted request_id=%s sources=%d",
                            request_id,
                            len(sources),
                        )
                        yield _event("sources", {"sources": sources})
                    elif event_name == "on_chat_model_start" and "answer" in tags:
                        stage = "generation"
                        stage_started = perf_counter()
                        logger.info(
                            "LLM generation started request_id=%s elapsed_ms=%.1f",
                            request_id,
                            (perf_counter() - stream_started) * 1000,
                        )
                    elif event_name == "on_chat_model_stream" and "answer" in tags:
                        token = decoder.feed(_chunk_content(data.get("chunk")))
                        if token:
                            if not first_token_seen:
                                first_token_seen = True
                                logger.info(
                                    "first answer token emitted request_id=%s elapsed_ms=%.1f",
                                    request_id,
                                    (perf_counter() - stream_started) * 1000,
                                )
                            yield _event("token", {"text": token})
                    elif event_name == "on_chain_end" and name == "atlas_ask":
                        output = data.get("output")
                        if isinstance(output, dict):
                            result = cast(dict[str, object], output)

            if result is None:
                raise ValueError("The RAG chain completed without a validated result")
            validated_answer = result.get("validated_answer")
            if not isinstance(validated_answer, Answer):
                raise ValueError("The RAG chain returned an invalid answer")
            proposed = Answer.model_validate_json(cast(str, result["raw_answer"]))
            hits = cast(list[Hit], result.get("hits", []))
            if proposed.found and not validated_answer.found:
                raise ValueError("Citation validation rejected the generated answer")
            if hits and decoder.emitted != validated_answer.text:
                raise ValueError(
                    "The streamed answer did not match the validated answer"
                )
            if not hits and decoder.emitted:
                raise ValueError("An answer was streamed without retrieved evidence")

            await persist_session_result(
                history_store,
                user_id=principal.user_id,
                session_id=str(body.session_id),
                message=body.message,
                result=result,
            )
            citations = cast(list[int], result.get("validated_citations", []))
            outcome = "complete"
            logger.info(
                "done event emitted request_id=%s elapsed_ms=%.1f",
                request_id,
                (perf_counter() - stream_started) * 1000,
            )
            yield _event(
                "done",
                {
                    "status": "complete",
                    "citations": _citation_references(hits, citations),
                },
            )
        except (TimeoutError, APITimeoutError):
            outcome = "timeout"
            logger.warning(
                "RAG chat stream timed out request_id=%s stage=%s elapsed_ms=%.1f",
                request_id,
                stage,
                (perf_counter() - stream_started) * 1000,
            )
            yield _event(
                "error",
                {"kind": "timeout", "message": "The model request timed out."},
            )
        except (APIError, sqlite3.Error):
            outcome = "error"
            logger.exception(
                "RAG chat stream failed request_id=%s stage=%s",
                request_id,
                stage,
            )
            yield _event(
                "error",
                {"kind": "server", "message": "The answer stream failed."},
            )
        except Exception:
            outcome = "error"
            logger.exception(
                "RAG chat stream failed request_id=%s stage=%s",
                request_id,
                stage,
            )
            yield _event(
                "error",
                {"kind": "server", "message": "The answer stream failed."},
            )
        finally:
            logger.info(
                "chat stream closed request_id=%s outcome=%s stage=%s elapsed_ms=%.1f",
                request_id,
                outcome,
                stage,
                (perf_counter() - stream_started) * 1000,
            )
            request_id_context.reset(context_token)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "X-Atlas-Prompt-ID": prompt_id,
        },
    )


__all__ = ["create_chat_session", "stream_chat"]
