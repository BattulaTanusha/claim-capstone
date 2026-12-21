import pytest

from atlas.ingest.schemas import CorpusRecord
from atlas.rag.chunk import chunk


def test_chunk_preserves_section_context_and_overlap():
    record = CorpusRecord(
        id="kb:vpn#1",
        source="markdown",
        kind="document",
        title="Troubleshooting",
        text="one two three four five six seven",
        metadata={"path": "data/kb/vpn-setup.md", "owner": "it-ops"},
    )
    chunks = chunk(record, size=4, overlap=1)
    assert [item.id for item in chunks] == ["kb:vpn#1:0", "kb:vpn#1:1"]
    assert chunks[0].text == "Vpn Setup > Troubleshooting\none two three four"
    assert chunks[1].text.endswith("four five six seven")
    assert chunks[0].metadata["owner"] == "it-ops"
    assert chunks == chunk(record, size=4, overlap=1)


def test_chunk_rejects_invalid_overlap():
    record = CorpusRecord(
        id="1", source="api", kind="ticket", title="Test", text="text"
    )
    with pytest.raises(ValueError):
        chunk(record, size=4, overlap=4)


def test_ticket_chunk_includes_lookup_fields():
    record = CorpusRecord(
        id="ticket:1601",
        source="csv",
        kind="ticket",
        title="Laptop fan noise",
        text="Laptop fan noise",
        metadata={
            "category": "hardware",
            "priority": "high",
            "status": "closed",
            "tags": "laptop;invoice",
        },
    )
    result = chunk(record)[0].text
    assert "Ticket ID: 1601" in result
    assert "Category: hardware" in result
    assert "Priority: high" in result
    assert "Status: closed" in result
