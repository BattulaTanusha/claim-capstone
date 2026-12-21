"""Run a two-process SQLite checkpoint and crash-recovery demonstration."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from atlas.agent.checkpoints import open_saver
from atlas.agent.graph import build_graph, graph_run
from atlas.agent.loop import Budget
from atlas.agent.tools import (
    CalculatorArgs,
    LookupTicketArgs,
    SearchKBArgs,
    Tool,
    safe_calculate,
)
from atlas.agent.types import Call, Reply

GOAL = "T-1042: find the fix and calculate how many SLA minutes remain."
EXPECTED_CRASH_CODE = 73


def append_tool_log(
    log_path: Path,
    thread_id: str,
    tool_name: str,
    arguments: dict[str, object],
    status: str,
) -> None:
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "pid": os.getpid(),
        "thread_id": thread_id,
        "tool": tool_name,
        "arguments": arguments,
        "status": status,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(record, sort_keys=True) + "\n")


def logged_tool(
    tool: Tool,
    log_path: Path,
    thread_id: str,
) -> Tool:
    async def execute(arguments) -> str:
        values = arguments.model_dump(mode="json")
        append_tool_log(log_path, thread_id, tool.name, values, "started")
        try:
            result = await tool.fn(arguments)
        except Exception:
            append_tool_log(log_path, thread_id, tool.name, values, "failed")
            raise
        append_tool_log(log_path, thread_id, tool.name, values, "completed")
        return result

    return Tool(tool.name, tool.args, execute)


def demo_tools(log_path: Path, thread_id: str) -> dict[str, Tool]:
    async def lookup_ticket(arguments: LookupTicketArgs) -> str:
        return (
            f"{arguments.ticket_id}: VPN drops every 10 minutes; SLA 8 hours; "
            "200 minutes elapsed."
        )

    async def search_kb(arguments: SearchKBArgs) -> str:
        return "[1] vpn-ike-rekey | VPN rekey | Allow UDP 500 and 4500 on the router."

    async def calculator(arguments: CalculatorArgs) -> str:
        return str(safe_calculate(arguments.expression))

    tools = (
        Tool("lookup_ticket", LookupTicketArgs, lookup_ticket),
        Tool("search_kb", SearchKBArgs, search_kb),
        Tool("calculator", CalculatorArgs, calculator),
    )
    return {
        tool.name: logged_tool(tool, log_path, thread_id)
        for tool in tools
    }


class RecoveryPolicyLLM:
    """Stateless fake model that can make the same decisions in a new process."""

    def __init__(self, *, crash_after_lookup: bool = False) -> None:
        self.crash_after_lookup = crash_after_lookup

    async def chat(self, messages, schemas) -> Reply:
        called = {
            call["function"]["name"]
            for message in messages
            for call in message.get("tool_calls", [])
        }
        if self.crash_after_lookup and "lookup_ticket" in called and "search_kb" not in called:
            print(
                f"pid={os.getpid()} controlled crash inside next agent node",
                flush=True,
            )
            os._exit(EXPECTED_CRASH_CODE)

        call_id = f"demo-{len(messages)}"
        if "lookup_ticket" not in called:
            return Reply(
                None,
                [Call(call_id, "lookup_ticket", json.dumps({"ticket_id": "T-1042"}))],
                12,
            )
        if "search_kb" not in called:
            return Reply(
                None,
                [Call(
                    call_id,
                    "search_kb",
                    json.dumps({"query": "VPN drops every 10 minutes"}),
                )],
                14,
            )
        if "calculator" not in called:
            return Reply(
                None,
                [Call(
                    call_id,
                    "calculator",
                    json.dumps({"expression": "8*60-200"}),
                )],
                14,
            )
        return Reply(
            "Allow UDP 500 and 4500 on the router [1]. 280 SLA minutes remain.",
            [],
            20,
        )


async def worker(args: argparse.Namespace) -> None:
    thread_id = args.thread_id
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": 3 * Budget().max_steps + 4,
    }
    tools = demo_tools(args.log, thread_id)

    async with open_saver(args.db) as saver:
        if args.phase == "crash":
            print(
                f"first process started pid={os.getpid()} thread_id={thread_id}",
                flush=True,
            )
            await graph_run(
                GOAL,
                RecoveryPolicyLLM(crash_after_lookup=True),
                tools,
                Budget(),
                checkpointer=saver,
                thread_id=thread_id,
                durability="sync",
            )
            raise RuntimeError("The controlled crash point was not reached.")

        graph = build_graph(
            RecoveryPolicyLLM(), tools, Budget(), checkpointer=saver
        )
        snapshot = await graph.aget_state(config)
        if not snapshot.values or not snapshot.next:
            raise RuntimeError("Expected an unfinished saved graph thread.")
        print(
            f"second process started pid={os.getpid()} thread_id={thread_id}",
            flush=True,
        )
        print(
            "loaded checkpoint: "
            + json.dumps({
                "next": list(snapshot.next),
                "model_calls": snapshot.values["model_calls"],
                "steps": snapshot.values["steps"],
                "failed_ticket_lookups": snapshot.values["failed_ticket_lookups"],
            }, sort_keys=True),
            flush=True,
        )
        print(f"resuming pending nodes: {snapshot.next}", flush=True)
        result = await graph.ainvoke(None, config, durability="sync")
        print(f"final answer: {result['answer']}", flush=True)
        print(f"stop_reason: {result['stop_reason']}", flush=True)


def read_tool_log(path: Path, thread_id: str) -> list[dict[str, object]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line and json.loads(line)["thread_id"] == thread_id
    ]


def run_demo(args: argparse.Namespace) -> None:
    thread_id = args.thread_id or f"day15-{uuid4().hex[:12]}"
    database = args.db.resolve()
    log_path = args.log.resolve()
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--db", str(database),
        "--log", str(log_path),
        "--thread-id", thread_id,
    ]
    print(f"database: {database}")
    print(f"thread_id: {thread_id}")
    print("\n=== Process 1: start, checkpoint, then crash ===")
    first = subprocess.run(
        [*command, "--phase", "crash"],
        capture_output=True,
        text=True,
        check=False,
    )
    print(first.stdout, end="")
    if first.stderr:
        print(first.stderr, end="", file=sys.stderr)
    print(f"first process terminated unexpectedly: exit={first.returncode}")
    if first.returncode != EXPECTED_CRASH_CODE:
        raise RuntimeError(
            f"Expected controlled exit {EXPECTED_CRASH_CODE}; got {first.returncode}."
        )

    print("\n=== Process 2: load checkpoint and resume ===")
    second = subprocess.run(
        [*command, "--phase", "resume"],
        capture_output=True,
        text=True,
        check=False,
    )
    print(second.stdout, end="")
    if second.stderr:
        print(second.stderr, end="", file=sys.stderr)
    if second.returncode != 0:
        raise RuntimeError(f"Resume process failed with exit {second.returncode}.")

    records = read_tool_log(log_path, thread_id)
    completed = [record for record in records if record["status"] == "completed"]
    completed_calls = [
        (record["tool"], json.dumps(record["arguments"], sort_keys=True))
        for record in completed
    ]
    if len(completed_calls) != len(set(completed_calls)):
        raise AssertionError("A completed tool call was repeated after recovery.")
    if len({record["pid"] for record in completed}) != 2:
        raise AssertionError("Expected completed tool calls from both processes.")
    print("\n=== Tool execution log for this thread ===")
    for record in records:
        print(json.dumps(record, sort_keys=True))
    print("proof: one thread, two process IDs, no repeated completed tool call")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("demo", "crash", "resume"), default="demo")
    parser.add_argument(
        "--db", type=Path, default=Path("data/day15_agent_crash_demo.sqlite3")
    )
    parser.add_argument("--log", type=Path, default=Path("data/day15_tool_executions.jsonl"))
    parser.add_argument("--thread-id")
    args = parser.parse_args()
    if args.phase == "demo" and args.thread_id is None:
        args.thread_id = f"day15-{uuid4().hex[:12]}"
    if args.thread_id is None:
        parser.error("--thread-id is required for worker phases")
    return args


def main() -> None:
    args = parse_args()
    if args.phase == "demo":
        run_demo(args)
    else:
        asyncio.run(worker(args))


if __name__ == "__main__":
    main()
