"""Domain models and operations for tickets and knowledge answers."""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import count
from typing import Literal, Protocol

type Priority = Literal["low", "medium", "high"]
type Status = Literal["open", "closed"]
type AgentRunStatus = Literal["running", "succeeded", "failed"]


# ---------- errors ----------
class AtlasError(Exception):
    """Base for everything Atlas raises on purpose."""


class RecoverableError(AtlasError):
    """The caller can retry or correct the input."""


class FatalError(AtlasError):
    """The application cannot continue without intervention."""


class TicketError(AtlasError): ...


class InvalidTicket(TicketError, RecoverableError): ...


class TicketNotFound(TicketError, RecoverableError):
    def __init__(self, ticket_id: int) -> None:
        super().__init__(f"ticket {ticket_id} not found")
        self.ticket_id = ticket_id


class StoreUnavailable(FatalError): ...


class InvalidDocument(RecoverableError): ...


class InvalidAnswer(RecoverableError): ...


class InvalidAgentRun(RecoverableError): ...


# ---------- helpers ----------
def now() -> datetime:
    return datetime.now(UTC)


def parse_priority(value: str) -> Priority:
    match value:
        case "low" | "medium" | "high":
            return value
        case _:
            raise InvalidTicket(f"bad priority: {value!r}")


# ---------- models ----------
@dataclass(frozen=True, slots=True)
class Ticket:
    id: int
    title: str
    priority: Priority = "medium"
    status: Status = "open"
    tags: tuple[str, ...] = ()
    created_at: datetime | None = field(default_factory=now)

    def __post_init__(self) -> None:
        if self.id <= 0:
            raise InvalidTicket(f"id must be positive: {self.id}")
        if not self.title.strip():
            raise InvalidTicket("title must not be blank")
        parse_priority(self.priority)  # hints are not enforced at runtime
        if self.status not in ("open", "closed"):
            raise InvalidTicket(f"bad status: {self.status!r}")

    @classmethod
    def from_row(cls, row: dict[str, str]) -> "Ticket":
        try:
            ticket_id = int(row["id"])
            title = row["title"].strip()
        except (KeyError, ValueError) as e:
            raise InvalidTicket(f"bad row: {row!r}") from e
        return cls(ticket_id, title, parse_priority(row.get("priority", "medium")))

    def close(self) -> "Ticket":
        return replace(self, status="closed")


@dataclass(frozen=True, slots=True)
class Document:
    id: str
    title: str
    text: str
    source: str

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise InvalidDocument("document id must not be blank")
        if not self.title.strip():
            raise InvalidDocument("document title must not be blank")
        if not self.text.strip():
            raise InvalidDocument(f"document {self.id} has no text")
        if not self.source.strip():
            raise InvalidDocument("document source must not be blank")


@dataclass(frozen=True, slots=True)
class Answer:
    question: str
    text: str
    citations: tuple[str, ...] = ()
    confidence: float = 0.0

    def __post_init__(self) -> None:
        if not self.question.strip():
            raise InvalidAnswer("question must not be blank")
        if not self.text.strip():
            raise InvalidAnswer("answer text must not be blank")
        if any(not citation.strip() for citation in self.citations):
            raise InvalidAnswer("citations must not be blank")
        if not 0.0 <= self.confidence <= 1.0:
            raise InvalidAnswer(f"confidence out of range: {self.confidence}")


@dataclass(frozen=True, slots=True)
class AgentRun:
    id: str
    agent_name: str
    status: AgentRunStatus = "running"
    started_at: datetime = field(default_factory=now)
    finished_at: datetime | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise InvalidAgentRun("run id must not be blank")
        if not self.agent_name.strip():
            raise InvalidAgentRun("agent name must not be blank")
        if self.status not in ("running", "succeeded", "failed"):
            raise InvalidAgentRun(f"bad status: {self.status!r}")
        if self.status == "running" and self.finished_at is not None:
            raise InvalidAgentRun("running agent run must not have a finish time")
        if self.status != "running" and self.finished_at is None:
            raise InvalidAgentRun("completed agent run must have a finish time")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise InvalidAgentRun("agent run cannot finish before it starts")
        if self.status == "failed" and not (self.error and self.error.strip()):
            raise InvalidAgentRun("failed agent run must include an error")
        if self.status != "failed" and self.error is not None:
            raise InvalidAgentRun("only failed agent runs may include an error")


# ---------- storage ----------
class TicketStore(Protocol):
    def get(self, ticket_id: int) -> Ticket: ...
    def add(self, ticket: Ticket) -> None: ...


class Notifier(Protocol):
    def send(self, msg: str) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self._data: dict[int, Ticket] = {}

    def get(self, ticket_id: int) -> Ticket:
        try:
            return self._data[ticket_id]
        except KeyError:
            raise TicketNotFound(ticket_id) from None

    def add(self, ticket: Ticket) -> None:
        self._data[ticket.id] = ticket


def close_ticket(
    store: TicketStore, ticket_id: int, notifier: Notifier | None = None
) -> Ticket:
    closed = store.get(ticket_id).close()
    store.add(closed)
    if notifier is not None:
        notifier.send(f"Ticket {ticket_id} closed")
    return closed


_ids = count(1)


def make_ticket(title: str, priority: Priority = "medium") -> Ticket:
    return Ticket(next(_ids), title, priority, created_at=now())