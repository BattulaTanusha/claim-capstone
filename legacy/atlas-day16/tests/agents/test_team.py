import asyncio
import json
from functools import wraps

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from atlas.agent.loop import Budget
from atlas.agent.tools import build_tools, dispatch
from atlas.agent.types import Call, Reply
from atlas.agents.crm import FakeCRM
from atlas.agents.team import (
    SPECIALISTS,
    TOOLS_BY_ROLE,
    build_team,
    initial_team_state,
    role_tools,
    team_config,
)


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


class ScriptedTeamLLM:
    def __init__(self, routes=("researcher", "resolver", "writer", "FINISH")):
        self.routes = list(routes)
        self.route_index = 0
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.supervisor_tokens = 3
        self.specialist_tokens = 5

    async def chat(self, messages, tools):
        system = str(messages[0]["content"])
        if "team supervisor" in system:
            self.calls.append(("supervisor", tuple(
                item["function"]["name"] for item in tools
            )))
            if self.route_index >= len(self.routes):
                route = "FINISH"
            else:
                route = self.routes[self.route_index]
            self.route_index += 1
            if route == "INVALID":
                return Reply("not a route", [], self.supervisor_tokens)
            return Reply(
                None,
                [Call(
                    f"route-{self.route_index}",
                    "route_team",
                    json.dumps({"next": route, "why": "scripted"}),
                )],
                self.supervisor_tokens,
            )

        role = next(
            role
            for role in SPECIALISTS
            if f"You are the {role.capitalize()}" in system
        )
        allowed = tuple(item["function"]["name"] for item in tools)
        self.calls.append((role, allowed))
        tool_messages = [
            message for message in messages if message.get("role") == "tool"
        ]
        if role == "researcher":
            if not tool_messages:
                return Reply(
                    None,
                    [Call("research-ticket", "lookup_ticket",
                          '{"ticket_id":"T-1042"}')],
                    self.specialist_tokens,
                )
            if len(tool_messages) == 1:
                return Reply(
                    None,
                    [Call("research-kb", "search_kb",
                          '{"query":"ticket VPN failure"}')],
                    self.specialist_tokens,
                )
            return Reply("Ticket lookup and KB search findings.", [],
                         self.specialist_tokens)
        if role == "resolver":
            if not tool_messages:
                return Reply(
                    None,
                    [Call("resolver-calc", "calculator",
                          '{"expression":"8*60-200"}')],
                    self.specialist_tokens,
                )
            return Reply("Resolution: enable UDP 500/4500; 280 minutes remain.",
                         [], self.specialist_tokens)
        if not tool_messages:
            return Reply(
                None,
                [Call(
                    "writer-draft",
                    "draft_note",
                    json.dumps({
                        "ticket_id": "T-1042",
                        "text": "Please enable UDP 500 and 4500 on your router.",
                    }),
                )],
                self.specialist_tokens,
            )
        return Reply("Draft prepared.", [], self.specialist_tokens)


def tools():
    return build_tools(EmptyStore())


@run_async
async def test_supervisor_team_flow_preserves_notes_and_accounts_usage(tmp_path):
    llm = ScriptedTeamLLM()
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    async with AsyncSqliteSaver.from_conn_string(
        str(tmp_path / "team.sqlite3")
    ) as saver:
        await saver.setup()
        graph = build_team(llm, tools(), checkpointer=saver, crm=crm)
        config = team_config("team-flow")
        paused = await graph.ainvoke(
            initial_team_state(
                "Investigate ticket T-1042, recommend a fix, and draft a response."
            ),
            config,
        )
        assert "__interrupt__" in paused
        state = await graph.ainvoke(
            Command(resume={"decision": "approve"}),
            config,
        )

    assert state["next"] == "FINISH"
    assert state["workflow_status"] == "written"
    assert [note["by"] for note in state["notes"]] == list(SPECIALISTS)
    assert "280 minutes" in state["notes"][1]["text"]
    assert state["draft"] == "Please enable UDP 500 and 4500 on your router."
    assert state["hops"] == 4
    assert state["tokens"] == 3 * 3 + 5 * (3 + 2 + 2)
    assert state["agent_tokens"] == {
        "supervisor": 9,
        "researcher": 15,
        "resolver": 10,
        "writer": 10,
    }
    assert state["agent_runs"] == {"researcher": 1, "resolver": 1, "writer": 1}
    assert state["seconds"] > 0
    json.dumps(state)


