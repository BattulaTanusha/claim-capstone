from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from atlas.models import (
    AgentRun,
    Answer,
    AtlasError,
    Document,
    FatalError,
    InvalidAgentRun,
    InvalidAnswer,
    InvalidDocument,
    InvalidTicket,
    MemoryStore,
    RecoverableError,
    StoreUnavailable,
    Ticket,
    TicketNotFound,
    close_ticket,
    domain,
    make_ticket,
)

FIXED = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def test_ticket_defaults():
    t = Ticket(1, "VPN down")
    assert (t.priority, t.status, t.tags) == ("medium", "open", ())


def test_ticket_is_frozen():
    with pytest.raises(FrozenInstanceError):
        Ticket(1, "VPN down").title = "changed"  # type: ignore[misc]


def test_invalid_priority_raises():
    with pytest.raises(InvalidTicket, match="urgent"):
        Ticket(1, "VPN down", "urgent")  # type: ignore[arg-type]


def test_blank_title_raises():
    with pytest.raises(InvalidTicket):
        Ticket(1, "   ")


def test_invalid_status_raises():
    with pytest.raises(InvalidTicket, match="status"):
        Ticket(1, "VPN down", status="pending")  # type: ignore[arg-type]


def test_from_row_strips_and_converts():
    t = Ticket.from_row({"id": "42", "title": "  SSO loop ", "priority": "high"})
    assert (t.id, t.title, t.priority) == (42, "SSO loop", "high")


def test_from_row_bad_id_raises_invalid_ticket():
    with pytest.raises(InvalidTicket) as exc:
        Ticket.from_row({"id": "forty-two", "title": "x"})
    assert isinstance(exc.value.__cause__, ValueError)


def test_close_returns_new_ticket():
    t = Ticket(1, "VPN down")
    closed = t.close()
    assert closed.status == "closed" and t.status == "open"


def test_document_requires_text():
    with pytest.raises(InvalidDocument):
        Document("d1", "Runbook", "  ", "wiki")


@pytest.mark.parametrize(
    ("document_id", "title", "text", "source"),
    [
        (" ", "Runbook", "Steps", "wiki"),
        ("d1", " ", "Steps", "wiki"),
        ("d1", "Runbook", "Steps", " "),
    ],
)
def test_document_requires_identity_and_source(document_id, title, text, source):
    with pytest.raises(InvalidDocument):
        Document(document_id, title, text, source)


def test_answer_confidence_bounds():
    assert Answer("q?", "a", ("d1",), 0.9).citations == ("d1",)
    with pytest.raises(InvalidAnswer):
        Answer("q?", "a", confidence=1.5)


@pytest.mark.parametrize(
    ("question", "text", "citations"),
    [
        (" ", "answer", ()),
        ("question", " ", ()),
        ("question", "answer", (" ",)),
    ],
)
def test_answer_rejects_blank_content(question, text, citations):
    with pytest.raises(InvalidAnswer):
        Answer(question, text, citations)


def test_agent_run_defaults_to_running():
    run = AgentRun("run-1", "support-agent")
    assert run.status == "running"
    assert run.finished_at is None
    assert run.error is None


def test_agent_run_accepts_completed_and_failed_states():
    finished_at = FIXED
    succeeded = AgentRun(
        "run-1",
        "support-agent",
        "succeeded",
        started_at=FIXED,
        finished_at=finished_at,
    )
    failed = AgentRun(
        "run-2",
        "support-agent",
        "failed",
        started_at=FIXED,
        finished_at=finished_at,
        error="provider unavailable",
    )
    assert succeeded.finished_at == finished_at
    assert failed.error == "provider unavailable"


@pytest.mark.parametrize(
    ("run_id", "agent_name", "status", "finished_at", "error"),
    [
        (" ", "support-agent", "running", None, None),
        ("run-1", " ", "running", None, None),
        ("run-1", "support-agent", "unknown", None, None),
        ("run-1", "support-agent", "running", FIXED, None),
        ("run-1", "support-agent", "succeeded", None, None),
        ("run-1", "support-agent", "failed", FIXED, None),
        ("run-1", "support-agent", "succeeded", FIXED, "unexpected"),
        (
            "run-1",
            "support-agent",
            "succeeded",
            datetime(2026, 11, 19, 9, 0, tzinfo=UTC),
            None,
        ),
    ],
)
def test_agent_run_rejects_invalid_states(
    run_id, agent_name, status, finished_at, error
):
    with pytest.raises(InvalidAgentRun):
        AgentRun(
            run_id,
            agent_name,
            status,  # type: ignore[arg-type]
            finished_at=finished_at,
            error=error,
        )


def test_store_missing_raises_ticket_not_found():
    with pytest.raises(TicketNotFound) as exc:
        MemoryStore().get(7)
    assert exc.value.ticket_id == 7
    assert isinstance(exc.value, AtlasError)
    assert isinstance(exc.value, RecoverableError)


def test_fatal_store_error_is_not_recoverable():
    error = StoreUnavailable("database offline")
    assert isinstance(error, FatalError)
    assert not isinstance(error, RecoverableError)


def test_close_ticket_notifies_once():
    store, notifier = MemoryStore(), Mock()
    store.add(Ticket(42, "VPN down"))
    close_ticket(store, 42, notifier=notifier)
    notifier.send.assert_called_once_with("Ticket 42 closed")
    assert store.get(42).status == "closed"


def test_make_ticket_uses_clock(monkeypatch):
    monkeypatch.setattr(domain, "now", lambda: FIXED)
    assert make_ticket("x").created_at == FIXED