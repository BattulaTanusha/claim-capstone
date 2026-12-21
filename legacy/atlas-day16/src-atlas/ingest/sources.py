"""Load Markdown, CSV, and paginated REST source records."""

import csv
import email.utils
import logging
import random
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

import httpx
import yaml

from atlas.ingest.settings import MAX_API_RETRIES, IngestSettings

logger = logging.getLogger(__name__)
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class SourceLoadError(RuntimeError):
    """A source cannot be read or returned structurally valid data."""


@dataclass(frozen=True, slots=True)
class SourceRejection:
    """A source-local parsing failure that should not stop other records."""

    source: str
    record_id: str | None
    reason: str


class IngestSource(Protocol):
    name: str

    def load(self) -> Iterator[Mapping[str, object] | SourceRejection]: ...


def _read_markdown(path: Path) -> tuple[dict[str, object], str]:
    content = path.read_text(encoding="utf-8-sig")
    metadata: dict[str, object] = {}
    lines = content.splitlines()
    if lines and lines[0] == "---":
        try:
            closing = lines.index("---", 1)
        except ValueError as exc:
            raise ValueError("front matter is missing its closing delimiter") from exc
        front_matter = "\n".join(lines[1:closing])
        content = "\n".join(lines[closing + 1 :])
        parsed = yaml.safe_load(front_matter) or {}
        if not isinstance(parsed, dict):
            raise ValueError("front matter must contain a YAML mapping")
        metadata = parsed
    return metadata, content


def _markdown_sections(content: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, list[str]]] = []
    current_title = ""
    current_body: list[str] = []
    for line in content.splitlines():
        if line.startswith("## "):
            if current_title:
                sections.append((current_title, current_body))
            current_title = line[3:].strip()
            current_body = []
        elif current_title:
            current_body.append(line)
    if current_title:
        sections.append((current_title, current_body))
    if not sections:
        title = next(
            (
                line[2:].strip()
                for line in content.splitlines()
                if line.startswith("# ")
            ),
            "",
        )
        body = "\n".join(
            line for line in content.splitlines() if not line.startswith("# ")
        ).strip()
        return [(title, body)]
    return [(title, "\n".join(body).strip()) for title, body in sections]


class MarkdownSource:
    name = "markdown"

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def load(self) -> Iterator[Mapping[str, object] | SourceRejection]:
        if not self.folder.is_dir():
            raise SourceLoadError(f"Markdown directory does not exist: {self.folder}")
        for path in sorted(self.folder.rglob("*.md")):
            try:
                front_matter, content = _read_markdown(path)
                sections = _markdown_sections(content)
                if not sections:
                    yield SourceRejection(self.name, path.stem, "document is empty")
                    continue
                updated = front_matter.get("updated")
                owner = front_matter.get("owner", "")
                tags = front_matter.get("tags", [])
                document_id = path.relative_to(self.folder).with_suffix("").as_posix()
                for section_number, (title, text) in enumerate(sections, start=1):
                    section_id = f"kb:{document_id}#{section_number}"
                    if not title or not text:
                        yield SourceRejection(
                            self.name, section_id, "section title or body is empty"
                        )
                        continue
                    section_metadata = {
                        "path": str(path),
                        "owner": str(owner),
                        "heading": title,
                    }
                    if front_matter.get("status") is not None:
                        section_metadata["status"] = str(front_matter["status"])
                    if isinstance(tags, list):
                        section_metadata["tags"] = ",".join(map(str, tags))
                    record: dict[str, object] = {
                        "id": section_id,
                        "title": title,
                        "text": text,
                        "source": str(path),
                        "metadata": section_metadata,
                    }
                    if updated is not None:
                        record["created_at"] = updated
                    yield record
            except (OSError, UnicodeError, ValueError, yaml.YAMLError) as exc:
                logger.warning("Skipping malformed Markdown file %s: %s", path, exc)
                yield SourceRejection(self.name, path.stem, type(exc).__name__)


class CsvSource:
    name = "csv"
    required_columns = {"id", "title", "priority"}

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Iterator[Mapping[str, object] | SourceRejection]:
        try:
            with self.path.open(newline="", encoding="utf-8-sig") as file:
                reader = csv.DictReader(file)
                if reader.fieldnames is None:
                    raise SourceLoadError(f"CSV has no header: {self.path}")
                missing = self.required_columns.difference(reader.fieldnames)
                if missing:
                    raise SourceLoadError(
                        f"CSV is missing required columns: {', '.join(sorted(missing))}"
                    )
                for line_number, row in enumerate(reader, start=2):
                    if None in row:
                        yield SourceRejection(
                            self.name,
                            row.get("id"),
                            f"extra CSV values on line {line_number}",
                        )
                        continue
                    yield {key: value for key, value in row.items() if key is not None}
        except SourceLoadError:
            raise
        except (OSError, UnicodeError, csv.Error) as exc:
            raise SourceLoadError(f"Could not read CSV {self.path}: {exc}") from exc


