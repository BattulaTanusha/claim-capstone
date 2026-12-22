import asyncio

import claimsense.agent.model_client as model_client
import httpx
import pytest
from claimsense.agent.model_client import structured_completion
from claimsense.agent.policy_qa import PolicyAnswer, answer_policy_question


def test_policy_answer_validates_citations_against_retrieved_clauses(monkeypatch):
    async def fake_completion(response_model, messages):
        return PolicyAnswer(answer="The deductible applies.", citations=["MOTOR-5.1"]), {
            "input_tokens": 30,
            "output_tokens": 10,
        }

    monkeypatch.setattr("claimsense.agent.policy_qa.structured_completion", fake_completion)
    result = asyncio.run(
        answer_policy_question(
            "How does the deductible apply?",
            [],
            {"claim_id": "CLM-1"},
            {"deductible": 5000},
            [{"clause_id": "MOTOR-5.1", "title": "Settlement", "text": "..."}],
        )
    )
    assert result["answer"] == "The deductible applies."
    assert result["citations"] == ["MOTOR-5.1"]
    assert result["tokens"] == 40


def test_policy_answer_rejects_unknown_citations(monkeypatch):
    async def fake_completion(response_model, messages):
        return PolicyAnswer(answer="It is covered.", citations=["HOME-4.1"]), {
            "input_tokens": 1,
            "output_tokens": 1,
        }

    monkeypatch.setattr("claimsense.agent.policy_qa.structured_completion", fake_completion)
    with pytest.raises(ValueError, match="outside retrieved evidence"):
        asyncio.run(
            answer_policy_question(
                "Is it covered?",
                [],
                {"claim_id": "CLM-1"},
                {},
                [{"clause_id": "MOTOR-5.1", "title": "Settlement", "text": "..."}],
            )
        )


def test_structured_completion_defaults_empty_base_url(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "")
    monkeypatch.setenv("MAX_TOKENS_PER_CLAIM", "120")
    requests = []

    class MockClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, headers, json):
            requests.append((url, headers, json))
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "choices": [{"message": {"content": '{"answer":"ok","citations":[]}'}}],
                    "usage": {
                        "prompt_tokens": 2,
                        "completion_tokens": 3,
                        "total_tokens": 5,
                        "cost_usd": 0.0007,
                    },
                },
            )

    monkeypatch.setattr("claimsense.agent.model_client.httpx.AsyncClient", lambda timeout: MockClient())
    parsed, usage = asyncio.run(structured_completion(PolicyAnswer, [{"role": "user", "content": "question"}]))
    assert parsed.answer == "ok"
    assert usage == {
        "input_tokens": 2,
        "output_tokens": 3,
        "total_tokens": 5,
        "cost_usd": 0.0007,
    }
    assert requests[0][0] == "https://api.openai.com/v1/chat/completions"
    schema_instruction = requests[0][2]["messages"][-1]["content"]
    assert '"answer"' in schema_instruction
    assert '"citations"' in schema_instruction
    assert requests[0][2]["max_tokens"] == 120


def test_structured_completion_does_not_invent_missing_provider_usage(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "")

    class MockClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, headers, json):
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "choices": [{"message": {"content": '{"answer":"ok","citations":[]}'}}],
                },
            )

    monkeypatch.setattr(model_client, "langsmith_tracing_enabled", lambda: False)
    monkeypatch.setattr(model_client.httpx, "AsyncClient", lambda timeout: MockClient())

    _, usage = asyncio.run(
        structured_completion(PolicyAnswer, [{"role": "user", "content": "question"}])
    )

    assert usage == {}