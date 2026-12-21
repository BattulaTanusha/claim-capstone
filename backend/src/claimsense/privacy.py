"""Authenticated encryption for customer PII and sensitive claim narratives."""
from __future__ import annotations

import hashlib
import json
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def _cipher() -> AESGCM:
    secret = os.getenv("PII_ENCRYPTION_KEY", "")
    if len(secret) < 32:
        raise RuntimeError("PII_ENCRYPTION_KEY must contain at least 32 characters")
    return AESGCM(hashlib.sha256(secret.encode("utf-8")).digest())


def encrypt_text(value: str, context: str) -> bytes:
    nonce = secrets.token_bytes(12)
    ciphertext = _cipher().encrypt(nonce, value.encode("utf-8"), context.encode("utf-8"))
    return nonce + ciphertext


def decrypt_text(value: bytes, context: str) -> str:
    nonce, ciphertext = value[:12], value[12:]
    return _cipher().decrypt(nonce, ciphertext, context.encode("utf-8")).decode("utf-8")


def encrypt_json(value: dict, context: str) -> bytes:
    return encrypt_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), context)


def decrypt_json(value: bytes, context: str) -> dict:
    parsed = json.loads(decrypt_text(value, context))
    if not isinstance(parsed, dict):
        raise ValueError("Encrypted claim details must decode to an object")
    return parsed