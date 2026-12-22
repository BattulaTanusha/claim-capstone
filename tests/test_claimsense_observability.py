import asyncio
import json
from contextlib import contextmanager

import claimsense.agent.model_client as model_client
import claimsense.mcp_client as mcp_client
import claimsense.observability as observability
import pytest
from claimsense.agent.llm_assessment import ExclusionAssessment
from claimsense.observability import (
    REGISTRY,
    instrument_node,
    langsmith_tracing_enabled,
    record_graph_run,
    sanitize_langsmith_payload,
    sanitize_trace_metadata,
    sanitize_trace_payload,
    worker_trace_context,
)
from langsmith.run_helpers import _extract_usage
from prometheus_client import generate_latest


def test_instrument_node_records_sync_success_and_duration():
    node_name = "test_sync_metric_node"
    node = instrument_node(node_name, lambda state: {"value": state["value"] + 1})

    assert node({"value": 2}) == {"value": 3}

    metrics = generate_latest(REGISTRY).decode()
    assert f'claimsense_graph_node_executions_total{{node="{node_name}",outcome="success"}} 1.0' in metrics
    assert f'claimsense_graph_node_duration_seconds_count{{node="{node_name}"}} 1.0' in metrics


def test_instrument_node_records_async_errors_and_reraises():
    node_name = "test_async_metric_node"

    async def failing_node(state):
        raise ValueError("node failure")

    node = instrument_node(node_name, failing_node)
    with pytest.raises(ValueError, match="node failure"):
        asyncio.run(node({}))

    metrics = generate_latest(REGISTRY).decode()
    assert f'claimsense_graph_node_executions_total{{node="{node_name}",outcome="error"}} 1.0' in metrics


def test_record_graph_run_tracks_low_cardinality_outcome():
    record_graph_run("awaiting_approval", 0.25)

    metrics = generate_latest(REGISTRY).decode()
    assert 'claimsense_graph_runs_total{outcome="awaiting_approval"} 1.0' in metrics
    assert "claimsense_graph_run_duration_seconds_count 1.0" in metrics


