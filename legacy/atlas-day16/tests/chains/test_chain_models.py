from atlas.chains.models import build_models
from atlas.llm.settings import LLMSettings


def test_factory_reuses_existing_configuration_without_requests() -> None:
    settings = LLMSettings(
        api_key="test-key",
        base_url="https://llm.example.test/v1",
        model="existing-answer-model",
        timeout_seconds=17,
    )

    models = build_models(settings)

    assert models.answer is models.rewrite
    assert models.answer.model_name == "existing-answer-model"
    assert str(models.answer.openai_api_base).rstrip("/") == (
        "https://llm.example.test/v1"
    )
    assert models.answer.openai_api_key.get_secret_value() == "test-key"
    assert models.answer.request_timeout == 17
    assert models.answer.temperature == 0.0


def test_factory_configures_separate_rewrite_model_when_requested() -> None:
    models = build_models(
        LLMSettings(
            api_key="test-key",
            model="existing-answer-model",
            rewrite_model="existing-small-model",
        )
    )

    assert models.answer is not models.rewrite
    assert models.answer.model_name == "existing-answer-model"
    assert models.rewrite.model_name == "existing-small-model"
