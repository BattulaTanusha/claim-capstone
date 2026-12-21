"""Load immutable Jinja prompt versions and identify their exact source."""

from hashlib import sha256

from jinja2 import Environment, PackageLoader, StrictUndefined

env = Environment(
    loader=PackageLoader("atlas.prompts", "templates"),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)

CURRENT = {"summarize": "v1", "qa": "v1", "ask": "v1"}


def render(name: str, version: str, **variables: object) -> str:
    """Render a named prompt version; missing variables raise immediately."""
    return env.get_template(f"{name}/{version}.j2").render(**variables)


def source_hash(name: str, version: str) -> str:
    """Return the first eight hex characters of a version's source SHA-256."""
    source, _, _ = env.loader.get_source(env, f"{name}/{version}.j2")
    return sha256(source.encode("utf-8")).hexdigest()[:8]


def prompt(
    name: str, version: str | None = None, **variables: object
) -> tuple[str, str]:
    """Return rendered prompt text and its name, version, and source hash."""
    selected_version = version or CURRENT[name]
    prompt_id = f"{name}@{selected_version}#{source_hash(name, selected_version)}"
    return render(name, selected_version, **variables), prompt_id
