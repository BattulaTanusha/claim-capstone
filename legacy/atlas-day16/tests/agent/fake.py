"""Scripted LLM that enforces the assistant/tool message contract."""

import json
from collections import Counter

from atlas.agent.types import Call, Reply


class FakeLLM:
    def __init__(self, *script: Reply, tokens: int = 10) -> None:
        self.script = list(script)
        self.tokens = tokens
        self.index = 0
        self.seen: list[list[dict[str, object]]] = []

    async def chat(self, messages, tools) -> Reply:
        self.seen.append(messages)
        self._assert_contract(messages)
        if self.index >= len(self.script):
            return Reply("script complete", [], self.tokens)
        result = self.script[self.index]
        self.index += 1
        calls = [
            Call(f"call-{self.index}-{number}", call.name, call.raw_args)
            for number, call in enumerate(result.calls)
        ]
        return Reply(result.text, calls, self.tokens)

    def assert_contract(self) -> None:
        for messages in self.seen:
            self._assert_contract(messages)

    @staticmethod
    def _assert_contract(messages) -> None:
        call_ids = Counter(
            tool_call["id"]
            for message in messages
            for tool_call in message.get("tool_calls") or []
        )
        tool_ids = Counter(
            message.get("tool_call_id")
            for message in messages
            if message.get("role") == "tool"
        )
        if call_ids != tool_ids:
            raise AssertionError(f"unpaired tool calls: {call_ids - tool_ids}; duplicate replies: {tool_ids - call_ids}")


def call(name: str, **args: object) -> Reply:
    return Reply(None, [Call("placeholder", name, json.dumps(args))])


def malformed(name: str, raw: str) -> Reply:
    return Reply(None, [Call("placeholder", name, raw)])


def answer(text: str) -> Reply:
    return Reply(text, [])