import itertools
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field
import uvicorn


class DocumentIn(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    text: str
    source: Literal["markdown", "csv", "api"]


class DocumentOut(DocumentIn):
    id: str
    created_at: datetime


app = FastAPI(title="Docs API", version="0.1.0")
STORE: dict[str, DocumentOut] = {}
_ids = itertools.count(1)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/documents")
async def list_documents(
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[DocumentOut]:
    return list(STORE.values())[:limit]


@app.get(
    "/documents/{doc_id}",
    summary="Get one document",
    responses={404: {"description": "No such document"}},
)
async def get_document(doc_id: str) -> DocumentOut:
    if doc_id not in STORE:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=f"document {doc_id!r} not found",
        )
    return STORE[doc_id]


@app.post("/documents", status_code=201)
async def create_document(body: DocumentIn) -> DocumentOut:
    if any(
        document.title.lower() == body.title.lower()
        for document in STORE.values()
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="a document with this title exists",
        )

    document = DocumentOut(
        id=f"doc-{next(_ids)}",
        created_at=datetime.now(UTC),
        **body.model_dump(),
    )
    STORE[document.id] = document
    return document


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
