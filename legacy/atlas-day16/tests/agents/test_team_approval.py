import asyncio
import json
from contextlib import asynccontextmanager
from functools import wraps

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from atlas.agent.loop import Budget
from atlas.agent.tools import build_tools
from atlas.agent.types import Call, Reply
from atlas.agents.crm import FakeCRM
from atlas.agents.team import (
    SPECIALISTS,
    _write_note,
    build_team,
    initial_team_state,
    team_config,
)

GOAL = "Investigate ticket T-1042, recommend a fix, and draft a response."
ORIGINAL_DRAFT = "Please enable UDP 500 and 4500 on your router."
EDITED_DRAFT = "Please allow UDP 500 and 4500 on the router to restore VPN access."


def run_async(test):
    @wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return wrapper


class EmptyStore:
    def get_published(self, *args, **kwargs):
        return []

    def search_v2(self, *args, **kwargs):
        return []


class ApprovalLLM:
    def __init__(self):
        self.routes = ["researcher", "resolver", "writer"]
        self.route_index = 0
        self.call_index = 0

    async def chat(self, messages, tools):
        system = str(messages[0]["content"])
        if "team supervisor" in system:
            route = self.routes[self.route_index]
            self.route_index += 1
            return Reply(
                None,
                [
                    Call(
                        f"route-{self.route_index}",
                        "route_team",
                        json.dumps({"next": route, "why": "scripted"}),
                    )
                ],
                2,
            )

        role = next(
            role
            for role in SPECIALISTS
            if f"You are the {role.capitalize()}" in system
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
            return Reply("Resolution: enable UDP 500/4500; 280 minutes remain.", [], 3)
        if not tool_messages:
            return self._call(
                "draft_note",
                {"ticket_id": "T-1042", "text": ORIGINAL_DRAFT},
            )
        return Reply("Draft prepared.", [], 3)

    def _call(self, name, arguments):
        self.call_index += 1
        return Reply(
            None,
            [Call(f"tool-{self.call_index}", name, json.dumps(arguments))],
            3,
        )


class Ticket1415WriterLLM:
    def __init__(
        self,
        draft_args: dict[str, str] | None = None,
        *,
        call_draft: bool = True,
    ):
        self.routes = ["researcher", "resolver", "writer"]
        self.route_index = 0
        self.call_index = 0
        self.call_draft = call_draft
        self.draft_args = draft_args or {
            "ticket_id": "T-1415",
            "text": "We identified the VPN disconnect issue and recommend updating the network adapter.",
        }
        self.writer_call_args: dict[str, str] | None = None
        self.writer_tool_names: tuple[str, ...] = ()
        self.writer_task = ""
        self.writer_tool_observations: list[str] = []

    async def chat(self, messages, tools):
        system = str(messages[0]["content"])
        if "team supervisor" in system:
            route = self.routes[self.route_index]
            self.route_index += 1
            return self._call(
                "route_team",
                {"next": route, "why": "scripted ticket T-1415 workflow"},
            )

        role = next(
            name
            for name in SPECIALISTS
            if f"You are the {name.capitalize()}" in system
        )
        tool_messages = [
            message for message in messages if message.get("role") == "tool"
        ]
        if role == "researcher":
            if not tool_messages:
                return self._call("lookup_ticket", {"ticket_id": "T-1415"})
            if len(tool_messages) == 1:
                return self._call("search_kb", {"query": "VPN disconnect"})
            return Reply("Research finding: the VPN disconnects periodically.", [], 3)
        if role == "resolver":
            if not tool_messages:
                return self._call("calculator", {"expression": "60-15"})
            return Reply("Resolution finding: review the VPN adapter settings.", [], 3)

        self.writer_tool_names = tuple(
            item["function"]["name"] for item in tools
        )
        if tool_messages:
            self.writer_tool_observations.extend(
                str(message.get("content", "")) for message in tool_messages
            )
            return Reply("Draft preparation attempt completed.", [], 3)
        self.writer_task = str(messages[-1]["content"])
        if not self.call_draft:
            return Reply("The proposed response is ready.", [], 3)
        return self._call("draft_note", self.draft_args)

    def _call(self, name, arguments):
        self.call_index += 1
        if name == "draft_note":
            self.writer_call_args = dict(arguments)
        return Reply(
            None,
            [Call(f"ticket-1415-call-{self.call_index}", name, json.dumps(arguments))],
            3,
        )


def tools():
    return build_tools(EmptyStore())


@asynccontextmanager
async def paused_workflow(tmp_path, *, database_name="checkpoints.sqlite3", crm=None):
    actual_crm = crm or FakeCRM(tmp_path / "crm.sqlite3")
    async with AsyncSqliteSaver.from_conn_string(
        str(tmp_path / database_name)
    ) as saver:
        await saver.setup()
        budget = Budget()
        config = team_config("approval-thread", budget)
        graph = build_team(
            ApprovalLLM(),
            tools(),
            budget,
            checkpointer=saver,
            crm=actual_crm,
        )
        output = await graph.ainvoke(initial_team_state(GOAL), config)
        yield graph, config, output, actual_crm, saver


def interrupt_payload(output):
    assert "__interrupt__" in output
    return output["__interrupt__"][0].value


@run_async
async def test_approval_gate_pauses_execution(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, output, crm, _):
        assert interrupt_payload(output)["draft"] == ORIGINAL_DRAFT
        snapshot = await graph.aget_state(config)
        assert snapshot.next == ("approval_gate",)
        assert snapshot.values["workflow_status"] == "awaiting_approval"
        assert crm.get_note_count("T-1042") == 0


@run_async
async def test_interrupt_payload_contains_exact_approval_fields(tmp_path):
    async with paused_workflow(tmp_path) as (_, config, output, _, _):
        payload = interrupt_payload(output)

    assert payload == {
        "action_type": "crm.create_note",
        "ticket_id": "T-1042",
        "action_summary": "Add a customer note to ticket T-1042",
        "draft": ORIGINAL_DRAFT,
        "supporting_evidence": [
            {"by": "researcher", "text": "Ticket and VPN guidance research."},
            {
                "by": "resolver",
                "text": "Resolution: enable UDP 500/4500; 280 minutes remain.",
            },
        ],
        "thread_id": config["configurable"]["thread_id"],
    }


@run_async
async def test_crm_is_unchanged_before_approval(tmp_path):
    async with paused_workflow(tmp_path) as (_, _, _, crm, _):
        assert crm.get_notes("T-1042") == []
        assert crm.get_note_count("T-1042") == 0


@run_async
async def test_approval_writes_the_approved_draft_once(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, _, crm, _):
        result = await graph.ainvoke(
            Command(resume={"decision": "approve"}),
            config,
        )

    notes = crm.get_notes("T-1042")
    assert result["workflow_status"] == "written"
    assert result["write_result"]["content"] == ORIGINAL_DRAFT
    assert len(notes) == 1
    assert crm.get_note_count("T-1042") == 1


@run_async
async def test_edit_and_approve_writes_the_edited_draft(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, _, crm, _):
        result = await graph.ainvoke(
            Command(resume={
                "decision": "edit_and_approve",
                "draft": EDITED_DRAFT,
            }),
            config,
        )

    assert result["draft"] == EDITED_DRAFT
    assert crm.get_notes("T-1042")[0]["content"] == EDITED_DRAFT
    assert crm.get_note_count("T-1042") == 1


@run_async
async def test_approve_with_edited_draft_uses_the_edit(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, _, crm, _):
        await graph.ainvoke(
            Command(resume={"decision": "approve", "draft": EDITED_DRAFT}),
            config,
        )

    assert crm.get_notes("T-1042")[0]["content"] == EDITED_DRAFT


@run_async
async def test_rejection_prevents_crm_write(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, _, crm, _):
        result = await graph.ainvoke(
            Command(resume={"decision": "reject", "reason": "Needs revision"}),
            config,
        )

    assert result["workflow_status"] == "rejected"
    assert crm.get_note_count("T-1042") == 0
    assert crm.get_notes("T-1042") == []


@run_async
async def test_rejection_reason_is_preserved(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, _, crm, _):
        result = await graph.ainvoke(
            Command(resume={"decision": "reject", "reason": "Contains jargon"}),
            config,
        )

    assert result["rejection_reason"] == "Contains jargon"
    assert result["stop_reason"] == "rejected: Contains jargon"
    assert "Contains jargon" in result["answer"]
    assert crm.get_note_count("T-1042") == 0


@run_async
async def test_duplicate_resume_does_not_create_duplicate_notes(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, _, crm, _):
        await graph.ainvoke(Command(resume={"decision": "approve"}), config)
        assert crm.get_note_count("T-1042") == 1
        repeated = await graph.ainvoke(
            Command(resume={"decision": "approve"}),
            config,
        )

    assert repeated["workflow_status"] == "written"
    assert crm.get_note_count("T-1042") == 1


@run_async
async def test_unanswered_approval_remains_paused(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, _, crm, _):
        snapshot = await graph.aget_state(config)

    assert snapshot.next == ("approval_gate",)
    assert snapshot.values["workflow_status"] == "awaiting_approval"
    assert crm.get_note_count("T-1042") == 0


@run_async
async def test_approval_gate_has_no_crm_side_effects(tmp_path):
    async with paused_workflow(tmp_path) as (_, _, output, crm, _):
        assert interrupt_payload(output)["action_type"] == "crm.create_note"
        assert crm.get_note_count("T-1042") == 0


@run_async
async def test_pending_approval_survives_graph_and_saver_reconstruction(tmp_path):
    crm = FakeCRM(tmp_path / "persistent-crm.sqlite3")
    checkpoint_path = tmp_path / "restart.sqlite3"
    config = team_config("restart-approval")

    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        await saver.setup()
        graph = build_team(
            ApprovalLLM(), tools(), checkpointer=saver, crm=crm
        )
        output = await graph.ainvoke(initial_team_state(GOAL), config)
        assert interrupt_payload(output)["thread_id"] == "restart-approval"
        assert crm.get_note_count("T-1042") == 0

    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path)) as saver:
        await saver.setup()
        rebuilt = build_team(
            ApprovalLLM(), tools(), checkpointer=saver, crm=crm
        )
        result = await rebuilt.ainvoke(
            Command(resume={"decision": "approve"}),
            config,
        )

    assert result["workflow_status"] == "written"
    assert crm.get_note_count("T-1042") == 1


