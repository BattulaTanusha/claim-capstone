import asyncio
import json
import time
from pathlib import Path
from threading import Event

from fastapi.testclient import TestClient

from atlas.agent.types import Call, Reply
from atlas.agents.crm import FakeCRM
from atlas.api.app import create_app
from atlas.chains.history import SessionHistoryStore
from atlas.ingest import IngestSettings
from atlas.llm.settings import LLMSettings
from atlas.rag.settings import RAGSettings

TOKEN = "team-api-token"
OTHER_TOKEN = "team-other-token"
GOAL = "Investigate ticket T-1042 and prepare a customer response."
EDITED_DRAFT = "Please enable UDP 500 and 4500 to restore the VPN connection."


class EmptyStore:
    def get_published(self, *args, **kwargs):
        return []

    def search_v2(self, *args, **kwargs):
        return []


class ScriptedTeamLLM:
    def __init__(self) -> None:
        self.routes = ["researcher", "resolver", "writer"]
        self.route_index = 0
        self.call_index = 0

    async def chat(self, messages, tools):
        system = str(messages[0]["content"])
        if "team supervisor" in system:
            route = self.routes[self.route_index]
            self.route_index += 1
            return self._call(
                "route_team",
                {"next": route, "why": "scripted API test"},
            )

        role = next(
            name for name in ("researcher", "resolver", "writer")
            if f"You are the {name.capitalize()}" in system
        )
        tool_messages = [
            message for message in messages if message.get("role") == "tool"
        ]
        if role == "researcher":
            if not tool_messages:
                return self._call("lookup_ticket", {"ticket_id": "T-1042"})
            if len(tool_messages) == 1:
                return self._call("search_kb", {"query": "VPN ticket fix"})
            return Reply("Ticket and VPN guidance research.", [], 3)
        if role == "resolver":
            if not tool_messages:
                return self._call("calculator", {"expression": "8*60-200"})
            return Reply("Enable UDP 500/4500; 280 minutes remain.", [], 3)
        if not tool_messages:
            return self._call(
                "draft_note",
                {
                    "ticket_id": "T-1042",
                    "text": "Please enable UDP 500 and 4500 on your router.",
                },
            )
        return Reply("Draft prepared.", [], 3)

    def _call(self, name: str, arguments: dict[str, object]) -> Reply:
        self.call_index += 1
        return Reply(
            None,
            [Call(f"api-call-{self.call_index}", name, json.dumps(arguments))],
            3,
        )


def make_app(
    tmp_path: Path,
    *,
    llm=None,
    crm: FakeCRM | None = None,
    rag_settings: RAGSettings | None = None,
):
    return create_app(
        IngestSettings(),
        llm_client=llm or ScriptedTeamLLM(),
        llm_settings=LLMSettings(model="fake"),
        telemetry_path=tmp_path / "telemetry.jsonl",
        bearer_token=TOKEN,
        rag_store=EmptyStore(),
        rag_settings=rag_settings,
        history_store=SessionHistoryStore(tmp_path / "history.sqlite3"),
        agent_checkpoint_db=tmp_path / "checkpoints.sqlite3",
        team_crm=crm or FakeCRM(tmp_path / "crm.sqlite3"),
    )


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def parse_events(body: str) -> list[tuple[str, dict[str, object]]]:
    events = []
    for frame in body.strip().split("\n\n"):
        lines = frame.splitlines()
        if lines and lines[0].startswith("event: "):
            events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events


def start_paused(client: TestClient, thread_id: str = "approval-1"):
    response = client.post(
        "/team/stream",
        json={"goal": GOAL, "thread_id": thread_id},
        headers=auth(),
    )
    assert response.status_code == 200
    events = parse_events(response.text)
    assert events[-1][0] == "interrupt"
    return events


def test_team_stream_authenticates_and_stops_at_pending_approval(tmp_path):
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, crm=crm)) as client:
        denied = client.post("/team/stream", json={"goal": GOAL})
        events = start_paused(client)

    assert denied.status_code == 401
    assert [name for name, _ in events if name in {"thread", "node", "note", "interrupt"}]
    assert events[-1][1]["thread_id"] == "approval-1"
    assert crm.get_note_count("T-1042") == 0


