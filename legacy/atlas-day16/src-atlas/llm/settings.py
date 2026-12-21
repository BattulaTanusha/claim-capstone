"""Environment-backed settings for model access and request limits."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True, slots=True)
class LLMSettings:
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = None
    model: str = "gpt-4o-mini"
    rewrite_model: str | None = None
    timeout_seconds: float = 30.0
    cost_cap_usd: float = 0.50
    max_output_tokens: int = 400
    max_attempts: int = 3

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("LLM timeout must be greater than zero")
        if self.cost_cap_usd <= 0:
            raise ValueError("LLM cost cap must be greater than zero")
        if self.max_output_tokens < 1:
            raise ValueError("maximum output tokens must be positive")
        if not 1 <= self.max_attempts <= 3:
            raise ValueError("LLM attempts must be between one and three")
        if not self.model.strip():
            raise ValueError("LLM model must not be blank")
        if self.rewrite_model is not None and not self.rewrite_model.strip():
            raise ValueError("rewrite model must not be blank")

    @classmethod
    def from_env(cls) -> "LLMSettings":
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        return cls(
            api_key=os.getenv("OPENAI_API_KEY") or os.getenv("ATLAS_LLM_API_KEY"),
            base_url=os.getenv("ATLAS_LLM_BASE_URL") or None,
            model=os.getenv("ATLAS_LLM_MODEL", "gpt-4o-mini"),
            rewrite_model=os.getenv("ATLAS_RAG_REWRITE_MODEL") or None,
            timeout_seconds=float(os.getenv("ATLAS_LLM_TIMEOUT_SECONDS", "30")),
            cost_cap_usd=float(os.getenv("ATLAS_LLM_COST_CAP_USD", "0.50")),
            max_output_tokens=int(os.getenv("ATLAS_LLM_MAX_OUTPUT_TOKENS", "400")),
            max_attempts=int(os.getenv("ATLAS_LLM_MAX_ATTEMPTS", "3")),
        )