@run_async
async def test_sqlite_checkpoint_preserves_pending_approval(tmp_path):
    async with paused_workflow(tmp_path) as (graph, config, _, crm, _):
        snapshot = await graph.aget_state(config)
        pending = snapshot.values["pending_write"]

    assert pending == {
        "action_type": "crm.create_note",
        "ticket_id": "T-1042",
        "action_summary": "Add a customer note to ticket T-1042",
    }
    assert snapshot.values["draft"] == ORIGINAL_DRAFT
    assert snapshot.next == ("approval_gate",)
    assert crm.get_note_count("T-1042") == 0


@run_async
async def test_ticket_1415_writer_draft_reaches_approval_with_research_and_resolution(
    tmp_path,
):
    llm = Ticket1415WriterLLM()
    crm = FakeCRM(tmp_path / "ticket-1415-crm.sqlite3")
    async with AsyncSqliteSaver.from_conn_string(
        str(tmp_path / "ticket-1415-checkpoints.sqlite3")
    ) as saver:
        await saver.setup()
        graph = build_team(llm, tools(), checkpointer=saver, crm=crm)
        config = team_config("ticket-1415-writer")
        result = await graph.ainvoke(
            initial_team_state(
                "Investigate ticket 1415 regarding VPN disconnections occurring "
                "every hour. Find ticket details, search the knowledge base, "
                "analyse the cause, and prepare a customer-facing resolution "
                "note with supporting evidence for approval."
            ),
            config,
        )

    payload = interrupt_payload(result)
    assert payload["ticket_id"] == "T-1415"
    assert payload["draft"] == llm.draft_args["text"]
    assert [item["by"] for item in payload["supporting_evidence"]] == [
        "researcher",
        "resolver",
    ]
    assert llm.writer_call_args == {
        "ticket_id": "T-1415",
        "text": llm.draft_args["text"],
    }
    assert "researcher:" in llm.writer_task
    assert "resolver:" in llm.writer_task
    assert llm.writer_tool_names == ("draft_note",)
    assert "Draft prepared for T-1415; it has not been sent." in (
        llm.writer_tool_observations
    )
    assert crm.get_notes("T-1415") == []
    assert crm.get_note_count("T-1415") == 0