def test_langsmith_tracing_requires_explicit_enablement_and_key(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    assert langsmith_tracing_enabled() is False

    monkeypatch.setenv("LANGSMITH_API_KEY", "unit-test-key")
    assert langsmith_tracing_enabled() is True


def test_trace_sanitization_removes_sensitive_values_and_identifiers():
    payload = {
        "claim_id": "CLM-123",
        "claim": {
            "name": "Asha Example",
            "email": "asha@example.test",
            "phone": "+919876543210",
            "pan": "ABCDE1234F",
            "aadhaar": "1234 5678 9012",
            "claimant_statement": "My name is Asha Example.",
            "claimed_amount": 125000,
        },
        "messages": [{"role": "user", "content": "asha@example.test"}],
        "usage_metadata": {"input_tokens": 12, "output_tokens": 4},
        "execution_id": "opaque-job-uuid",
    }

    safe = json.dumps(sanitize_trace_payload(payload))

    for sensitive_value in (
        "CLM-123",
        "Asha Example",
        "asha@example.test",
        "+919876543210",
        "ABCDE1234F",
        "1234 5678 9012",
        "125000",
    ):
        assert sensitive_value not in safe
    assert "opaque-job-uuid" in safe
    assert '"input_tokens": 12' in safe
    assert sanitize_trace_metadata(
        {"execution_id": "opaque-job-uuid", "thread_id": "thread-secret"}
    ) == {"execution_id": "opaque-job-uuid"}


def test_langsmith_anonymizer_redacts_exception_details_and_keeps_type():
    safe = sanitize_langsmith_payload(
        {"error": "ValueError: Asha Example asha@example.test"}
    )

    assert safe == {"error": "ValueError: [REDACTED]"}


def test_llm_trace_output_keeps_usage_only_and_redacts_response():
    result = ExclusionAssessment(
        applies=False,
        evidence="Asha Example, asha@example.test",
        confidence=0.2,
        rationale="Asha Example, asha@example.test",
    )

    safe = model_client._trace_llm_outputs(
        (
            result,
            {
                "input_tokens": 18,
                "output_tokens": 7,
                "total_tokens": 25,
                "cost_usd": 0.002,
            },
        )
    )

    assert safe["usage_metadata"] == {
        "input_tokens": 18,
        "output_tokens": 7,
        "total_tokens": 25,
        "total_cost": 0.002,
    }
    trace_config = model_client._traced_structured_completion.__traceable_config__
    processed_outputs = trace_config["process_outputs"](
        (result, {"input_tokens": 18, "output_tokens": 7, "total_tokens": 25})
    )

    class RunTreeStub:
        metadata = {}

    assert _extract_usage(run_tree=RunTreeStub(), outputs=processed_outputs) == {
        "input_tokens": 18,
        "output_tokens": 7,
        "total_tokens": 25,
    }
    assert sanitize_langsmith_payload(safe)["usage_metadata"] == safe["usage_metadata"]
    assert "Asha Example" not in json.dumps(safe)
    assert "asha@example.test" not in json.dumps(safe)


def test_llm_trace_omits_usage_when_provider_does_not_report_it():
    result = ExclusionAssessment(
        applies=False,
        evidence="",
        confidence=0.2,
        rationale="No evidence",
    )

    assert "usage_metadata" not in model_client._trace_llm_outputs((result, {}))


def test_llm_trace_does_not_derive_missing_total_tokens():
    result = ExclusionAssessment(
        applies=False,
        evidence="",
        confidence=0.2,
        rationale="No evidence",
    )

    safe = model_client._trace_llm_outputs(
        (result, {"input_tokens": 18, "output_tokens": 7})
    )

    assert safe["usage_metadata"] == {"input_tokens": 18, "output_tokens": 7}


def test_llm_trace_inputs_redact_prompt_content():
    safe = model_client._trace_llm_inputs(
        {
            "response_model": ExclusionAssessment,
            "messages": [
                {"role": "system", "content": "Safe instructions"},
                {"role": "user", "content": "Asha Example, asha@example.test"},
            ],
        }
    )
    serialized = json.dumps(sanitize_trace_payload(safe))

    assert "gpt-4o-mini" in serialized
    assert "Asha Example" not in serialized
    assert "asha@example.test" not in serialized
    assert "[REDACTED]" in serialized


def test_mcp_trace_helpers_exclude_argument_and_result_values():
    tool_input = mcp_client._trace_tool_inputs(
        {
            "tool_name": "get_claim_tool",
            "arguments": {"claim_id": "CLM-123", "customer_email": "asha@example.test"},
        }
    )
    tool_output = mcp_client._trace_tool_outputs(
        {"claimant_name": "Asha Example", "email": "asha@example.test"}
    )

    assert "get_claim_tool" in json.dumps(sanitize_trace_payload(tool_input))
    assert "CLM-123" not in json.dumps(tool_input)
    assert "asha@example.test" not in json.dumps(tool_input)
    assert "Asha Example" not in json.dumps(tool_output)
    assert "asha@example.test" not in json.dumps(tool_output)


def test_structured_completion_uses_traced_or_untraced_path(monkeypatch):
    calls = []

    async def fake_traced(response_model, messages):
        calls.append("traced")
        return "traced-result"

    async def fake_untraced(response_model, messages):
        calls.append("untraced")
        return "untraced-result"

    monkeypatch.setattr(model_client, "_traced_structured_completion", fake_traced)
    monkeypatch.setattr(model_client, "_structured_completion_impl", fake_untraced)
    monkeypatch.setattr(model_client, "langsmith_tracing_enabled", lambda: True)
    assert asyncio.run(model_client.structured_completion(dict, [])) == "traced-result"
    monkeypatch.setattr(model_client, "langsmith_tracing_enabled", lambda: False)
    assert asyncio.run(model_client.structured_completion(dict, [])) == "untraced-result"
    assert calls == ["traced", "untraced"]


def test_mcp_calls_use_traced_or_untraced_path(monkeypatch):
    calls = []

    async def fake_traced(tool_name, arguments, *, write=False):
        calls.append(("traced", tool_name, write))
        return {"ok": True}

    async def fake_untraced(tool_name, arguments, *, write=False):
        calls.append(("untraced", tool_name, write))
        return {"ok": True}

    monkeypatch.setattr(mcp_client, "_traced_call_mcp", fake_traced)
    monkeypatch.setattr(mcp_client, "_call_mcp", fake_untraced)
    monkeypatch.setattr(mcp_client, "langsmith_tracing_enabled", lambda: True)
    assert asyncio.run(mcp_client.call_mcp("get_claim_tool", {"claim_id": "CLM-1"})) == {"ok": True}
    monkeypatch.setattr(mcp_client, "langsmith_tracing_enabled", lambda: False)
    assert asyncio.run(mcp_client.call_mcp("get_claim_tool", {"claim_id": "CLM-1"})) == {"ok": True}
    assert calls == [
        ("traced", "get_claim_tool", False),
        ("untraced", "get_claim_tool", False),
    ]


def test_worker_trace_context_uses_safe_client_and_correlates_resume(monkeypatch):
    captured = []
    client_options = []

    class FakeClient:
        def __init__(self, **kwargs):
            client_options.append(kwargs)

    @contextmanager
    def fake_tracing_context(**kwargs):
        captured.append(kwargs)
        yield

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "unit-test-key")
    monkeypatch.setenv("LANGSMITH_PROJECT", "ClaimSense-Test")
    monkeypatch.setattr(observability, "Client", FakeClient)
    monkeypatch.setattr(observability, "_LANGSMITH_CLIENT", None)
    monkeypatch.setattr(observability, "tracing_context", fake_tracing_context)

    for phase in ("initial", "resume"):
        with worker_trace_context(phase, "opaque-job-uuid"):
            pass

    assert [context["metadata"]["execution_phase"] for context in captured] == [
        "initial",
        "resume",
    ]
    assert all(
        context["metadata"]["execution_id"] == "opaque-job-uuid"
        and context["project_name"] == "ClaimSense-Test"
        and context["enabled"] is True
        for context in captured
    )
    assert client_options[0]["api_key"] == "unit-test-key"
    assert client_options[0]["anonymizer"] is sanitize_langsmith_payload


