"""Persistent cosine similarity search over Atlas chunks."""

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from math import sqrt
from time import perf_counter

from rank_bm25 import BM25Okapi

from atlas.diagnostics import request_id_context
from atlas.rag.chunk import Chunk
from atlas.rag.embed import embed

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Hit:
    chunk: Chunk
    score: float


type SearchFilters = dict[str, str | list[str]]


class Store:
    def __init__(
        self,
        path: str | None = None,
        *,
        embedder: Callable[[list[str]], list[list[float]]] = embed,
    ) -> None:
        import chromadb

        self.embedder = embedder
        self._bm25: BM25Okapi | None = None
        self._bm25_chunks: dict[str, Chunk] = {}
        self._cross_encoder = None
        self.col = chromadb.PersistentClient(
            path=path or os.getenv("ATLAS_CHROMA_PATH", ".chroma_atlas")
        ).get_or_create_collection("atlas_kb", metadata={"hnsw:space": "cosine"})
        if self.col.metadata is None or self.col.metadata.get("hnsw:space") != "cosine":
            raise ValueError("Atlas collection must use cosine distance; reindex it")

    def upsert(self, chunks: list[Chunk]) -> None:
        if chunks:
            self.col.upsert(
                ids=[item.id for item in chunks],
                documents=[item.text for item in chunks],
                metadatas=[item.metadata for item in chunks],
                embeddings=self.embedder([item.text for item in chunks]),
            )
            self._bm25 = None

    def delete_except(self, keep_ids: set[str]) -> int:
        stale = [
            item for item in self.col.get(include=[])["ids"] if item not in keep_ids
        ]
        if stale:
            self.col.delete(ids=stale)
            self._bm25 = None
        return len(stale)

    def count(self) -> int:
        return self.col.count()

    def get_published(self, filters: SearchFilters) -> list[Chunk]:
        clauses = [
            {key: {"$in": value} if isinstance(value, list) else value}
            for key, value in filters.items()
        ]
        clauses.append({"rag_status": "published"})
        where = clauses[0] if len(clauses) == 1 else {"$and": clauses}
        result = self.col.get(where=where, include=["documents", "metadatas"])
        documents = result["documents"] or []
        metadatas = result["metadatas"] or []
        return [
            Chunk(identifier, document, metadata)
            for identifier, document, metadata in zip(
                result["ids"], documents, metadatas, strict=True
            )
            if document is not None and metadata is not None
        ]

    def search(
        self, question: str, *, k: int = 4, filters: SearchFilters | None = None
    ) -> list[Hit]:
        request_id = request_id_context.get()
        count_started = perf_counter()
        logger.info("Chroma count started request_id=%s", request_id)
        document_count = self.count()
        logger.info(
            "Chroma count completed request_id=%s documents=%d elapsed_ms=%.1f",
            request_id,
            document_count,
            (perf_counter() - count_started) * 1000,
        )
        if document_count == 0:
            return []
        clauses = [
            {key: {"$in": value} if isinstance(value, list) else value}
            for key, value in (filters or {}).items()
        ]
        clauses.append({"rag_status": "published"})
        where = clauses[0] if len(clauses) == 1 else {"$and": clauses}
        embedding_started = perf_counter()
        logger.info("query embedding started request_id=%s", request_id)
        query_embedding = self.embedder([question])[0]
        logger.info(
            "query embedding total completed request_id=%s elapsed_ms=%.1f",
            request_id,
            (perf_counter() - embedding_started) * 1000,
        )
        if filters:
            retrieval_started = perf_counter()
            chroma_started = perf_counter()
            result = self.col.get(
                where=where,
                include=["documents", "metadatas", "embeddings"],
            )
            vectors = result["embeddings"]
            documents = result["documents"]
            metadatas = result["metadatas"]
            logger.info(
                "Chroma filtered fetch completed request_id=%s records=%d elapsed_ms=%.1f",
                request_id,
                len(result["ids"]),
                (perf_counter() - chroma_started) * 1000,
            )
            if vectors is None or len(vectors) == 0 or not documents or not metadatas:
                logger.info(
                    "dense candidate scoring completed request_id=%s candidates=0 elapsed_ms=0.0",
                    request_id,
                )
                logger.info(
                    "filtered Chroma retrieval completed request_id=%s hits=0 elapsed_ms=%.1f",
                    request_id, (perf_counter() - retrieval_started) * 1000,
                )
                return []
            scoring_started = perf_counter()
            hits = [
                Hit(
                    Chunk(identifier, text, metadata),
                    _cosine(query_embedding, vector),
                )
                for identifier, text, metadata, vector in zip(
                    result["ids"], documents, metadatas, vectors, strict=True
                )
            ]
            ranked = sorted(hits, key=lambda hit: hit.score, reverse=True)[:k]
            logger.info(
                "dense candidate scoring completed request_id=%s candidates=%d elapsed_ms=%.1f",
                request_id,
                len(hits),
                (perf_counter() - scoring_started) * 1000,
            )
            logger.info(
                "filtered Chroma retrieval completed request_id=%s hits=%d elapsed_ms=%.1f",
                request_id, len(ranked), (perf_counter() - retrieval_started) * 1000,
            )
            return ranked
        retrieval_started = perf_counter()
        logger.info("dense Chroma retrieval started request_id=%s", request_id)
        result = self.col.query(
            query_embeddings=[query_embedding], n_results=k, where=where
        )
        hits = [
            Hit(Chunk(identifier, text, metadata), 1.0 - distance)
            for identifier, text, metadata, distance in zip(
                result["ids"][0],
                result["documents"][0],
                result["metadatas"][0],
                result["distances"][0],
                strict=True,
            )
        ]
        logger.info(
            "dense Chroma retrieval completed request_id=%s hits=%d elapsed_ms=%.1f",
            request_id,
            len(hits),
            (perf_counter() - retrieval_started) * 1000,
        )
        return hits

    def search_v2(
        self,
        question: str,
        *,
        k: int = 4,
        candidates: int = 20,
        filters: SearchFilters | None = None,
        reranker: Callable[[str, list[Hit]], list[Hit]] | None = None,
        rerank_enabled: bool = True,
        reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2",
    ) -> list[Hit]:
        """Fuse dense and BM25 rankings, then rerank the candidate set."""
        request_id = request_id_context.get()
        started = perf_counter()
        logger.info("hybrid retrieval started request_id=%s", request_id)
        dense_hits = self.search(question, k=candidates, filters=filters)
        logger.info(
            "dense candidates collected request_id=%s hits=%d",
            request_id,
            len(dense_hits),
        )
        sparse_hits = self._search_bm25(question, candidates, filters)
        logger.info(
            "BM25 candidates collected request_id=%s hits=%d",
            request_id,
            len(sparse_hits),
        )
        fused: dict[str, tuple[float, Hit]] = {}
        for ranking in (dense_hits, sparse_hits):
            for rank, hit in enumerate(ranking, start=1):
                score, _ = fused.get(hit.chunk.id, (0.0, hit))
                fused[hit.chunk.id] = (score + 1 / (60 + rank), hit)
        candidates_hits = [
            hit
            for _, hit in sorted(fused.values(), key=lambda item: item[0], reverse=True)
        ][:candidates]
        if not candidates_hits:
            logger.info(
                "hybrid retrieval completed request_id=%s hits=0 elapsed_ms=%.1f",
                request_id,
                (perf_counter() - started) * 1000,
            )
            return []
        exact_ticket_ids = set(re.findall(r"\b\d{4,}\b", question))
        exact_hits = [
            hit
            for hit in sparse_hits
            if hit.chunk.metadata.get("kind") == "ticket"
            and hit.chunk.metadata.get("doc_id", "").removeprefix("ticket:")
            in exact_ticket_ids
        ]
        if reranker:
            rerank_started = perf_counter()
            logger.info(
                "reranking started request_id=%s candidates=%d mode=injected",
                request_id,
                len(candidates_hits),
            )
            ranked = reranker(question, candidates_hits)
            logger.info(
                "reranking completed request_id=%s hits=%d elapsed_ms=%.1f",
                request_id,
                len(ranked),
                (perf_counter() - rerank_started) * 1000,
            )
        elif rerank_enabled:
            rerank_started = perf_counter()
            logger.info(
                "reranking started request_id=%s candidates=%d mode=cross_encoder",
                request_id,
                len(candidates_hits),
            )
            ranked = self._rerank(question, candidates_hits, reranker_model)
            logger.info(
                "reranking completed request_id=%s hits=%d elapsed_ms=%.1f",
                request_id,
                len(ranked),
                (perf_counter() - rerank_started) * 1000,
            )
        else:
            ranked = candidates_hits
        if exact_hits:
            exact_ids = {hit.chunk.id for hit in exact_hits}
            ranked = exact_hits + [
                hit for hit in ranked if hit.chunk.id not in exact_ids
            ]
        result = ranked[:k]
        logger.info(
            "hybrid retrieval completed request_id=%s hits=%d elapsed_ms=%.1f",
            request_id,
            len(result),
            (perf_counter() - started) * 1000,
        )
        return result

    def _search_bm25(
        self, question: str, k: int, filters: SearchFilters | None
    ) -> list[Hit]:
        request_id = request_id_context.get()
        started = perf_counter()
        logger.info("BM25 retrieval started request_id=%s", request_id)
        if self._bm25 is None:
            build_started = perf_counter()
            logger.info("BM25 index build started request_id=%s", request_id)
            result = self.col.get(
                where={"rag_status": "published"},
                include=["documents", "metadatas"],
            )
            documents = result["documents"] or []
            metadatas = result["metadatas"] or []
            ids = result["ids"]
            self._bm25_chunks = {
                identifier: Chunk(identifier, text, metadata)
                for identifier, text, metadata in zip(
                    ids, documents, metadatas, strict=True
                )
                if text is not None and metadata is not None
            }
            if not self._bm25_chunks:
                logger.info(
                    "BM25 index build completed request_id=%s documents=0 elapsed_ms=%.1f",
                    request_id,
                    (perf_counter() - build_started) * 1000,
                )
                return []
            self._bm25 = BM25Okapi(
                [_tokens(chunk.text) for chunk in self._bm25_chunks.values()]
            )
            logger.info(
                "BM25 index build completed request_id=%s documents=%d elapsed_ms=%.1f",
                request_id,
                len(self._bm25_chunks),
                (perf_counter() - build_started) * 1000,
            )

        scoring_started = perf_counter()
        logger.info("BM25 scoring started request_id=%s", request_id)
        scores = self._bm25.get_scores(_tokens(question))
        hits = [
            Hit(chunk, float(score))
            for chunk, score in zip(self._bm25_chunks.values(), scores, strict=True)
            if score > 0 and _matches(chunk.metadata, filters)
        ]
        ranked = sorted(hits, key=lambda hit: hit.score, reverse=True)[:k]
        logger.info(
            "BM25 retrieval completed request_id=%s hits=%d scoring_ms=%.1f elapsed_ms=%.1f",
            request_id,
            len(ranked),
            (perf_counter() - scoring_started) * 1000,
            (perf_counter() - started) * 1000,
        )
        return ranked

    def _rerank(self, question: str, hits: list[Hit], model_name: str) -> list[Hit]:
        if self._cross_encoder is None:
            from sentence_transformers import CrossEncoder

            started = perf_counter()
            logger.info(
                "reranker model initialization started request_id=%s",
                request_id_context.get(),
            )
            self._cross_encoder = CrossEncoder(model_name)
            logger.info(
                "reranker model initialization completed request_id=%s elapsed_ms=%.1f",
                request_id_context.get(),
                (perf_counter() - started) * 1000,
            )
        scoring_started = perf_counter()
        logger.info(
            "cross-encoder scoring started request_id=%s candidates=%d",
            request_id_context.get(),
            len(hits),
        )
        scores = self._cross_encoder.predict(
            [(question, hit.chunk.text) for hit in hits]
        )
        ranked = [
            Hit(hit.chunk, float(score))
            for hit, score in sorted(
                zip(hits, scores, strict=True), key=lambda pair: pair[1], reverse=True
            )
        ]
        logger.info(
            "cross-encoder scoring completed request_id=%s hits=%d elapsed_ms=%.1f",
            request_id_context.get(),
            len(ranked),
            (perf_counter() - scoring_started) * 1000,
        )
        return ranked


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text.casefold())


def _cosine(left: list[float], right: list[float]) -> float:
    numerator = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = sqrt(sum(value * value for value in left))
    right_norm = sqrt(sum(value * value for value in right))
    return (
        float(numerator / (left_norm * right_norm)) if left_norm and right_norm else 0.0
    )


def _matches(metadata: dict[str, str], filters: SearchFilters | None) -> bool:
    return all(
        metadata.get(key) in value
        if isinstance(value, list)
        else metadata.get(key) == value
        for key, value in (filters or {}).items()
    )