def test_pending_approval_is_retrieved_from_checkpoint(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        start_paused(client, "retrieve-me")
        response = client.get(
            "/team/retrieve-me/pending",
            headers=auth(),
        )

    assert response.status_code == 200
    assert response.json()["status"] == "awaiting_approval"
    assert response.json()["payload"]["ticket_id"] == "T-1042"
    assert response.json()["payload"]["thread_id"] == "retrieve-me"


def test_team_endpoints_reject_missing_authentication(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        start_paused(client, "auth-required")
        pending = client.get("/team/auth-required/pending")
        resume = client.post(
            "/team/auth-required/resume",
            json={"decision": "approve"},
        )

    assert pending.status_code == 401
    assert resume.status_code == 401


def test_thread_is_not_visible_or_resumable_to_another_user(tmp_path):
    rag_settings = RAGSettings(
        token_owner_scopes=(
            (TOKEN, ("owner-a",)),
            (OTHER_TOKEN, ("owner-b",)),
        )
    )
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, rag_settings=rag_settings, crm=crm)) as client:
        start_paused(client, "private-thread")
        pending = client.get(
            "/team/private-thread/pending",
            headers=auth(OTHER_TOKEN),
        )
        resume = client.post(
            "/team/private-thread/resume",
            json={"decision": "approve"},
            headers=auth(OTHER_TOKEN),
        )

    assert pending.status_code == 404
    assert resume.status_code == 404
    assert crm.get_note_count("T-1042") == 0


def test_approve_resumes_graph_and_write_node_updates_fake_crm(tmp_path):
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, crm=crm)) as client:
        start_paused(client, "approve-thread")
        response = client.post(
            "/team/approve-thread/resume",
            json={"decision": "approve"},
            headers=auth(),
        )

    assert response.status_code == 200
    events = parse_events(response.text)
    assert events[-1][0] == "stop"
    assert events[-1][1]["status"] == "written"
    assert crm.get_note_count("T-1042") == 1
    assert crm.get_notes("T-1042")[0]["content"] == (
        "Please enable UDP 500 and 4500 on your router."
    )


def test_edit_and_approve_sends_edited_draft_to_crm(tmp_path):
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, crm=crm)) as client:
        start_paused(client, "edit-thread")
        response = client.post(
            "/team/edit-thread/resume",
            json={"decision": "edit_and_approve", "draft": EDITED_DRAFT},
            headers=auth(),
        )

    assert response.status_code == 200
    assert crm.get_notes("T-1042")[0]["content"] == EDITED_DRAFT


def test_rejection_resumes_without_writing_to_crm(tmp_path):
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, crm=crm)) as client:
        start_paused(client, "reject-thread")
        response = client.post(
            "/team/reject-thread/resume",
            json={"decision": "reject", "reason": "Needs revision"},
            headers=auth(),
        )

    assert response.status_code == 200
    events = parse_events(response.text)
    assert events[-1][0] == "stop"
    assert events[-1][1]["status"] == "rejected"
    assert "Needs revision" in events[-1][1]["answer"]
    assert crm.get_notes("T-1042") == []


def test_duplicate_resume_is_rejected_after_completion(tmp_path):
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, crm=crm)) as client:
        start_paused(client, "duplicate-thread")
        first = client.post(
            "/team/duplicate-thread/resume",
            json={"decision": "approve"},
            headers=auth(),
        )
        second = client.post(
            "/team/duplicate-thread/resume",
            json={"decision": "approve"},
            headers=auth(),
        )

    assert first.status_code == 200
    assert second.status_code == 409
    assert crm.get_note_count("T-1042") == 1


def test_concurrent_resume_is_rejected_while_first_is_running(tmp_path):
    class SlowCRM(FakeCRM):
        def create_note(self, ticket_id, content, idempotency_key):
            time.sleep(0.4)
            return super().create_note(ticket_id, content, idempotency_key)

    crm = SlowCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, crm=crm)) as client:
        start_paused(client, "concurrent-thread")
        with client.stream(
            "POST",
            "/team/concurrent-thread/resume",
            json={"decision": "approve"},
            headers=auth(),
        ) as first:
            lines = iter(first.iter_lines())
            assert next(lines) == "event: thread"
            second = client.post(
                "/team/concurrent-thread/resume",
                json={"decision": "approve"},
                headers=auth(),
            )
            first_lines = list(lines)

    assert second.status_code == 409
    assert any(line == "event: stop" for line in first_lines)
    assert crm.get_note_count("T-1042") == 1


def test_resume_requires_a_pending_interrupt(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        start_paused(client, "completed-thread")
        approved = client.post(
            "/team/completed-thread/resume",
            json={"decision": "reject", "reason": "done"},
            headers=auth(),
        )
        duplicate = client.post(
            "/team/completed-thread/resume",
            json={"decision": "approve"},
            headers=auth(),
        )

    assert approved.status_code == 200
    assert duplicate.status_code == 409


def test_invalid_resume_data_is_rejected_before_streaming(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        start_paused(client, "invalid-decision")
        response = client.post(
            "/team/invalid-decision/resume",
            json={"decision": "edit_and_approve"},
            headers=auth(),
        )

    assert response.status_code == 422


def test_rejected_resume_does_not_call_crm_write(tmp_path):
    class CountingCRM(FakeCRM):
        writes = 0

        def create_note(self, ticket_id, content, idempotency_key):
            self.writes += 1
            return super().create_note(ticket_id, content, idempotency_key)

    crm = CountingCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, crm=crm)) as client:
        start_paused(client, "no-write-thread")
        response = client.post(
            "/team/no-write-thread/resume",
            json={"decision": "reject", "reason": "No changes"},
            headers=auth(),
        )

    assert response.status_code == 200
    assert crm.writes == 0
    assert crm.get_note_count("T-1042") == 0


