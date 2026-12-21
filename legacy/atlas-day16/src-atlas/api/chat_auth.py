"""Authentication helpers for session-based chat endpoints."""

import hmac
from dataclasses import dataclass

from fastapi import HTTPException, Request, status

from atlas.chains.history import user_id_from_bearer_token
from atlas.rag.settings import RAGSettings


@dataclass(frozen=True, slots=True)
class ChatPrincipal:
    user_id: str
    owner_scopes: tuple[str, ...] | None


def authenticate_chat_request(request: Request) -> ChatPrincipal:
    expected: str | None = request.app.state.bearer_token
    rag_settings: RAGSettings = request.app.state.rag_settings
    if not expected and not rag_settings.token_owner_scopes:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Chat authentication is not configured",
        )

    scheme, separator, supplied = request.headers.get("authorization", "").partition(
        " "
    )
    if not separator or scheme.casefold() != "bearer" or not supplied:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "A valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    shared_token_valid = bool(expected and hmac.compare_digest(supplied, expected))
    owner_scopes = rag_settings.owners_for_token(supplied)
    if not shared_token_valid and owner_scopes is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "A valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return ChatPrincipal(
        user_id=user_id_from_bearer_token(supplied),
        owner_scopes=owner_scopes,
    )