@run_async
async def test_ticket_1415_writer_accepts_case_insensitive_same_ticket_id(
    tmp_path,
):
    llm = Ticket1415WriterLLM(
        {
            "ticket_id": "t-1415",
            "text": "We identified the VPN disconnect issue and recommend updating the network adapter.",
        }
    )
    crm = FakeCRM(tmp_path / "ticket-1415-case-crm.sqlite3")
    async with AsyncSqliteSaver.from_conn_string(
        str(tmp_path / "ticket-1415-case-checkpoints.sqlite3")
    ) as saver:
        await saver.setup()
        graph = build_team(llm, tools(), checkpointer=saver, crm=crm)
        result = await graph.ainvoke(
            initial_team_state(
                "Investigate ticket T-1415 and draft a customer response."
            ),
            team_config("ticket-1415-case-writer"),
        )

    payload = interrupt_payload(result)
    assert payload["ticket_id"] == "T-1415"
    assert payload["draft"] == llm.draft_args["text"]
    assert "Draft prepared for t-1415; it has not been sent." in (
        llm.writer_tool_observations
    )
    assert crm.get_note_count("T-1415") == 0


@pytest.mark.parametrize(
    (
        "draft_args",
        "expected_diagnostic",
        "expected_observation",
        "expected_validation_field",
    ),
    [
        (
            {
                "ticket_id": "1415",
                "text": "This response is long enough to pass the text length check.",
            },
            "draft_tool_arguments_rejected",
            "Bad arguments:",
            "ticket_id",
        ),
        (
            {
                "ticket_id": "T-1416",
                "text": "This response belongs to a different ticket and must not proceed.",
            },
            "draft_ticket_mismatch",
            "Draft prepared for T-1416;",
            "none",
        ),
        (
            {"ticket_id": "T-1415", "text": "Short"},
            "draft_tool_arguments_rejected",
            "Bad arguments:",
            "text",
        ),
    ],
)
@run_async
async def test_invalid_ticket_1415_writer_draft_fails_safely(
    tmp_path,
    caplog,
    draft_args,
    expected_diagnostic,
    expected_observation,
    expected_validation_field,
):
    llm = Ticket1415WriterLLM(draft_args)
    crm = FakeCRM(tmp_path / "invalid-ticket-1415-crm.sqlite3")
    async with AsyncSqliteSaver.from_conn_string(
        str(tmp_path / "invalid-ticket-1415-checkpoints.sqlite3")
    ) as saver:
        await saver.setup()
        graph = build_team(llm, tools(), checkpointer=saver, crm=crm)
        result = await graph.ainvoke(
            initial_team_state(
                "Investigate ticket T-1415 and draft a customer response."
            ),
            team_config("invalid-ticket-1415-writer"),
        )

    assert "__interrupt__" not in result
    assert result["workflow_status"] == "failed"
    assert result["stop_reason"] == "draft_missing"
    assert any(
        observation.startswith(expected_observation)
        for observation in llm.writer_tool_observations
    )
    assert f"diagnostic={expected_diagnostic}" in caplog.text
    assert f"validation_fields={expected_validation_field}" in caplog.text
    assert draft_args["text"] not in caplog.text
    assert "T-1415" not in caplog.text
    assert "T-1416" not in caplog.text
    assert crm.get_notes("T-1415") == []
    assert crm.get_note_count("T-1415") == 0


