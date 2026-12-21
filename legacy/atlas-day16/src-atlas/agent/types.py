"""Agent protocol and decision-log types."""

import json
import time
from collections import Counter
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Call:
    id: str
    name: str
    raw_args: str

    @property
    def key(self) -> str:
        try:
            args = json.dumps(json.loads(self.raw_args), sort_keys=True)
        except (json.JSONDecodeError, TypeError):
            args = self.raw_args
        return f"{self.name}:{args}"


@dataclass(frozen=True, slots=True)
class Reply:
    text: str | None
    calls: list[Call]
    tokens: int = 0


@dataclass(slots=True)
class Observation:
    ok: bool
    text: str
    ms: int = 0

    @classmethod
    def success(cls, text: object) -> "Observation":
        return cls(True, str(text))

    @classmethod
    def fail(cls, text: object) -> "Observation":
        return cls(False, str(text))


@dataclass(frozen=True, slots=True)
class Step:
    n: int
    tool: str
    args: str
    observation: str
    ok: bool
    ms: int
    tokens: int


@dataclass
class AgentRun:
    goal: str
    steps: list[Step] = field(default_factory=list)
    model_calls: int = 0
    tokens: int = 0
    repeats: Counter[str] = field(default_factory=Counter)
    t0: float = field(default_factory=time.monotonic)
    answer: str | None = None
    stop_reason: str | None = None
    fails_in_a_row: int = 0

    @property
    def seconds(self) -> float:
        return round(time.monotonic() - self.t0, 3)

    def record(self, reply: Reply) -> None:
        self.model_calls += 1
        self.tokens += reply.tokens

    def log(self, call: Call, observation: Observation, tokens: int) -> Step:
        self.fails_in_a_row = 0 if observation.ok else self.fails_in_a_row + 1
        step = Step(len(self.steps) + 1, call.name, call.raw_args,
                    observation.text, observation.ok, observation.ms, tokens)
        self.steps.append(step)
        return step

    def finish(self, answer: str | None, reason: str = "final") -> "AgentRun":
        self.answer = answer or ""
        self.stop_reason = reason
        return self

    def stop(self, reason: str) -> "AgentRun":
        summaries = [step.observation.splitlines()[0] for step in self.steps if step.ok][-3:]
        self.answer = {
            "max_steps": "I could not finish within the step limit.",
            "max_tokens": "I stopped to stay within the token limit.",
            "max_seconds": "I ran out of time.",
            "repeated_call": "I stopped after the same tool request repeated.",
            "tool_failed": "I stopped because several tool calls failed.",
            "llm_error": "The model service is unavailable. Please try again shortly.",
            "cancelled": "Stopped.",
        }.get(reason, "The agent stopped before completing the request.")
        if summaries:
            self.answer += "\n" + "\n".join(f"- {item}" for item in summaries)
        self.stop_reason = reason
        return self