import logging

import atlas.rag.embed as embed_module
from atlas.ingest.schemas import CorpusRecord
from atlas.rag.chunk import chunk
from atlas.rag.store import Store


def fake_embed(texts):
    return [[1.0, 0.0] if "VPN" in text else [0.0, 1.0] for text in texts]


def test_store_upserts_filters_and_removes_stale_chunks(tmp_path):
    store = Store(str(tmp_path / "chroma"), embedder=fake_embed)
    records = [
        CorpusRecord(
            id="vpn",
            source="markdown",
            kind="document",
            title="VPN",
            text="VPN settings",
            metadata={"owner": "network"},
        ),
        CorpusRecord(
            id="old",
            source="markdown",
            kind="document",
            title="Old VPN",
            text="VPN old",
            metadata={"owner": "network", "status": "archived"},
        ),
        CorpusRecord(
            id="other",
            source="markdown",
            kind="document",
            title="Password",
            text="Password reset",
            metadata={"owner": "identity"},
        ),
    ]
    chunks = [item for record in records for item in chunk(record)]
    store.upsert(chunks)
    store.upsert(chunks)
    assert store.count() == 3
    assert [hit.chunk.metadata["doc_id"] for hit in store.search("VPN", k=3)] == [
        "vpn",
        "other",
    ]
    assert [
        hit.chunk.metadata["doc_id"]
        for hit in store.search("VPN", k=3, filters={"owner": "identity"})
    ] == ["other"]
    assert store.delete_except({"vpn:0"}) == 2
    assert store.count() == 1


def test_v2_hybrid_search_finds_exact_code_and_applies_filters(tmp_path):
    store = Store(str(tmp_path / "chroma"), embedder=fake_embed)
    records = [
        CorpusRecord(
            id="vpn",
            source="markdown",
            kind="document",
            title="VPN-619",
            text="VPN-619 means the firewall blocks UDP ports.",
            metadata={"owner": "network"},
        ),
        CorpusRecord(
            id="printer",
            source="markdown",
            kind="document",
            title="Printer",
            text="Printer is offline on the network.",
            metadata={"owner": "it"},
        ),
    ]
    store.upsert([item for record in records for item in chunk(record)])
    order = store.search_v2(
        "VPN-619",
        k=2,
        candidates=2,
        reranker=lambda _question, hits: hits,
    )
    assert order[0].chunk.metadata["doc_id"] == "vpn"
    filtered = store.search_v2(
        "network",
        k=2,
        candidates=2,
        filters={"owner": "network"},
        reranker=lambda _question, hits: hits,
    )
    assert all(hit.chunk.metadata["owner"] == "network" for hit in filtered)


def test_dense_filtered_search_returns_matching_records(tmp_path):
    store = Store(str(tmp_path / "chroma"), embedder=fake_embed)
    records = [
        CorpusRecord(
            id="finance",
            source="markdown",
            kind="document",
            title="Expense",
            text="Expense claims",
            metadata={"owner": "finance"},
        ),
        CorpusRecord(
            id="it",
            source="markdown",
            kind="document",
            title="VPN",
            text="VPN setup",
            metadata={"owner": "it"},
        ),
    ]
    store.upsert([item for record in records for item in chunk(record)])
    hits = store.search("Expense", filters={"owner": "finance"})
    assert [hit.chunk.metadata["doc_id"] for hit in hits] == ["finance"]


def test_filtered_search_logs_stages_without_query_content(tmp_path, caplog):
    store = Store(str(tmp_path / "chroma"), embedder=fake_embed)
    record = CorpusRecord(
        id="mfa",
        source="markdown",
        kind="document",
        title="MFA troubleshooting",
        text="MFA code not arriving",
        metadata={"owner": "it-ops"},
    )
    store.upsert(chunk(record))

    with caplog.at_level(logging.INFO):
        store.search_v2(
            "private search phrase",
            k=1,
            filters={"kind": "document", "owner": ["it-ops"]},
            rerank_enabled=False,
        )

    assert "Chroma filtered fetch completed" in caplog.text
    assert "dense candidate scoring completed" in caplog.text
    assert "BM25 index build completed" in caplog.text
    assert "BM25 retrieval completed" in caplog.text
    assert "hybrid retrieval completed" in caplog.text
    assert "private search phrase" not in caplog.text


def test_embedding_logs_inference_duration_without_text(monkeypatch, caplog):
    class FakeVectors:
        def tolist(self):
            return [[1.0, 0.0]]

    class FakeEmbeddingModel:
        def encode(self, texts, *, normalize_embeddings):
            assert normalize_embeddings
            return FakeVectors()

    monkeypatch.setattr(embed_module, "_model", lambda: FakeEmbeddingModel())
    with caplog.at_level(logging.INFO):
        embed_module.embed(["private search phrase"])

    assert "query embedding inference completed" in caplog.text
    assert "embedding generation completed" in caplog.text
    assert "private search phrase" not in caplog.text


def test_v2_owner_scope_filters_dense_and_bm25_candidates(tmp_path):
    store = Store(str(tmp_path / "chroma"), embedder=fake_embed)
    records = [
        CorpusRecord(
            id="finance",
            source="markdown",
            kind="document",
            title="Expense",
            text="Expense support information",
            metadata={"owner": "finance"},
        ),
        CorpusRecord(
            id="it",
            source="markdown",
            kind="document",
            title="VPN",
            text="VPN support information",
            metadata={"owner": "it-ops"},
        ),
        CorpusRecord(
            id="hr",
            source="markdown",
            kind="document",
            title="HR support",
            text="HR support information",
            metadata={"owner": "hr"},
        ),
    ]
    store.upsert([item for record in records for item in chunk(record)])

    hits = store.search_v2(
        "support information",
        k=3,
        candidates=3,
        filters={"owner": ["finance", "it-ops"]},
        rerank_enabled=False,
    )

    assert {hit.chunk.metadata["owner"] for hit in hits} == {"finance", "it-ops"}


def test_v2_pins_exact_ticket_id_matches(tmp_path):
    store = Store(str(tmp_path / "chroma"), embedder=fake_embed)
    records = [
        CorpusRecord(
            id="ticket:1601",
            source="csv",
            kind="ticket",
            title="Laptop fan noise",
            text="Laptop fan noise",
            metadata={"category": "hardware", "priority": "high"},
        ),
        CorpusRecord(
            id="ticket:1408",
            source="csv",
            kind="ticket",
            title="Invoice mismatch",
            text="Invoice mismatch",
            metadata={"category": "hardware", "priority": "medium"},
        ),
    ]
    store.upsert([item for record in records for item in chunk(record)])
    hits = store.search_v2(
        "What is the priority of ticket 1601?",
        k=2,
        candidates=2,
        filters={"category": "hardware"},
        rerank_enabled=False,
    )
    assert hits[0].chunk.metadata["doc_id"] == "ticket:1601"
