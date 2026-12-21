import asyncio
from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tracers.context import collect_runs

from atlas.chains.pipeline import (
    REFUSAL,
    A13Intent,
    build_classifier,
    build_pipeline,
    clean,
)


def _fake_model(*answers: str) -> GenericFakeChatModel:
    return GenericFakeChatModel(
        messages=iter(AIMessage(content=answer) for answer in answers)
    )


def _classifier(intent: str) -> RunnableLambda:
    return RunnableLambda(lambda _: intent, name="fake_classifier")


class _StructuredFakeChatModel(GenericFakeChatModel):
    def with_structured_output(self, schema: Any, **_kwargs: Any) -> RunnableLambda:
        del _kwargs
        if schema is not A13Intent:
            raise AssertionError("A13 classifier must use the A13Intent schema")

        def parse_intent(value: Any) -> A13Intent:
            content = self.invoke(value).content
            if not isinstance(content, str):
                raise TypeError("Fake classifier response must be text")
            return schema.model_validate_json(content)

        return RunnableLambda(parse_intent, name="fake_structured_output")


def _retriever(documents: list[Document]) -> RunnableLambda:
    return RunnableLambda(lambda _: documents, name="fake_retriever")


def _run_names(run) -> list[str]:
    names = [run.name]
    for child in run.child_runs or []:
        names.extend(_run_names(child))
    return names


def test_clean_normalizes_spaces_whitespace_and_repeated_punctuation() -> None:
    assert clean({"question": "  vpn   619??  "}) == "vpn 619?"
    assert clean({"question": "\tVPN\n  drops!!!  "}) == "VPN drops!"


def test_clean_rejects_missing_or_non_string_question() -> None:
    try:
        clean({"message": "vpn"})
    except TypeError as error:
        assert "question" in str(error)
    else:
        raise AssertionError("Expected a missing question to fail")


def test_structured_classifier_integrates_with_injected_classifier_pipeline() -> None:
    documents = [
        Document(
            page_content="Allow UDP ports 500 and 4500.",
            metadata={"title": "VPN error 619"},
        )
    ]
    classifier_model = _StructuredFakeChatModel(
        messages=iter([AIMessage(content='{"kind":"kb"}')])
    )
    pipeline = build_pipeline(
        _fake_model("Allow UDP ports 500 and 4500 [1]."),
        build_classifier(classifier_model),
        _retriever(documents),
    )

    answer = pipeline.invoke({"question": "VPN error 619"})

    assert answer == "Allow UDP ports 500 and 4500 [1]."


def test_kb_route_retrieves_documents_and_returns_parsed_text() -> None:
    documents = [
        Document(
            page_content="Allow UDP ports 500 and 4500.",
            metadata={"doc_id": "kb-43", "title": "VPN error 619"},
        )
    ]
    queries: list[str] = []
    retriever = RunnableLambda(
        lambda query: (queries.append(query), documents)[1],
        name="recording_retriever",
    )
    pipeline = build_pipeline(
        _fake_model("Allow UDP ports 500 and 4500 [1]."),
        _classifier("kb"),
        retriever,
    )

    answer = pipeline.invoke({"question": "  VPN   error 619?? "})

    assert answer == "Allow UDP ports 500 and 4500 [1]."
    assert isinstance(answer, str)
    assert queries == ["VPN error 619?"]


def test_chat_route_generates_response_without_retrieval() -> None:
    retriever_calls: list[bool] = []
    pipeline = build_pipeline(
        _fake_model("Hello!"),
        _classifier("chat"),
        RunnableLambda(
            lambda _: retriever_calls.append(True),
            name="must_not_retrieve",
        ),
    )

    answer = pipeline.invoke({"question": "  Hi   there!! "})

    assert answer == "Hello!"
    assert isinstance(answer, str)
    assert retriever_calls == []


def test_other_route_returns_fixed_ai_message_before_final_text_parser() -> None:
    pipeline = build_pipeline(
        _fake_model("unused"),
        _classifier("other"),
        _retriever([]),
    )

    with collect_runs() as callback:
        answer = pipeline.invoke({"question": "Write a poem"})

    route_runs = [
        run for run in callback.traced_runs[0].child_runs or [] if run.name == "3_route"
    ]
    assert answer == "I can only help with IT questions."
    assert isinstance(answer, str)
    assert route_runs
    assert route_runs[0].outputs["output"] == REFUSAL
    assert isinstance(route_runs[0].outputs["output"], AIMessage)
    assert (
        route_runs[0].outputs["output"].content == "I can only help with IT questions."
    )


@pytest.mark.parametrize("intent", ["kb", "chat", "other"])
def test_all_routes_have_complete_named_stage_traces(intent: str) -> None:
    classifier_model = _StructuredFakeChatModel(
        messages=iter([AIMessage(content=f'{{"kind":"{intent}"}}')])
    )
    pipeline = build_pipeline(
        _fake_model("Answer [1]."),
        build_classifier(classifier_model),
        _retriever(
            [
                Document(
                    page_content="The source.",
                    metadata={"title": "Guide"},
                )
            ]
        ),
    )

    with collect_runs() as callback:
        pipeline.invoke({"question": "Question"})

    names = _run_names(callback.traced_runs[0])
    assert {"1_normalise", "2_classify", "3_route", "4_text"} <= set(names)
    assert {"classify", "intent_label"} <= set(names)
    assert "RunnableLambda" not in names
    assert all(name for name in names)


@pytest.mark.parametrize(
    ("intent", "expected"),
    [
        ("kb", "Answer [1]."),
        ("chat", "A streamed answer."),
        ("other", REFUSAL.content),
    ],
)
def test_pipeline_streams_all_routes(intent: str, expected: str) -> None:
    classifier_model = _StructuredFakeChatModel(
        messages=iter([AIMessage(content=f'{{"kind":"{intent}"}}')])
    )
    pipeline = build_pipeline(
        _fake_model(expected),
        build_classifier(classifier_model),
        _retriever(
            [Document(page_content="The source.", metadata={"title": "Guide"})]
            if intent == "kb"
            else []
        ),
    )

    chunks = list(pipeline.stream({"question": "Hello"}))

    assert chunks
    assert "".join(chunks) == expected
    assert all(isinstance(chunk, str) for chunk in chunks)
    if intent != "other":
        assert len(chunks) > 1


def test_async_pipeline_streaming_works_without_live_models() -> None:
    async def collect() -> list[str]:
        pipeline = build_pipeline(
            _fake_model("Async response."),
            _classifier("chat"),
            _retriever([]),
        )
        return [chunk async for chunk in pipeline.astream({"question": "Hello"})]

    chunks = asyncio.run(collect())

    assert "".join(chunks) == "Async response."