def test_worker_tracing_disables_cleanly_without_api_key(monkeypatch):
    contexts = []

    @contextmanager
    def fake_tracing_context(**kwargs):
        contexts.append(kwargs)
        yield

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.setattr(observability, "tracing_context", fake_tracing_context)

    with worker_trace_context("initial", "opaque-job-uuid"):
        pass

    assert contexts == [{"enabled": False}]


def test_worker_tracing_setup_failure_does_not_break_processing(monkeypatch):
    contexts = []

    class BrokenClient:
        def __init__(self, **kwargs):
            raise RuntimeError("trace service unavailable")

    @contextmanager
    def fake_tracing_context(**kwargs):
        contexts.append(kwargs)
        yield

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "unit-test-key")
    monkeypatch.setattr(observability, "Client", BrokenClient)
    monkeypatch.setattr(observability, "_LANGSMITH_CLIENT", None)
    monkeypatch.setattr(observability, "tracing_context", fake_tracing_context)

    with worker_trace_context("initial", "opaque-job-uuid"):
        contexts.append({"processing": "continued"})

    assert contexts == [{"enabled": False}, {"processing": "continued"}]


def test_worker_trace_context_preserves_application_errors(monkeypatch):
    observed_errors = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

    @contextmanager
    def fake_tracing_context(**kwargs):
        try:
            yield
        except ValueError as error:
            observed_errors.append(str(error))
            raise

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "unit-test-key")
    monkeypatch.setattr(observability, "Client", FakeClient)
    monkeypatch.setattr(observability, "_LANGSMITH_CLIENT", None)
    monkeypatch.setattr(observability, "tracing_context", fake_tracing_context)

    with pytest.raises(ValueError, match="business failure"):
        with worker_trace_context("initial", "opaque-job-uuid"):
            raise ValueError("business failure")

    assert observed_errors == ["business failure"]