@run_async
async def test_writer_without_draft_tool_call_fails_with_safe_diagnostic(
    tmp_path, caplog
):
    llm = Ticket1415WriterLLM(call_draft=False)
    crm = FakeCRM(tmp_path / "missing-writer-call-crm.sqlite3")
    async with AsyncSqliteSaver.from_conn_string(
        str(tmp_path / "missing-writer-call-checkpoints.sqlite3")
    ) as saver:
        await saver.setup()
        graph = build_team(llm, tools(), checkpointer=saver, crm=crm)
        result = await graph.ainvoke(
            initial_team_state(
                "Investigate ticket T-1415 and draft a customer response."
            ),
            team_config("missing-writer-call"),
        )

    assert "__interrupt__" not in result
    assert result["workflow_status"] == "failed"
    assert "diagnostic=draft_tool_not_called" in caplog.text
    assert "draft_tool_calls=0" in caplog.text
    assert crm.get_note_count("T-1415") == 0


@run_async
async def test_write_node_rejects_unapproved_state(tmp_path):
    crm = FakeCRM(tmp_path / "guard-crm.sqlite3")
    state = initial_team_state(GOAL)
    state.update(
        approved=False,
        draft=ORIGINAL_DRAFT,
        pending_write={
            "action_type": "crm.create_note",
            "ticket_id": "T-1042",
            "action_summary": "Add note",
        },
    )
    with pytest.raises(PermissionError, match="without approval"):
        await _write_note(
            state,
            {"configurable": {"thread_id": "guarded-write"}},
            crm,
        )

    assert crm.get_note_count("T-1042") == 0