def test_team_status_returns_pending_approval_and_authenticates(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        start_paused(client, "status-pending")
        status_response = client.get(
            "/team/status-pending/status",
            headers=auth(),
        )
        denied = client.get("/team/status-pending/status")

    assert status_response.status_code == 200
    assert status_response.json()["status"] == "awaiting_approval"
    assert status_response.json()["thread_id"] == "status-pending"
    assert denied.status_code == 401


def test_team_status_reports_completed_workflow(tmp_path):
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    with TestClient(make_app(tmp_path, crm=crm)) as client:
        start_paused(client, "status-complete")
        client.post(
            "/team/status-complete/resume",
            json={"decision": "approve"},
            headers=auth(),
        )
        completed = client.get(
            "/team/status-complete/status",
            headers=auth(),
        )

    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"
    assert "Note added" in completed.json()["answer"]


def test_team_status_reports_rejected_workflow(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        start_paused(client, "status-rejected")
        client.post(
            "/team/status-rejected/resume",
            json={"decision": "reject", "reason": "Not ready"},
            headers=auth(),
        )
        rejected = client.get(
            "/team/status-rejected/status",
            headers=auth(),
        )

    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["rejection_reason"] == "Not ready"


def test_team_status_enforces_thread_ownership(tmp_path):
    rag_settings = RAGSettings(
        token_owner_scopes=(
            (TOKEN, ("owner-a",)),
            (OTHER_TOKEN, ("owner-b",)),
        )
    )
    with TestClient(make_app(tmp_path, rag_settings=rag_settings)) as client:
        start_paused(client, "status-private")
        response = client.get(
            "/team/status-private/status",
            headers=auth(OTHER_TOKEN),
        )

    assert response.status_code == 404


def test_team_pending_approval_recovers_after_application_restart(tmp_path):
    crm_path = tmp_path / "crm.sqlite3"
    checkpoint_path = tmp_path / "checkpoints.sqlite3"
    crm = FakeCRM(crm_path)

    with TestClient(
        make_app(tmp_path, crm=crm)
    ) as client:
        start_paused(client, "restart-pending")
        pending_before_restart = client.get(
            "/team/restart-pending/pending",
            headers=auth(),
        )

    assert pending_before_restart.status_code == 200
    assert FakeCRM(crm_path).get_note_count("T-1042") == 0

    with TestClient(
        make_app(tmp_path, crm=FakeCRM(crm_path))
    ) as restarted_client:
        recovered = restarted_client.get(
            "/team/restart-pending/pending",
            headers=auth(),
        )
        resumed = restarted_client.post(
            "/team/restart-pending/resume",
            json={"decision": "approve"},
            headers=auth(),
        )
        status_response = restarted_client.get(
            "/team/restart-pending/status",
            headers=auth(),
        )

    persisted_crm = FakeCRM(crm_path)
    assert recovered.status_code == 200
    assert recovered.json()["payload"]["thread_id"] == "restart-pending"
    assert recovered.json()["payload"]["draft"] == (
        "Please enable UDP 500 and 4500 on your router."
    )
    assert resumed.status_code == 200
    assert status_response.json()["status"] == "completed"
    assert persisted_crm.get_note_count("T-1042") == 1
    assert persisted_crm.get_notes("T-1042")[0]["content"] == (
        "Please enable UDP 500 and 4500 on your router."
    )
    assert checkpoint_path.exists()


def test_team_stream_disconnect_can_retrieve_status_without_restarting(
    tmp_path,
):
    class SlowSupervisorLLM(ScriptedTeamLLM):
        started = Event()
        cancelled = Event()

        def __init__(self) -> None:
            super().__init__()
            self.supervisor_calls = 0

        async def chat(self, messages, tools):
            if "team supervisor" in str(messages[0]["content"]):
                self.supervisor_calls += 1
                self.started.set()
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            return await super().chat(messages, tools)

    llm = SlowSupervisorLLM()
    app = make_app(tmp_path, llm=llm)
    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/team/stream",
            json={"goal": GOAL, "thread_id": "team-disconnect"},
            headers=auth(),
        ) as stream:
            lines = iter(stream.iter_lines())
            assert next(lines) == "event: thread"
            assert llm.started.wait(timeout=2)

        assert llm.cancelled.wait(timeout=3)
        status_response = client.get(
            "/team/team-disconnect/status",
            headers=auth(),
        )

    assert status_response.status_code == 200
    assert status_response.json()["status"] == "interrupted"
    assert llm.supervisor_calls == 1
    assert FakeCRM(tmp_path / "crm.sqlite3").get_note_count("T-1042") == 0
