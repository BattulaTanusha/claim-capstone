"""FastAPI application for asynchronous Atlas ingestion."""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Query, Response, status
from fastapi.middleware.cors import CORSMiddleware
from openai import AsyncOpenAI

from atlas.agent.checkpoints import open_saver
from atlas.agent.graph import build_graph
from atlas.agent.loop import Budget
from atlas.agent.tools import build_tools
from atlas.agents.crm import FakeCRM
from atlas.api.fetch import EndpointResult, UpstreamPayloadError, fetch_endpoint
from atlas.api.routes.agent import resolve_agent_llm
from atlas.api.routes.agent import router as agent_router
from atlas.api.routes.ask import router as ask_router
from atlas.api.routes.chat import router as chat_router
from atlas.api.routes.summarize import router as summarize_router
from atlas.api.routes.team import router as team_router
from atlas.api.schemas import (
    CorpusDocumentResponse,
    DocumentListResponse,
    HealthResponse,
    IngestRequest,
    IngestResponse,
    RejectedRecordResponse,
)
from atlas.chains.history import SessionHistoryStore
from atlas.chains.models import ChatModels, build_models
from atlas.ingest import (
    CsvSource,
    IngestError,
    IngestResult,
    IngestSettings,
    run_ingestion,
)
from atlas.ingest.sources import SourceLoadError, SourceRejection
from atlas.llm.contracts import LLMClient, LLMStreamingClient
from atlas.llm.provider import OpenAICompatible
from atlas.llm.settings import LLMSettings
from atlas.llm.telemetry import DEFAULT_TELEMETRY_PATH, TelemetryWriter
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Store


@dataclass(slots=True)
class _BufferedSource:
    rows: list[Mapping[str, object] | SourceRejection]
    failed_page: str | None
    retry_count: int
    name: str = "api"

    def load(self) -> Iterator[Mapping[str, object] | SourceRejection]:
        yield from self.rows


def create_app(
    settings: IngestSettings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    llm_client: LLMClient | None = None,
    stream_client: LLMStreamingClient | None = None,
    llm_settings: LLMSettings | None = None,
    telemetry_path: Path | None = None,
    sample_tickets_path: Path | None = None,
    bearer_token: str | None = None,
    rag_store: Store | None = None,
    rag_settings: RAGSettings | None = None,
    chat_models: ChatModels | None = None,
    history_store: SessionHistoryStore | None = None,
    agent_checkpoint_db: str | Path | None = None,
    team_crm: FakeCRM | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            saver = await stack.enter_async_context(open_saver(agent_checkpoint_db))
            app.state.agent_saver = saver

            configured = settings or IngestSettings.from_env()
            configured_llm = llm_settings or LLMSettings.from_env()
            headers = {"Accept": "application/json"}
            if configured.api_token:
                headers["Authorization"] = f"Bearer {configured.api_token}"
            client = (
                httpx.AsyncClient(
                    base_url=configured.api_base_url,
                    headers=headers,
                    timeout=configured.api_timeout_seconds,
                    limits=httpx.Limits(
                        max_connections=configured.max_concurrency,
                        max_keepalive_connections=configured.max_concurrency,
                    ),
                    transport=transport,
                )
                if configured.api_base_url is not None
                else None
            )
            if client is not None:
                stack.push_async_callback(client.aclose)

            model_client: OpenAICompatible | None = None
            if llm_client is None and configured_llm.api_key:
                openai_client = AsyncOpenAI(
                    api_key=configured_llm.api_key,
                    base_url=configured_llm.base_url,
                    timeout=configured_llm.timeout_seconds,
                    max_retries=2,
                )
                model_client = OpenAICompatible(openai_client, configured_llm.model)
                stack.push_async_callback(model_client.aclose)

            app.state.settings = configured
            app.state.llm_settings = configured_llm
            app.state.bearer_token = bearer_token or os.getenv("ATLAS_BEARER_TOKEN")
            app.state.rag_store = rag_store
            app.state.rag_settings = rag_settings or RAGSettings.from_env()
            app.state.chat_models = chat_models or (
                build_models(configured_llm) if configured_llm.api_key else None
            )
            app.state.history_store = history_store
            app.state.history_store_lock = asyncio.Lock()
            app.state.llm = llm_client or model_client
            app.state.stream_llm = stream_client or (
                llm_client if isinstance(llm_client, LLMStreamingClient) else model_client
            )
            app.state.telemetry_writer = TelemetryWriter(
                telemetry_path or DEFAULT_TELEMETRY_PATH
            )
            app.state.http_client = client
            app.state.upstream_semaphore = asyncio.Semaphore(configured.max_concurrency)
            app.state.agent_active_runs = {}
            app.state.agent_active_runs_lock = asyncio.Lock()
            app.state.agent_budget = Budget()
            sample_documents = (
                run_ingestion(
                    [CsvSource(sample_tickets_path)],
                    max_reject_rate=1.0,
                ).records
                if sample_tickets_path is not None
                else []
            )
            app.state.documents = {record.id: record for record in sample_documents}
            app.state.documents_lock = asyncio.Lock()

            agent_llm = resolve_agent_llm(app.state.llm)
            app.state.team_llm = agent_llm
            app.state.team_crm = team_crm if team_crm is not None else FakeCRM()
            app.state.agent_graph = (
                build_graph(
                    agent_llm,
                    build_tools(app.state.rag_store or object(), None, app.state.rag_settings),
                    app.state.agent_budget,
                    checkpointer=saver,
                )
                if agent_llm is not None
                else None
            )
            yield

    app = FastAPI(
        title="Atlas Copilot API",
        description="Asynchronously ingest upstream support records into the Atlas corpus.",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization"],
        max_age=600,
    )
    app.include_router(summarize_router)
    app.include_router(agent_router)
    app.include_router(team_router)
    app.include_router(chat_router)
    app.include_router(ask_router)

    @app.get("/health", response_model=HealthResponse, tags=["service"])
    async def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.post(
        "/ingest",
        response_model=IngestResponse,
        status_code=status.HTTP_200_OK,
        responses={
            409: {
                "model": IngestResponse,
                "description": "Quality gate rejected the batch",
            },
            502: {"description": "The upstream service returned an invalid response"},
            503: {"description": "No upstream API is configured"},
        },
        tags=["ingestion"],
    )
    async def ingest(
        request: IngestRequest,
        response: Response,
    ) -> IngestResponse:
        configured: IngestSettings = app.state.settings
        client: httpx.AsyncClient | None = app.state.http_client
        if client is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="ATLAS_API_BASE_URL is not configured",
            )

        try:
            fetched = await asyncio.gather(
                *(
                    fetch_endpoint(
                        client,
                        endpoint,
                        semaphore=app.state.upstream_semaphore,
                        settings=configured,
                    )
                    for endpoint in request.endpoints
                )
            )
        except httpx.HTTPStatusError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Upstream returned HTTP {exc.response.status_code}",
            ) from exc
        except (httpx.RequestError, SourceLoadError, UpstreamPayloadError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Upstream ingestion failed: {exc}",
            ) from exc

        quality_gate_passed = True
        try:
            result = await asyncio.to_thread(
                _run_ingestion,
                fetched,
                request.max_reject_rate
                if request.max_reject_rate is not None
                else configured.max_reject_rate,
            )
        except IngestError as exc:
            result = exc.result
            quality_gate_passed = False
            response.status_code = status.HTTP_409_CONFLICT

        records_stored = 0
        if quality_gate_passed:
            async with app.state.documents_lock:
                for record in result.records:
                    app.state.documents[record.id] = record
                records_stored = len(result.records)

        return _response_from_result(
            result,
            quality_gate_passed=quality_gate_passed,
            records_stored=records_stored,
        )

    @app.get(
        "/documents",
        response_model=DocumentListResponse,
        tags=["documents"],
    )
    async def list_documents(
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ) -> DocumentListResponse:
        async with app.state.documents_lock:
            documents = sorted(
                app.state.documents.values(),
                key=lambda item: item.id,
            )
            total = len(documents)
            items = documents[offset : offset + limit]
        return DocumentListResponse(
            items=[
                CorpusDocumentResponse(
                    id=item.id,
                    source=item.source,
                    kind=item.kind,
                    title=item.title,
                    text=item.text,
                    created_at=item.created_at.isoformat()
                    if item.created_at is not None
                    else None,
                    metadata=item.metadata,
                )
                for item in items
            ],
            total=total,
            limit=limit,
            offset=offset,
        )

    return app


