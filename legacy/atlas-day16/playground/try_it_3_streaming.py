"""Stream a help-desk answer and measure time to first text and total time.

Run from the repository root with:
    uv run python playground/try_it_3_streaming.py

The script reads OPENAI_API_KEY from the process environment or root .env.
"""

import os
from pathlib import Path
from time import perf_counter

from openai import OpenAI
from openai.types.completion_usage import CompletionUsage

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL = "gpt-4o-mini"
PROMPT = "In about 150 words, how should a help desk triage incoming tickets?"


def load_project_env() -> None:
    """Load supported settings from the repository-root .env if present."""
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


def stream_answer(client: OpenAI, model: str) -> None:
    started_at = perf_counter()
    first_text_at: float | None = None
    usage: CompletionUsage | None = None

    stream = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": PROMPT}],
        max_tokens=400,
        stream=True,
        stream_options={"include_usage": True},
    )

    print("Streaming answer:\n", end="", flush=True)
    for chunk in stream:
        if chunk.choices:
            text = chunk.choices[0].delta.content
            if isinstance(text, str) and text:
                if first_text_at is None:
                    first_text_at = perf_counter()
                print(text, end="", flush=True)

        if chunk.usage is not None:
            usage = chunk.usage

    finished_at = perf_counter()
    print()

    if first_text_at is None:
        raise RuntimeError("The stream completed without any answer text.")
    if usage is None:
        raise RuntimeError(
            "The stream did not include usage; confirm the API supports "
            "stream_options={'include_usage': True}."
        )

    print(f"Time to first text: {first_text_at - started_at:.2f} s")
    print(f"Total time: {finished_at - started_at:.2f} s")
    print(f"Usage: {usage}")
    print(f"Completion tokens: {usage.completion_tokens}")


def main() -> None:
    load_project_env()
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is missing. Set it in the environment or root .env."
        )

    model = os.getenv("ATLAS_LLM_MODEL", DEFAULT_MODEL)
    with OpenAI(api_key=api_key, timeout=30.0, max_retries=2) as client:
        stream_answer(client, model)


if __name__ == "__main__":
    main()
