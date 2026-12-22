"""Prometheus metrics for ClaimSense graph execution."""
from __future__ import annotations

import inspect
import logging
import os
import re
import time
from collections.abc import Callable
from contextlib import contextmanager
from functools import wraps
from typing import Any

from langsmith import Client
from langsmith.run_helpers import tracing_context
from prometheus_client import CollectorRegistry, Counter, Histogram

logger = logging.getLogger(__name__)

REGISTRY = CollectorRegistry(auto_describe=True)
_LANGSMITH_CLIENT: Client | None = None
_MISSING_KEY_WARNING_EMITTED = False

_SAFE_STRING_KEYS = {
    "execution_id",
    "execution_phase",
    "langgraph_node",
    "ls_model_name",
    "ls_provider",
    "model",
    "model_name",
    "node",
    "outcome",
    "phase",
    "response_schema",
    "result_type",
    "role",
    "service",
    "status",
    "tool_name",
    "workflow",
}
_SAFE_NUMBER_KEYS = {
    "cost_usd",
    "input_characters",
    "input_tokens",
    "latency_ms",
    "message_count",
    "output_tokens",
    "result_field_count",
    "result_item_count",
    "step_count",
    "total_cost",
    "total_tokens",
}
_SAFE_METADATA_KEYS = _SAFE_STRING_KEYS | {
    "langgraph_step",
    "langgraph_task_idx",
    "langgraph_triggers",
}
_ERROR_TYPE_PATTERN = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.]*)\s*:")

GRAPH_NODE_EXECUTIONS = Counter(
    "claimsense_graph_node_executions_total",
    "LangGraph node executions by node and outcome.",
    ("node", "outcome"),
    registry=REGISTRY,
)
GRAPH_NODE_DURATION = Histogram(
    "claimsense_graph_node_duration_seconds",
    "Time spent executing each LangGraph node.",
    ("node",),
    registry=REGISTRY,
)
GRAPH_RUNS = Counter(
    "claimsense_graph_runs_total",
    "Worker graph passes by final outcome.",
    ("outcome",),
    registry=REGISTRY,
)
GRAPH_RUN_DURATION = Histogram(
    "claimsense_graph_run_duration_seconds",
    "Duration of a worker graph pass, including persistence.",
    registry=REGISTRY,
)
INTELLIGENCE_TASKS = Counter(
    "claimsense_intelligence_tasks_total",
    "Optional specialist task outcomes by agent and status.",
    ("agent", "status"),
    registry=REGISTRY,
)
INTELLIGENCE_TASK_DURATION = Histogram(
    "claimsense_intelligence_task_duration_seconds",
    "Duration of optional specialist task processing.",
    ("agent",),
    registry=REGISTRY,
)
LEAKAGE_VARIANCE_COUNT = Counter(
    "claimsense_leakage_variance_count_total",
    "Completed leakage checks grouped by variance classification.",
    ("variance_type",),
    registry=REGISTRY,
)
LEAKAGE_VARIANCE_ABS_INR = Histogram(
    "claimsense_leakage_variance_abs_inr",
    "Absolute amount of independently calculated payout variances in INR.",
    registry=REGISTRY,
)
RELATIONSHIP_MATCHES_PER_CLAIM = Histogram(
    "claimsense_relationship_matches_per_claim",
    "Number of structured claim relationships returned per task.",
    registry=REGISTRY,
)


def instrument_node(node_name: str, node: Callable[..., Any]) -> Callable[..., Any]:
    if inspect.iscoroutinefunction(node):
        @wraps(node)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            outcome = "success"
            try:
                return await node(*args, **kwargs)
            except BaseException:
                outcome = "error"
                raise
            finally:
                GRAPH_NODE_EXECUTIONS.labels(node=node_name, outcome=outcome).inc()
                GRAPH_NODE_DURATION.labels(node=node_name).observe(time.perf_counter() - started)

        return async_wrapper

    @wraps(node)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        outcome = "success"
        try:
            return node(*args, **kwargs)
        except BaseException:
            outcome = "error"
            raise
        finally:
            GRAPH_NODE_EXECUTIONS.labels(node=node_name, outcome=outcome).inc()
            GRAPH_NODE_DURATION.labels(node=node_name).observe(time.perf_counter() - started)

    return sync_wrapper


