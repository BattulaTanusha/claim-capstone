"""JWT authentication for claims handlers."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

_ALGORITHM = "HS256"
_ISSUER = "claimsense"
_AUDIENCE = "claimsense-api"
_ITERATIONS = 310_000
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str


def authenticate(username: str, password: str) -> Principal | None:
    configured_user = os.getenv("AUTH_USERNAME", "")
    configured_password = os.getenv("AUTH_PASSWORD", "")
    user_ok = bool(configured_user) and hmac.compare_digest(username, configured_user)
    password_ok = bool(configured_password) and hmac.compare_digest(
        password.encode("utf-8"), configured_password.encode("utf-8")
    )
    if not (user_ok and password_ok):
        return None
    return Principal(subject=configured_user, role=os.getenv("AUTH_ROLE", "claims_handler"))


def create_access_token(principal: Principal) -> tuple[str, int]:
    secret = os.getenv("AUTH_JWT_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("AUTH_JWT_SECRET must contain at least 32 characters")
    ttl = max(5, min(int(os.getenv("AUTH_TOKEN_TTL_MINUTES", "30")), 480))
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": principal.subject,
            "role": principal.role,
            "iss": _ISSUER,
            "aud": _AUDIENCE,
            "iat": now,
            "nbf": now,
            "exp": now + timedelta(minutes=ttl),
        },
        secret,
        algorithm=_ALGORITHM,
    )
    return token, ttl * 60


def create_chat_confirmation_token(principal: Principal, claim_id: str, thread_id: str) -> str:
    secret = os.getenv("AUTH_JWT_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("AUTH_JWT_SECRET must contain at least 32 characters")
    payload = json.dumps(
        {"sub": principal.subject, "claim_id": claim_id, "thread_id": thread_id, "exp": int(datetime.now(timezone.utc).timestamp()) + 300},
        separators=(",", ":"),
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = hmac.new(secret.encode("utf-8"), encoded, hashlib.sha256).digest()
    return encoded.decode("ascii") + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")


def verify_chat_confirmation_token(token: str, principal: Principal, claim_id: str, thread_id: str) -> bool:
    secret = os.getenv("AUTH_JWT_SECRET", "")
    try:
        encoded_text, signature_text = token.split(".", 1)
        encoded = encoded_text.encode("ascii")
        signature = base64.urlsafe_b64decode(signature_text + "=" * (-len(signature_text) % 4))
        expected = hmac.new(secret.encode("utf-8"), encoded, hashlib.sha256).digest()
        payload = json.loads(base64.urlsafe_b64decode(encoded + b"=" * (-len(encoded) % 4)))
        return (
            hmac.compare_digest(signature, expected)
            and payload.get("sub") == principal.subject
            and payload.get("claim_id") == claim_id
            and payload.get("thread_id") == thread_id
            and int(payload.get("exp", 0)) >= int(datetime.now(timezone.utc).timestamp())
        )
    except (ValueError, TypeError, json.JSONDecodeError):
        return False


async def require_handler(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required", headers={"WWW-Authenticate": "Bearer"})
    secret = os.getenv("AUTH_JWT_SECRET", "")
    if len(secret) < 32:
        raise HTTPException(status_code=503, detail="Authentication is not configured")
    try:
        payload: dict[str, Any] = jwt.decode(
            credentials.credentials,
            secret,
            algorithms=[_ALGORITHM],
            issuer=_ISSUER,
            audience=_AUDIENCE,
            options={"require": ["exp", "iat", "nbf", "sub", "role", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired access token", headers={"WWW-Authenticate": "Bearer"}) from exc
    if payload.get("role") not in {"claims_handler", "claims_admin"}:
        raise HTTPException(status_code=403, detail="Insufficient role")
    return Principal(subject=str(payload["sub"]), role=str(payload["role"]))


