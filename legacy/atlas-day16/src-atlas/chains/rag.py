"""Composable LCEL orchestration for Atlas's existing RAG behavior."""

from collections.abc import Mapping
from functools import partial
from typing import cast

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.runnables import (
    Runnable,
    RunnableBranch,
    RunnableLambda,
    RunnablePassthrough,
)

from atlas.chains.models import ChatModels
from atlas.llm.contracts import LLMClient
from atlas.llm.settings import LLMSettings
from atlas.prompts import prompt
from atlas.rag.ask import (
    NOT_FOUND,
    Answer,
    check,
    cited,
    format_docs,
    retrieve_hits,
    rewrite_query,
)
from atlas.rag.settings import RAGSettings
from atlas.rag.store import Hit, SearchFilters, Store

type ChainState = dict[str, object]

ANSWER_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "answer",
        "strict": True,
        "schema": Answer.model_json_schema(),
    },
}


async def _rewrite_stage(
    inputs: Mapping[str, object],
    *,
    llm: LLMClient,
    settings: LLMSettings,
    rag_settings: RAGSettings,
) -> str:
    history = _history(inputs.get("history"))
    return await rewrite_query(
        llm,
        _question(inputs),
        settings,
        history=history,
        rag_settings=rag_settings,
    )


async def _retrieve_stage(
    inputs: Mapping[str, object],
    *,
    store: Store,
    rag_settings: RAGSettings,
) -> list[Hit]:
    return await retrieve_hits(
        store,
        cast(str, inputs["rewritten_query"]),
        filters=_filters(inputs.get("filters")),
        rag_settings=rag_settings,
    )


def _format_documents(inputs: Mapping[str, object]) -> str:
    return format_docs(cast(list[Hit], inputs["hits"]))


def _build_prompt_data(inputs: Mapping[str, object]) -> dict[str, str]:
    text, prompt_id = prompt(
        "ask",
        question=_question(inputs),
        context=cast(str, inputs["context"]),
    )
    return {"prompt_text": text, "prompt_id": prompt_id}


def _prompt_text(inputs: Mapping[str, object]) -> str:
    prompt_data = cast(dict[str, str], inputs["prompt_data"])
    return prompt_data["prompt_text"]


def _select_prompt_inputs(inputs: Mapping[str, object]) -> dict[str, object]:
    history = _history(inputs.get("history")) or []
    messages = [
        ("human" if turn["role"] == "user" else "ai", turn["content"])
        for turn in history
    ]
    return {"prompt_text": _prompt_text(inputs), "history": messages}


def _select_prompt_id(inputs: Mapping[str, object]) -> str:
    prompt_data = cast(dict[str, str], inputs["prompt_data"])
    return prompt_data["prompt_id"]


def _can_answer(inputs: Mapping[str, object]) -> bool:
    return bool(inputs["hits"])


def _no_evidence_answer(_: Mapping[str, object]) -> str:
    return NOT_FOUND.model_dump_json()


def _validate_answer(inputs: Mapping[str, object]) -> Answer:
    proposed = Answer.model_validate_json(cast(str, inputs["raw_answer"]))
    return check(proposed, cast(list[Hit], inputs["hits"]))


def _answer_text(inputs: Mapping[str, object]) -> str:
    return cast(Answer, inputs["validated_answer"]).text


def _validated_citations(inputs: Mapping[str, object]) -> list[int]:
    answer = cast(Answer, inputs["validated_answer"])
    return sorted(cited(answer.text)) if answer.found else []


def _question(inputs: Mapping[str, object]) -> str:
    question = inputs.get("question")
    if not isinstance(question, str):
        raise TypeError("RAG chain input 'question' must be a string")
    return question


def _history(value: object) -> list[dict[str, str]] | None:
    if value is None:
        return None
    if not isinstance(value, list) or any(
        not isinstance(turn, dict)
        or not isinstance(turn.get("role"), str)
        or not isinstance(turn.get("content"), str)
        for turn in value
    ):
        raise TypeError("RAG chain 'history' must be a list of role/content messages")
    return cast(list[dict[str, str]], value)


def _filters(value: object) -> SearchFilters | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TypeError("RAG chain 'filters' must be a mapping")
    return cast(SearchFilters, value)


def build_rag_chain(
    models: ChatModels,
    llm: LLMClient,
    store: Store,
    settings: LLMSettings,
    *,
    rag_settings: RAGSettings,
) -> Runnable[ChainState, ChainState]:
    """Build a named LCEL chain while reusing Atlas's retrieval and validation."""
    rewrite = RunnableLambda(
        partial(
            _rewrite_stage,
            llm=llm,
            settings=settings,
            rag_settings=rag_settings,
        ),
        name="Rewrite query",
    ).with_config(run_name="rewrite", tags=["rewrite"])
    retriever = RunnableLambda(
        partial(_retrieve_stage, store=store, rag_settings=rag_settings),
        name="Retrieve",
    ).with_config(run_name="atlas_retriever", tags=["atlas", "rag-v2"])
    format_documents = RunnableLambda(
        _format_documents,
        name="Format documents",
    )
    prompt_data = RunnableLambda(_build_prompt_data, name="Build prompt")
    prompt_template = ChatPromptTemplate.from_messages(
        [
            MessagesPlaceholder(variable_name="history"),
            ("human", "{prompt_text}"),
        ]
    ).with_config(run_name="build_prompt_template")
    output_parser = StrOutputParser().with_config(run_name="Parse output")
    answer_model = models.answer.bind(
        response_format=ANSWER_RESPONSE_FORMAT,
    ).with_config(run_name="generate_answer", tags=["answer"])
    generate_answer = (
        RunnableLambda(_select_prompt_inputs, name="Select prompt and history")
        | prompt_template
        | answer_model
        | output_parser
    )
    no_evidence = (
        RunnableLambda(_no_evidence_answer, name="No evidence response") | output_parser
    )
    answer_path = RunnableBranch(
        (_can_answer, generate_answer),
        no_evidence,
    ).with_config(run_name="Generate answer")

    return (
        RunnablePassthrough.assign(rewritten_query=rewrite)
        .assign(hits=retriever)
        .assign(context=format_documents)
        .assign(prompt_data=prompt_data)
        .assign(prompt_text=RunnableLambda(_prompt_text, name="Select built prompt"))
        .assign(prompt_id=RunnableLambda(_select_prompt_id, name="Select prompt ID"))
        .assign(raw_answer=answer_path)
        .assign(
            validated_answer=RunnableLambda(
                _validate_answer, name="Citation validation"
            )
        )
        .assign(answer=RunnableLambda(_answer_text, name="Extract answer"))
        .assign(
            validated_citations=RunnableLambda(
                _validated_citations,
                name="Extract validated citations",
            )
        )
        .with_config(run_name="atlas_ask", tags=["atlas", "rag-v2"])
    )


__all__ = ["build_rag_chain"]
