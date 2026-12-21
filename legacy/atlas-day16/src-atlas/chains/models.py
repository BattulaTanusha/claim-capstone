"""LangChain chat models configured from Atlas's existing LLM settings."""

from dataclasses import dataclass

from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from atlas.llm.settings import LLMSettings


@dataclass(frozen=True, slots=True)
class ChatModels:
    answer: ChatOpenAI
    rewrite: ChatOpenAI


def build_models(settings: LLMSettings | None = None) -> ChatModels:
    """Create configured chat clients without making model requests."""
    configured = settings or LLMSettings.from_env()
    answer = _build_model(configured, configured.model)
    if configured.rewrite_model is None or configured.rewrite_model == configured.model:
        rewrite = answer
    else:
        rewrite = _build_model(configured, configured.rewrite_model)
    return ChatModels(answer=answer, rewrite=rewrite)


def _build_model(settings: LLMSettings, model: str) -> ChatOpenAI:
    return ChatOpenAI(
        model=model,
        api_key=SecretStr(settings.api_key) if settings.api_key is not None else None,
        base_url=settings.base_url,
        timeout=settings.timeout_seconds,
        max_retries=2,
        temperature=0.0,
    )
