"""Deterministic retrieval metrics used by the RAG evaluation harness."""

from atlas.rag.store import Hit


def context_recall(hits: list[Hit], relevant: set[str]) -> float | None:
    """Return unique relevant document recall in the retrieved top-k."""
    if not relevant:
        return None
    found = {hit.chunk.metadata["doc_id"] for hit in hits}
    return len(found & relevant) / len(relevant)


def context_precision(hits: list[Hit], relevant: set[str]) -> float | None:
    """Return Average Precision over ranked hits, counting each relevant doc once."""
    if not relevant:
        return None
    found = 0
    total = 0.0
    seen: set[str] = set()
    for rank, hit in enumerate(hits, start=1):
        doc_id = hit.chunk.metadata["doc_id"]
        if doc_id in relevant and doc_id not in seen:
            found += 1
            seen.add(doc_id)
            total += found / rank
    return total / len(relevant)


def failure_kind(
    relevant: set[str], recall: float | None, faithful: bool, answer_found: bool
) -> str | None:
    if not relevant:
        return (
            None if not answer_found else "generation: answered when it should refuse"
        )
    if recall is not None and recall < 1:
        return "retrieval: missing evidence"
    if not faithful:
        return "generation: unsupported claim"
    if not answer_found:
        return "generation: refused despite relevant evidence"
    return None
