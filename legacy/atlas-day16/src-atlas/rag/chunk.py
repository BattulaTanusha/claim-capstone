"""Split ingested records into bounded, contextualized chunks."""

from dataclasses import dataclass
from pathlib import Path

from atlas.ingest.schemas import CorpusRecord


@dataclass(frozen=True, slots=True)
class Chunk:
    id: str
    text: str
    metadata: dict[str, str]


def chunk(record: CorpusRecord, size: int = 180, overlap: int = 30) -> list[Chunk]:
    if size <= 0 or overlap < 0 or overlap >= size:
        raise ValueError("chunk size must be positive and overlap smaller than size")
    title = record.title
    if record.source == "markdown" and record.metadata.get("path"):
        title = (
            f"{Path(record.metadata['path']).stem.replace('-', ' ').title()} > {title}"
        )
    metadata = {
        **record.metadata,
        "doc_id": record.id,
        "title": title,
        "source": record.source,
        "kind": record.kind,
        **({"created_at": record.created_at.isoformat()} if record.created_at else {}),
        "rag_status": (
            record.metadata.get("status", "published")
            if record.kind == "document"
            else "published"
        ),
    }
    text = record.text
    if record.kind == "ticket":
        ticket_details = [f"Ticket ID: {record.id.removeprefix('ticket:')}"]
        ticket_details.extend(
            f"{label}: {metadata[key]}"
            for key, label in (
                ("category", "Category"),
                ("priority", "Priority"),
                ("status", "Status"),
                ("tags", "Tags"),
            )
            if metadata.get(key)
        )
        text = f"{record.title}\n{' | '.join(ticket_details)}\n{record.text}"
    words = text.split()
    chunks = []
    for start in range(0, len(words), size - overlap):
        chunks.append(
            Chunk(
                id=f"{record.id}:{len(chunks)}",
                text=f"{title}\n" + " ".join(words[start : start + size]),
                metadata=metadata,
            )
        )
        if start + size >= len(words):
            break
    return chunks
