"""One normalized embedding model for indexing and querying."""

import logging
from functools import lru_cache
from time import perf_counter

from atlas.diagnostics import request_id_context

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _model():
    from sentence_transformers import SentenceTransformer

    started = perf_counter()
    request_id = request_id_context.get()
    logger.info("embedding model initialization started request_id=%s", request_id)
    model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
    logger.info(
        "embedding model initialization completed request_id=%s elapsed_ms=%.1f",
        request_id,
        (perf_counter() - started) * 1000,
    )
    return model


def embed(texts: list[str]) -> list[list[float]]:
    started = perf_counter()
    request_id = request_id_context.get()
    logger.info(
        "embedding generation started request_id=%s batch_size=%d",
        request_id,
        len(texts),
    )
    model = _model()
    inference_started = perf_counter()
    vectors = model.encode(texts, normalize_embeddings=True).tolist()
    logger.info(
        "query embedding inference completed request_id=%s batch_size=%d elapsed_ms=%.1f",
        request_id,
        len(texts),
        (perf_counter() - inference_started) * 1000,
    )
    logger.info(
        "embedding generation completed request_id=%s batch_size=%d elapsed_ms=%.1f",
        request_id,
        len(texts),
        (perf_counter() - started) * 1000,
    )
    return vectors