@run_async
async def test_failed_crm_write_can_retry_without_duplicate_notes(tmp_path):
    class CommitThenFailCRM(FakeCRM):
        attempts = 0

        def create_note(self, ticket_id, content, idempotency_key):
            self.attempts += 1
            result = super().create_note(ticket_id, content, idempotency_key)
            if self.attempts == 1:
                raise OSError("simulated failure after commit")
            return result

    crm = CommitThenFailCRM(tmp_path / "retry-crm.sqlite3")
    async with paused_workflow(tmp_path, crm=crm) as (graph, config, _, _, _):
        with pytest.raises(OSError, match="after commit"):
            await graph.ainvoke(
                Command(resume={"decision": "approve"}),
                config,
            )
        assert crm.get_note_count("T-1042") == 1
        result = await graph.ainvoke(None, config)

    assert result["workflow_status"] == "written"
    assert crm.attempts == 2
    assert crm.get_note_count("T-1042") == 1
    assert crm.get_notes("T-1042")[0]["content"] == ORIGINAL_DRAFT


def test_fake_crm_persists_notes_and_returns_existing_idempotent_result(tmp_path):
    database = tmp_path / "crm.sqlite3"
    first_client = FakeCRM(database)
    first = first_client.create_note("T-1042", ORIGINAL_DRAFT, "thread:note")
    restarted_client = FakeCRM(database)
    repeated = restarted_client.create_note(
        "T-1042", "Different content is ignored", "thread:note"
    )

    assert repeated == first
    assert restarted_client.get_note_count("T-1042") == 1
    assert restarted_client.get_notes("T-1042") == [first]