def _combine_results(results: list[EndpointResult]) -> _BufferedSource:
    failures = [
        f"endpoint {endpoint_index + 1}, page {result.failed_page}"
        for endpoint_index, result in enumerate(results)
        if result.failed_page is not None
    ]
    return _BufferedSource(
        rows=[row for result in results for row in result.rows],
        failed_page="; ".join(failures) if failures else None,
        retry_count=sum(result.retries for result in results),
    )


def _run_ingestion(
    results: list[EndpointResult],
    max_reject_rate: float,
) -> IngestResult:
    return run_ingestion(
        [_combine_results(results)],
        max_reject_rate=max_reject_rate,
    )


def _response_from_result(
    result: IngestResult,
    *,
    quality_gate_passed: bool,
    records_stored: int,
) -> IngestResponse:
    rejected = [
        RejectedRecordResponse(
            source=item.source,
            record_id=item.record_id,
            reason=item.reason,
        )
        for item in result.rejects
    ]
    return IngestResponse(
        records_stored=records_stored,
        rejected=rejected,
        duplicate_ids=result.duplicate_ids,
        reject_rate=result.reject_rate,
        complete=result.complete,
        retries=result.retries,
        failed_pages=result.failed_pages,
        quality_gate_passed=quality_gate_passed,
    )


def _cors_origins() -> list[str]:
    configured = os.getenv(
        "ATLAS_CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    )
    return [origin.strip() for origin in configured.split(",") if origin.strip()]


_DEFAULT_SAMPLE_TICKETS_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "tickets.csv"
)
_SAMPLE_TICKETS_PATH = Path(
    os.getenv("ATLAS_SAMPLE_TICKETS_PATH", str(_DEFAULT_SAMPLE_TICKETS_PATH))
)
app = create_app(
    sample_tickets_path=(
        _SAMPLE_TICKETS_PATH if _SAMPLE_TICKETS_PATH.is_file() else None
    )
)
