"""Cost estimates and per-request spend limits."""

import json
from dataclasses import dataclass

from pydantic import BaseModel

PRICES_PER_MILLION: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4o": (2.50, 10.00),
    "fake": (0.15, 0.60),
}
TOKEN_ESTIMATE_OVERHEAD = 256


class BudgetExceeded(RuntimeError):
    """The next bounded model call could exceed the configured cost cap."""


class UnsupportedModelPricing(ValueError):
    """No token price is configured for the selected model."""


def price_for(model: str) -> tuple[float, float]:
    matches = [name for name in PRICES_PER_MILLION if model.startswith(name)]
    if not matches:
        raise UnsupportedModelPricing(
            f"No token pricing configured for model {model!r}"
        )
    return PRICES_PER_MILLION[max(matches, key=len)]


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    input_price, output_price = price_for(model)
    return (
        input_tokens * input_price + output_tokens * output_price
    ) / 1_000_000


def estimate_input_tokens(
    messages: list[dict[str, str]], schema: type[BaseModel]
) -> int:
    """Conservative byte-based estimate, including schema and message framing."""
    messages_json = json.dumps(messages, ensure_ascii=False)
    schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
    content_bytes = len((messages_json + schema_json).encode("utf-8"))
    return content_bytes + TOKEN_ESTIMATE_OVERHEAD


@dataclass(slots=True)
class Budget:
    """Request-scoped budget; reserve worst-case cost before each model call."""

    cap_usd: float
    spent_usd: float = 0.0

    def __post_init__(self) -> None:
        if self.cap_usd <= 0:
            raise ValueError("cost cap must be greater than zero")

    def reserve(self, model: str, input_tokens: int, max_output_tokens: int) -> None:
        worst_case = cost_usd(model, input_tokens, max_output_tokens)
        if self.spent_usd + worst_case > self.cap_usd:
            raise BudgetExceeded(
                f"Request has spent {self.spent_usd:.6f} USD of its "
                f"{self.cap_usd:.2f} USD cap; the next call could cost "
                f"{worst_case:.6f} USD"
            )

    def charge(self, model: str, input_tokens: int, output_tokens: int) -> float:
        actual = cost_usd(model, input_tokens, output_tokens)
        self.spent_usd += actual
        return actual
