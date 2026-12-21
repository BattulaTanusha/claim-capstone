import asyncio

import pytest
from claimsense.agent.llm_assessment import ExclusionAssessment, assess_exclusion


def fake_completion(monkeypatch, parsed, usage=None):
    async def complete(response_model, messages):
        return parsed, usage or {"input_tokens": 100, "output_tokens": 20}
    monkeypatch.setattr("claimsense.agent.llm_assessment.structured_completion", complete)

def test_structured_exclusion_result_is_validated_and_costed(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("EXCLUSION_CONFIDENCE_THRESHOLD", "0.75")
    parsed = ExclusionAssessment(applies=True, clause_id="MOTOR-4.2", evidence="Learner driver without instructor", confidence=.95, rationale="The driver lacked the required supervision.")
    fake_completion(monkeypatch, parsed)
    result = asyncio.run(assess_exclusion("Learner driver alone", [{"clause_id":"MOTOR-4.2","text":"..."}]))
    assert result["applies"] is True and result["clause_id"] == "MOTOR-4.2"
    assert result["tokens"] == 120 and result["cost_usd"] > 0

def test_unknown_model_clause_is_rejected(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    parsed = ExclusionAssessment(applies=True, clause_id="HOME-4.1", evidence="Leak", confidence=.99, rationale="Excluded.")
    fake_completion(monkeypatch, parsed)
    with pytest.raises(ValueError, match="outside retrieved evidence"):
        asyncio.run(assess_exclusion("Slow leak", [{"clause_id":"MOTOR-4.2","text":"..."}]))

def test_low_confidence_does_not_establish_exclusion(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    parsed = ExclusionAssessment(applies=True, clause_id="HOME-4.1", evidence="Maybe", confidence=.4, rationale="Uncertain.")
    fake_completion(monkeypatch, parsed)
    result = asyncio.run(assess_exclusion("Some moisture", [{"clause_id":"HOME-4.1","text":"..."}]))
    assert result["applies"] is False and result["clause_id"] is None
