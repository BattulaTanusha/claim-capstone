"""Index the Week 1 Markdown and CSV corpus: python -m atlas.rag.ingest."""

import argparse
import json
from pathlib import Path

from atlas.ingest import CsvSource, MarkdownSource, run_ingestion
from atlas.rag.chunk import chunk
from atlas.rag.store import Store


def ingest(kb_path: Path, tickets_path: Path, store: Store) -> dict[str, int]:
    result = run_ingestion([MarkdownSource(kb_path), CsvSource(tickets_path)])
    chunks = [item for record in result.records for item in chunk(record)]
    store.upsert(chunks)
    removed = store.delete_except({item.id for item in chunks})
    return {
        "documents": len(result.records),
        "chunks": len(chunks),
        "removed": removed,
        "in_store": store.count(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, default=Path("data/kb"))
    parser.add_argument("--tickets", type=Path, default=Path("data/tickets.csv"))
    parser.add_argument("--store", default=None)
    args = parser.parse_args()
    print(json.dumps(ingest(args.kb, args.tickets, Store(args.store))))


if __name__ == "__main__":
    main()
