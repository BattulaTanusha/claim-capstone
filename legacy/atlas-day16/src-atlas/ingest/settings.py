"""Environment-backed settings for source ingestion."""

import os
from dataclasses import dataclass

MAX_API_RETRIES = 10
MAX_INGEST_CONCURRENCY = 50


@dataclass(frozen=True, slots=True)
class IngestSettings:
    api_base_url: str | None = None
    api_token: str | None = None
    api_timeout_seconds: float = 10.0
    api_retries: int = 3
    retry_base_seconds: float = 0.5
    retry_cap_seconds: float = 10.0
    max_reject_rate: float = 0.1
    max_concurrency: int = 5

    def __post_init__(self) -> None:
        if self.api_timeout_seconds <= 0:
            raise ValueError("API timeout must be greater than zero")
        if not 0 <= self.api_retries <= MAX_API_RETRIES:
            raise ValueError(f"API retries must be between zero and {MAX_API_RETRIES}")
        if self.retry_base_seconds < 0 or self.retry_cap_seconds < 0:
            raise ValueError("retry delays must not be negative")
        if not 0 <= self.max_reject_rate <= 1:
            raise ValueError("maximum reject rate must be between zero and one")
        if not 1 <= self.max_concurrency <= MAX_INGEST_CONCURRENCY:
            raise ValueError(
                "maximum concurrency must be between one and "
                f"{MAX_INGEST_CONCURRENCY}"
            )
        if self.api_base_url is not None and not self.api_base_url.strip():
            raise ValueError("API base URL must not be blank")

    @classmethod
    def from_env(cls) -> "IngestSettings":
        """Read optional API configuration and limits from ATLAS_* variables."""
        base_url = os.getenv("ATLAS_API_BASE_URL")
        token = os.getenv("ATLAS_API_TOKEN")
        return cls(
            api_base_url=base_url.strip() if base_url else None,
            api_token=token if token else None,
            api_timeout_seconds=float(os.getenv("ATLAS_API_TIMEOUT_SECONDS", "10")),
            api_retries=int(os.getenv("ATLAS_API_RETRIES", "3")),
            retry_base_seconds=float(
                os.getenv("ATLAS_API_RETRY_BASE_SECONDS", "0.5")
            ),
            retry_cap_seconds=float(os.getenv("ATLAS_API_RETRY_CAP_SECONDS", "10")),
            max_reject_rate=float(os.getenv("ATLAS_INGEST_MAX_REJECT_RATE", "0.1")),
            max_concurrency=int(os.getenv("ATLAS_INGEST_MAX_CONCURRENCY", "5")),
        )
