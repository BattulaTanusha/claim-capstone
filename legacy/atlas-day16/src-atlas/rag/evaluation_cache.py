"""Strict, content-addressed cache for LLM evaluation judgments."""

import hashlib
import json
import logging
import os
import string
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

logger = logging.getLogger(__name__)


class CachedJudgment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    faithful: bool
    relevant: bool


class JudgmentCache:
    def __init__(self, path: Path, *, enabled: bool = True) -> None:
        self.path = path
        self.enabled = enabled
        self._entries: dict[str, CachedJudgment] = {}
        self.hits = 0
        self._load()

    @staticmethod
    def key(
        question: str, answer: str, contexts: list[str], model: str, prompt_version: str
    ) -> str:
        payload = json.dumps(
            {
                "question": question,
                "answer": answer,
                "contexts": contexts,
                "model": model,
                "prompt_version": prompt_version,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, key: str) -> CachedJudgment | None:
        if not self.enabled:
            return None
        judgment = self._entries.get(key)
        if judgment is not None:
            self.hits += 1
        return judgment

    def put(self, key: str, judgment: CachedJudgment) -> None:
        if not self.enabled:
            return
        self._entries[key] = judgment
        self._save()

    def _load(self) -> None:
        if not self.enabled or not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("cache root must be a JSON object")
            for key, value in raw.items():
                if (
                    not isinstance(key, str)
                    or len(key) != 64
                    or any(character not in string.hexdigits for character in key)
                ):
                    logger.warning("Ignoring invalid judgment cache key")
                    continue
                try:
                    self._entries[key] = CachedJudgment.model_validate(value)
                except ValidationError:
                    logger.warning("Ignoring invalid judgment cache entry %s", key)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning(
                "Could not load evaluation judgment cache %s: %s", self.path, exc
            )

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", dir=self.path.parent
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                json.dump(
                    {key: value.model_dump() for key, value in self._entries.items()},
                    file,
                    indent=2,
                    sort_keys=True,
                )
                file.write("\n")
            os.replace(temporary_name, self.path)
        except OSError:
            try:
                os.unlink(temporary_name)
            except OSError:
                logger.exception("Could not clean up temporary judgment cache")
            raise
