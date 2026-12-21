"""Environment-backed retrieval strategy settings."""

import hmac
import json
import os
from dataclasses import dataclass, field
from typing import Literal

RAGVersion = Literal["v1", "v2"]


@dataclass(frozen=True, slots=True)
class RAGSettings:
    version: RAGVersion = "v2"
    candidates: int = 20
    top_n: int = 4
    use_reranker: bool = True
    rewrite_history: bool = True
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    token_owner_scopes: tuple[tuple[str, tuple[str, ...]], ...] = field(
        default_factory=tuple, repr=False
    )

    def __post_init__(self) -> None:
        if self.version not in ("v1", "v2"):
            raise ValueError("RAG version must be 'v1' or 'v2'")
        if self.candidates < 1:
            raise ValueError("RAG candidates must be positive")
        if not 1 <= self.top_n <= self.candidates:
            raise ValueError("RAG top_n must be between 1 and candidates")
        if not self.reranker_model.strip():
            raise ValueError("RAG reranker model must not be blank")
        if any(
            not token or not owners or any(not owner for owner in owners)
            for token, owners in self.token_owner_scopes
        ):
            raise ValueError("RAG token scopes require a token and at least one owner")

    def owners_for_token(self, token: str) -> tuple[str, ...] | None:
        for configured_token, owners in self.token_owner_scopes:
            if hmac.compare_digest(configured_token, token):
                return owners
        return None

    @classmethod
    def from_env(cls) -> "RAGSettings":
        version = os.getenv("ATLAS_RAG_VERSION", "v2").strip().lower()
        if version not in ("v1", "v2"):
            raise ValueError("ATLAS_RAG_VERSION must be 'v1' or 'v2'")
        raw_scopes = json.loads(os.getenv("ATLAS_RAG_TOKEN_OWNER_SCOPES", "{}"))
        if not isinstance(raw_scopes, dict) or any(
            not isinstance(token, str)
            or not isinstance(owners, list)
            or any(not isinstance(owner, str) for owner in owners)
            for token, owners in raw_scopes.items()
        ):
            raise ValueError(
                "ATLAS_RAG_TOKEN_OWNER_SCOPES must map tokens to owner lists"
            )
        return cls(
            version=version,  # type: ignore[arg-type]
            candidates=int(os.getenv("ATLAS_RAG_CANDIDATES", "20")),
            top_n=int(os.getenv("ATLAS_RAG_TOP_N", "4")),
            reranker_model=os.getenv(
                "ATLAS_RAG_RERANKER_MODEL",
                "cross-encoder/ms-marco-MiniLM-L-6-v2",
            ),
            token_owner_scopes=tuple(
                (token, tuple(owners)) for token, owners in raw_scopes.items()
            ),
        )
