import asyncio
import json
import subprocess
import sys
from collections import Counter
from functools import wraps
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from tests.agent.fake import FakeLLM, answer, call

from atlas.agent.checkpoints import checkpoint_db_path, open_saver
from atlas.agent.graph import (
    CompletedThreadError,
    ThreadAlreadyExistsError,
    UnknownThreadError,
    build_graph,
    graph_run,
)
from atlas.agent.state import initial_state
from atlas.agent.tools import build_tools

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GOAL = "Look up ticket T-1042 and find its VPN guidance."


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


def tools():
    return build_tools(EmptyStore())


def ticket_fake():
    return FakeLLM(
        call("lookup_ticket", ticket_id="T-1042"),
        answer("Ticket details are available."),
    )


@run_async
async def test_sqlite_saver_creates_database_and_parent_directory(tmp_path):
    database = tmp_path / "nested" / "state" / "agent.sqlite3"
    async with open_saver(database) as saver:
        assert isinstance(saver, AsyncSqliteSaver)
        assert database.is_file()


def test_local_checkpoint_path_can_be_configured(monkeypatch, tmp_path):
    configured = tmp_path / "configured.sqlite3"
    monkeypatch.setenv("ATLAS_AGENT_CHECKPOINT_DB", str(configured))
    assert checkpoint_db_path() == configured


@run_async
async def test_checkpoint_persists_json_state_and_finished_status(tmp_path):
    database = tmp_path / "agent.sqlite3"
    thread_id = "persisted-thread"
    async with open_saver(database) as saver:
        state = await graph_run(
            "Answer directly",
            FakeLLM(answer("Done.")),
            tools(),
            checkpointer=saver,
            thread_id=thread_id,
        )
        graph = build_graph(FakeLLM(answer("unused")), tools(), checkpointer=saver)
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})

    assert state["answer"] == "Done."
    assert snapshot.next == ()
    assert snapshot.values["stop_reason"] == "final"
    json.dumps(snapshot.values)


@run_async
async def test_thread_ids_keep_checkpoint_state_isolated(tmp_path):
    database = tmp_path / "agent.sqlite3"
    async with open_saver(database) as saver:
        for thread_id, goal in (("thread-a", "Goal A"), ("thread-b", "Goal B")):
            await graph_run(
                goal,
                FakeLLM(answer(f"Answer for {goal}")),
                tools(),
                checkpointer=saver,
                thread_id=thread_id,
            )
        graph = build_graph(FakeLLM(answer("unused")), tools(), checkpointer=saver)
        first = await graph.aget_state({"configurable": {"thread_id": "thread-a"}})
        second = await graph.aget_state({"configurable": {"thread_id": "thread-b"}})

    assert first.values["goal"] == "Goal A"
    assert second.values["goal"] == "Goal B"
    assert first.values["answer"] != second.values["answer"]


@run_async
async def test_unfinished_thread_resumes_with_none_input(tmp_path):
    database = tmp_path / "agent.sqlite3"
    thread_id = "unfinished-thread"
    fake = ticket_fake()
    async with open_saver(database) as saver:
        graph = build_graph(fake, tools(), checkpointer=saver)
        config = {"configurable": {"thread_id": thread_id}}
        await graph.ainvoke(
            initial_state(GOAL),
            config,
            interrupt_after=["tools"],
            durability="sync",
        )
        saved = await graph.aget_state(config)
        assert saved.next == ("agent",)
        assert [step["tool"] for step in saved.values["steps"]] == ["lookup_ticket"]

        resumed = await graph_run(
            None,
            fake,
            tools(),
            checkpointer=saver,
            thread_id=thread_id,
            resume=True,
        )
        final = await graph.aget_state(config)

    assert resumed["stop_reason"] == "final"
    assert resumed["answer"] == "Ticket details are available."
    assert final.next == ()
    assert len(resumed["steps"]) == 1


@run_async
async def test_unknown_thread_cannot_be_resumed(tmp_path):
    async with open_saver(tmp_path / "agent.sqlite3") as saver:
        with pytest.raises(UnknownThreadError):
            await graph_run(
                None,
                FakeLLM(answer("unused")),
                tools(),
                checkpointer=saver,
                thread_id="missing-thread",
                resume=True,
            )


@run_async
async def test_completed_thread_cannot_be_restarted_or_resumed(tmp_path):
    database = tmp_path / "agent.sqlite3"
    thread_id = "completed-thread"
    async with open_saver(database) as saver:
        await graph_run(
            "Original goal",
            FakeLLM(answer("Completed.")),
            tools(),
            checkpointer=saver,
            thread_id=thread_id,
        )
        with pytest.raises(ThreadAlreadyExistsError):
            await graph_run(
                "Unrelated goal",
                FakeLLM(answer("Must not run.")),
                tools(),
                checkpointer=saver,
                thread_id=thread_id,
            )
        with pytest.raises(CompletedThreadError):
            await graph_run(
                None,
                FakeLLM(answer("Must not run.")),
                tools(),
                checkpointer=saver,
                thread_id=thread_id,
                resume=True,
            )


def test_subprocess_crash_recovery_does_not_repeat_completed_tools(tmp_path):
    database = tmp_path / "agent.sqlite3"
    log_path = tmp_path / "tool-executions.jsonl"
    thread_id = "subprocess-recovery"
    result = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "a15_run.py"),
            "--db", str(database),
            "--log", str(log_path),
            "--thread-id", thread_id,
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "first process terminated unexpectedly: exit=73" in result.stdout
    assert "loaded checkpoint:" in result.stdout
    assert '"next": ["agent"]' in result.stdout
    assert "resuming pending nodes: ('agent',)" in result.stdout
    assert "final answer: Allow UDP 500 and 4500 on the router [1]. 280 SLA minutes remain." in result.stdout

    records = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    completed = [
        record for record in records
        if record["thread_id"] == thread_id and record["status"] == "completed"
    ]
    completed_keys = [
        (record["tool"], json.dumps(record["arguments"], sort_keys=True))
        for record in completed
    ]
    assert Counter(completed_keys).most_common(1)[0][1] == 1
    assert {record["tool"] for record in completed} == {
        "lookup_ticket", "search_kb", "calculator",
    }
    assert len({record["pid"] for record in completed}) == 2
    assert len({record["thread_id"] for record in records}) == 1