def record_graph_run(outcome: str, duration_seconds: float) -> None:
    GRAPH_RUNS.labels(outcome=outcome).inc()
    GRAPH_RUN_DURATION.observe(duration_seconds)


def sanitize_trace_payload(value: Any, key: str | None = None) -> Any:
    if key in _SAFE_NUMBER_KEYS:
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else "[REDACTED]"
    if key in _SAFE_STRING_KEYS:
        return value if isinstance(value, str) else "[REDACTED]"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, dict):
        return {
            str(child_key): sanitize_trace_payload(child_value, str(child_key))
            for child_key, child_value in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_trace_payload(item) for item in value]
    return "[REDACTED]"


def sanitize_trace_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        key: sanitize_trace_payload(value, key)
        for key, value in metadata.items()
        if key in _SAFE_METADATA_KEYS
    }


def sanitize_langsmith_payload(value: dict[str, Any]) -> dict[str, Any]:
    if set(value) == {"error"}:
        error = value["error"]
        if isinstance(error, str):
            match = _ERROR_TYPE_PATTERN.match(error)
            error_type = match.group(1) if match else "Exception"
            return {"error": f"{error_type}: [REDACTED]"}
        return {"error": "[REDACTED]"}
    if set(value).issubset(_SAFE_METADATA_KEYS):
        return sanitize_trace_metadata(value)
    return sanitize_trace_payload(value)


def langsmith_tracing_enabled() -> bool:
    global _MISSING_KEY_WARNING_EMITTED
    requested = os.getenv("LANGSMITH_TRACING", "").strip().lower() in {"1", "true", "yes"}
    if requested and not os.getenv("LANGSMITH_API_KEY"):
        if not _MISSING_KEY_WARNING_EMITTED:
            logger.warning("LangSmith tracing requested without LANGSMITH_API_KEY; tracing is disabled")
            _MISSING_KEY_WARNING_EMITTED = True
        return False
    return requested


def _langsmith_client() -> Client:
    global _LANGSMITH_CLIENT
    if _LANGSMITH_CLIENT is None:
        _LANGSMITH_CLIENT = Client(
            api_key=os.environ["LANGSMITH_API_KEY"],
            anonymizer=sanitize_langsmith_payload,
            tracing_error_callback=lambda error: logger.warning(
                "LangSmith trace export failed (%s); continuing without tracing",
                type(error).__name__,
            ),
        )
    return _LANGSMITH_CLIENT


@contextmanager
def worker_trace_context(phase: str, execution_id: str):
    if not langsmith_tracing_enabled():
        with tracing_context(enabled=False):
            yield
        return

    try:
        context = tracing_context(
            project_name=os.getenv("LANGSMITH_PROJECT", "ClaimSense"),
            client=_langsmith_client(),
            enabled=True,
            tags=["claimsense", "worker"],
            metadata={
                "service": "claimsense-worker",
                "workflow": "claim_triage",
                "execution_id": execution_id,
                "execution_phase": phase,
            },
        )
        context.__enter__()
    except Exception as error:
        logger.warning(
            "LangSmith tracing setup failed (%s); continuing without tracing",
            type(error).__name__,
        )
        with tracing_context(enabled=False):
            yield
        return

    try:
        yield
    except BaseException as error:
        try:
            context.__exit__(type(error), error, error.__traceback__)
        except Exception as tracing_error:
            logger.warning(
                "LangSmith trace finalization failed (%s); continuing",
                type(tracing_error).__name__,
            )
        raise
    else:
        try:
            context.__exit__(None, None, None)
        except Exception as error:
            logger.warning(
                "LangSmith trace finalization failed (%s); continuing",
                type(error).__name__,
            )