@run_async
async def test_supervisor_routes_each_specialist_back_to_supervisor(tmp_path):
    llm = ScriptedTeamLLM()
    crm = FakeCRM(tmp_path / "crm.sqlite3")
    async with AsyncSqliteSaver.from_conn_string(
        str(tmp_path / "team.sqlite3")
    ) as saver:
        await saver.setup()
        graph = build_team(llm, tools(), checkpointer=saver, crm=crm)
        config = team_config("route-flow")
        paused = await graph.ainvoke(
            initial_team_state("Investigate T-1042 and prepare a customer response."),
            config,
        )
        assert "__interrupt__" in paused
        state = await graph.ainvoke(
            Command(resume={"decision": "approve"}),
            config,
        )

    assert list(state["agent_runs"]) == list(SPECIALISTS)
    assert [name for name, _ in llm.calls if name == "supervisor"] == [
        "supervisor",
    ] * 3
    assert state["notes"][0]["by"] == "researcher"


@run_async
async def test_maximum_supervisor_hops_stops_repeated_routing(tmp_path):
    llm = ScriptedTeamLLM(routes=("resolver",) * 10)
    budget = Budget(max_steps=2)
    async with AsyncSqliteSaver.from_conn_string(
        str(tmp_path / "team.sqlite3")
    ) as saver:
        await saver.setup()
        graph = build_team(
            llm,
            tools(),
            budget,
            checkpointer=saver,
            crm=FakeCRM(tmp_path / "crm.sqlite3"),
        )
        state = await graph.ainvoke(
            initial_team_state("Research ticket T-1042."),
            team_config("hop-limit", budget),
        )

    assert state["stop_reason"] == "max_hops"
    assert state["hops"] == 2
    assert state["answer"] == "The team reached its supervisor hop limit."


@run_async
async def test_invalid_supervisor_output_safely_finishes():
    llm = ScriptedTeamLLM(routes=("INVALID",))
    state = await build_team(llm, tools()).ainvoke(
        initial_team_state("Investigate ticket T-1042."),
        team_config("invalid-route"),
    )

    assert state["next"] == "FINISH"
    assert state["agent_runs"] == {}
    assert state["answer"] == "Nothing to do."


@run_async
async def test_specialist_tool_permissions_are_strictly_scoped():
    graph_tools = tools()
    for role, allowed in TOOLS_BY_ROLE.items():
        selected = role_tools(role, graph_tools)
        assert set(selected) == set(allowed)
        assert not any(name in selected for name in ("crm.add_note", "add_note"))
    writer_attempt = await dispatch(
        Call("out-of-scope", "lookup_ticket", '{"ticket_id":"T-1042"}'),
        role_tools("writer", graph_tools),
    )
    assert not writer_attempt.ok
    assert "Unknown tool" in writer_attempt.text


@run_async
async def test_sqlite_checkpointer_persists_team_state(tmp_path):
    database = tmp_path / "team.sqlite3"
    config = team_config("checkpointed-team")
    async with AsyncSqliteSaver.from_conn_string(str(database)) as saver:
        await saver.setup()
        graph = build_team(
            ScriptedTeamLLM(),
            tools(),
            checkpointer=saver,
            crm=FakeCRM(tmp_path / "crm.sqlite3"),
        )
        config = team_config("checkpointed-team")
        paused = await graph.ainvoke(
            initial_team_state("Investigate ticket T-1042 and draft a response."),
            config,
        )
        assert "__interrupt__" in paused
        state = await graph.ainvoke(
            Command(resume={"decision": "approve"}),
            config,
        )
        snapshot = await graph.aget_state(config)

    assert state["answer"] == (
        "Note added to T-1042: Please enable UDP 500 and 4500 on your router."
    )
    assert snapshot.next == ()
    assert snapshot.values["agent_runs"] == {
        "researcher": 1,
        "resolver": 1,
        "writer": 1,
    }