class RestSource:
    name = "api"

    def __init__(
        self,
        client: httpx.Client,
        endpoint: str = "/tickets",
        *,
        retries: int = 3,
        retry_base_seconds: float = 0.5,
        retry_cap_seconds: float = 10.0,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not 0 <= retries <= MAX_API_RETRIES:
            raise ValueError(f"retries must be between zero and {MAX_API_RETRIES}")
        if retry_base_seconds < 0 or retry_cap_seconds < 0:
            raise ValueError("retry delays must not be negative")
        self.client = client
        self.endpoint = endpoint
        self.retries = retries
        self.retry_base_seconds = retry_base_seconds
        self.retry_cap_seconds = retry_cap_seconds
        self.sleeper = sleeper
        self.failed_page: int | str | None = None
        self.retry_count = 0

    @staticmethod
    def _retry_after(response: httpx.Response | None, cap: float) -> float | None:
        if response is None:
            return None
        value = response.headers.get("Retry-After")
        if value is None:
            return None
        try:
            seconds = float(value)
        except ValueError:
            try:
                retry_at = email.utils.parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                seconds = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return None
        return min(max(seconds, 0.0), cap)

    def _wait_before_retry(self, attempt: int, response: httpx.Response | None) -> None:
        retry_after = self._retry_after(response, self.retry_cap_seconds)
        if retry_after is None:
            ceiling = min(
                self.retry_cap_seconds,
                self.retry_base_seconds * (2**attempt),
            )
            retry_after = random.uniform(0, ceiling)
        self.sleeper(retry_after)

    def load(self) -> Iterator[Mapping[str, object] | SourceRejection]:
        self.failed_page = None
        self.retry_count = 0
        page: int | str | None = 1
        visited: set[int | str] = set()
        while page is not None:
            if page in visited:
                raise SourceLoadError(f"REST API repeated pagination cursor: {page}")
            visited.add(page)
            response: httpx.Response | None = None
            for attempt in range(self.retries + 1):
                try:
                    response = self.client.get(self.endpoint, params={"page": page})
                except httpx.TransportError:
                    response = None
                if (
                    response is not None
                    and response.status_code not in RETRYABLE_STATUS_CODES
                ):
                    response.raise_for_status()
                    break
                if attempt < self.retries:
                    self.retry_count += 1
                    self._wait_before_retry(attempt, response)
            else:
                self.failed_page = page
                logger.error("REST ingestion stopped after retries on page %s", page)
                return

            if response is None:
                raise SourceLoadError("REST request completed without a response")
            try:
                body = response.json()
            except ValueError as exc:
                raise SourceLoadError(
                    f"REST page {page} returned invalid JSON"
                ) from exc
            if not isinstance(body, dict) or not isinstance(body.get("items"), list):
                raise SourceLoadError(f"REST page {page} must contain an 'items' list")
            next_page = body.get("next_page")
            if next_page is not None and (
                isinstance(next_page, bool) or not isinstance(next_page, (int, str))
            ):
                raise SourceLoadError(
                    f"REST page {page} has an invalid next_page cursor"
                )
            if isinstance(next_page, str) and not next_page.strip():
                raise SourceLoadError(f"REST page {page} has a blank next_page cursor")
            for item in body["items"]:
                if isinstance(item, Mapping):
                    yield item
                else:
                    yield SourceRejection(
                        self.name, None, "API item must be a JSON object"
                    )
            page = next_page


def make_rest_source(
    settings: IngestSettings,
    endpoint: str = "/tickets",
) -> RestSource:
    """Create a configured REST source without storing credentials in code."""
    if settings.api_base_url is None:
        raise ValueError("ATLAS_API_BASE_URL must be configured")
    headers = {"Accept": "application/json"}
    if settings.api_token:
        headers["Authorization"] = f"Bearer {settings.api_token}"
    client = httpx.Client(
        base_url=settings.api_base_url,
        headers=headers,
        timeout=settings.api_timeout_seconds,
    )
    return RestSource(
        client,
        endpoint,
        retries=settings.api_retries,
        retry_base_seconds=settings.retry_base_seconds,
        retry_cap_seconds=settings.retry_cap_seconds,
    )
