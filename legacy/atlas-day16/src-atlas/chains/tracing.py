"""Safe metadata for tracing Atlas RAG executions."""

import os

from langchain_core.runnables import RunnableConfig

from atlas.prompts import prompt


def chat_trace_config(user_id: str, session_id: str) -> RunnableConfig:
    """Return non-secret trace metadata without conversation contents."""
    _, prompt_id = prompt("ask", question="", context="")
    return {
        "run_name": "atlas_ask",
        "tags": ["atlas", "rag-v2"],
        "metadata": {
            "user_id": user_id,
            "session_id": session_id,
            "prompt_id": prompt_id,
            "environment": os.getenv("ATLAS_ENVIRONMENT", "development"),
        },
    }
