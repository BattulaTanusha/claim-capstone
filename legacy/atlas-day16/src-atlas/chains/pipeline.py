"""Independent A13 four-stage LCEL routing pipeline."""

import re
from operator import itemgetter
from typing import Any, Literal, cast

from langchain_core.documents import Document
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import (
    Runnable,
    RunnableBranch,
    RunnableLambda,
    RunnablePassthrough,
)
from pydantic import BaseModel, ConfigDict, Field

type PipelineState = dict[str, object]


class A13Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["kb", "chat", "other"] = Field(
        description="Classify as a knowledge-base question, conversation, or other request."
    )


CLASSIFY_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "Classify the message as kb when it needs an IT knowledge-base answer, "
            "chat for greetings or conversational acknowledgements, or other when "
            "it is outside those categories.",
        ),
        ("human", "{question}"),
    ]
)
KB_PROMPT = ChatPromptTemplate.from_template(
    "Sources:\n{context}\n\nQuestion: {question}\nAnswer from the sources, citing [n]."
)
CHAT_PROMPT = ChatPromptTemplate.from_template(
    "Reply politely in one short sentence: {question}"
)
REFUSAL = AIMessage(content="I can only help with IT questions.")


def _intent_label(value: object) -> str:
    return A13Intent.model_validate(value).kind


def build_classifier(model: BaseChatModel) -> Runnable[Any, str]:
    """Build the A13 structured classifier from an already configured chat model."""
    classifier = (
        CLASSIFY_PROMPT
        | model.with_structured_output(A13Intent)
        | RunnableLambda(_intent_label, name="intent_label")
    ).with_config(run_name="a13_structured_classifier")
    return cast(Runnable[Any, str], classifier)


def clean(value: dict[str, object]) -> str:
    """Normalize the input question for the independent A13 pipeline."""
    question = value.get("question")
    if not isinstance(question, str):
        raise TypeError("A13 pipeline input 'question' must be a string")
    normalized = re.sub(r"\s+", " ", question).strip()
    return re.sub(r"([?!.])\1+", r"\1", normalized)


def _format_documents(documents: object) -> str:
    if not isinstance(documents, list) or any(
        not isinstance(document, Document) for document in documents
    ):
        raise TypeError("A13 retriever must return a list of Documents")
    return "\n\n".join(
        f"[{index}] {document.metadata.get('title', '')}\n{document.page_content}"
        for index, document in enumerate(documents, start=1)
    )


def _is_kb(value: PipelineState) -> bool:
    return value.get("intent") == "kb"


def _is_chat(value: PipelineState) -> bool:
    return value.get("intent") == "chat"


def _refusal(_: PipelineState) -> AIMessage:
    return REFUSAL


def build_pipeline(
    llm: Runnable[Any, Any],
    classify: Runnable[Any, Any],
    retriever: Runnable[Any, Any],
) -> Runnable[PipelineState, str]:
    """Build the four-stage A13 normalise, classify, route, and text pipeline."""
    normalize = RunnablePassthrough.assign(
        question=RunnableLambda(clean, name="clean")
    ).with_config(run_name="1_normalise")

    classify_stage = RunnablePassthrough.assign(
        intent=classify.with_config(run_name="classify"),
    ).with_config(run_name="2_classify")

    get_question = RunnableLambda(itemgetter("question"), name="get_question")
    format_documents = RunnableLambda(_format_documents, name="format_docs")
    kb_answer = (
        RunnablePassthrough.assign(
            context=get_question
            | retriever.with_config(run_name="retrieve")
            | format_documents
        )
        | KB_PROMPT
        | llm.with_config(run_name="kb_model")
    ).with_config(run_name="kb_answer")
    chat_answer = (CHAT_PROMPT | llm.with_config(run_name="chat_model")).with_config(
        run_name="chat_answer"
    )
    refusal = RunnableLambda(_refusal, name="refusal")
    route = RunnableBranch(
        (RunnableLambda(_is_kb, name="is_kb"), kb_answer),
        (RunnableLambda(_is_chat, name="is_chat"), chat_answer),
        refusal,
    ).with_config(run_name="3_route")

    pipeline = (
        normalize
        | classify_stage
        | route
        | StrOutputParser().with_config(run_name="4_text")
    ).with_config(run_name="a13_pipeline")
    return cast(Runnable[PipelineState, str], pipeline)


__all__ = ["A13Intent", "build_classifier", "build_pipeline", "clean"]
