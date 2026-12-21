"""Explore chat roles and temperature with one sample support ticket.

Run from the repository root with:
    uv sync --locked
    uv run python playground/try_it_2.py

The script reads OPENAI_API_KEY from the process environment or the root .env.
It makes 12 API calls when run.
"""

import os
from pathlib import Path

from openai import OpenAI
from openai.types.chat import ChatCompletion

ROOT = Path(__file__).resolve().parents[1]
TICKET = (
    "VPN disconnects about every 10 minutes after a recent client update, "
    "preventing a finance employee from completing month-end close."
)
DEFAULT_MODEL = "gpt-4o-mini"


def load_project_env() -> None:
    """Load the small set of settings this exercise uses from the root .env."""
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return

    for line in env_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        name, separator, value = stripped.partition("=")
        name = name.strip()
        if separator and name in {"OPENAI_API_KEY", "ATLAS_LLM_MODEL"}:
            os.environ.setdefault(name, value.strip().strip("\"'"))


def content(response: ChatCompletion) -> str:
    """Return assistant text or raise if the API returned no text."""
    text = response.choices[0].message.content
    if text is None:
        raise RuntimeError("The model response did not contain text.")
    return text


def sample(client: OpenAI, model: str, temperature: float, n: int = 5) -> list[str]:
    """Request n one-sentence summaries using a user message only."""
    replies = []
    for _ in range(n):
        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": f"Summarize this support ticket in one sentence: {TICKET}",
                }
            ],
            max_tokens=80,
            temperature=temperature,
        )
        replies.append(content(response))
    return replies


def main() -> None:
    load_project_env()
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is missing. Set it in the environment or root .env."
        )

    model = os.getenv("ATLAS_LLM_MODEL", DEFAULT_MODEL)
    with OpenAI(api_key=api_key, timeout=20.0, max_retries=2) as client:
        user_only = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": f"Summarize this ticket: {TICKET}",
                }
            ],
            max_tokens=100,
        )
        print("USER MESSAGE ONLY")
        print(content(user_only))

        system_guided = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You summarize IT support tickets. Be factual, use one "
                        "sentence of at most 25 words, and give no advice."
                    ),
                },
                {"role": "user", "content": TICKET},
            ],
            max_tokens=100,
            temperature=0,
        )
        print("\nWITH SYSTEM RULES")
        print(content(system_guided))
        print(f"finish_reason: {system_guided.choices[0].finish_reason}")
        print(f"usage: {system_guided.usage}")

        for temperature in (0, 1.0):
            print(f"\nFIVE SAMPLES AT temperature={temperature}")
            for index, reply in enumerate(
                sample(client, model, temperature), start=1
            ):
                print(f"{index}. {reply}")


if __name__ == "__main__":
    main()
