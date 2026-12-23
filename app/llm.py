"""The LLM that answers /ask (spec 006 R4 to R6, plan sections 4.1 and 4.3).

Ports and Adapters: the rest of the app depends on AnswerGenerator (the port) and on the two
exceptions below. AnthropicGenerator (the adapter) is the only code that knows LangChain and
Anthropic, so changing the provider changes this file only, and the tests use a fake.
"""
import os
from typing import NamedTuple, Protocol

import anthropic
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from app.config import get_llm_model

# Seconds to wait for the provider before giving up (AC-6.3).
LLM_TIMEOUT_SECS = 30
# Upper limit of one answer, the model's thinking included (it is billed as output).
LLM_MAX_TOKENS = 2048


# The docstrings of the next two classes go to the provider inside the JSON schema: they are
# part of the prompt, so our own notes stay in comments.
class Statement(BaseModel):
    """One claim of the answer and the labels ("c1".."c5") of the fragments it comes from."""
    text: str
    citation_ids: list[str]


# What the LLM must return (AC-4.2). Untrusted until app/answers.py validates it: the labels
# may not exist.
class LLMAnswer(BaseModel):
    """The answer to the question, as a list of claims taken from the fragments."""
    answered: bool
    statements: list[Statement]


class GeneratedAnswer(NamedTuple):
    """An answer and the token counts the provider billed (logged by /ask, AC-6.5)."""
    answer: LLMAnswer
    input_tokens: int
    output_tokens: int


class LLMTimeout(Exception):
    """The provider didn't answer in time (/ask answers 504)."""


class LLMProviderError(Exception):
    """The provider failed, or its answer can't be read (/ask answers 502)."""


class AnswerGenerator(Protocol):
    """Anything that answers from a system message and a user message: the real adapter
    or a test fake (conftest.py, fake_answer_generator)."""

    def generate(self, system: str, user: str) -> GeneratedAnswer:
        """Raises LLMTimeout or LLMProviderError."""
        ...


class AnthropicGenerator:
    """Calls Claude through LangChain. No tools are ever bound: an injected instruction
    can only change the answer's text (AC-5.4)."""

    def __init__(self, chat_model: ChatAnthropic):
        # json_schema is Anthropic's native structured output: the API itself forces the
        # shape. include_raw also returns the raw message, which has the token counts, and
        # hands over a parsing error instead of raising it.
        self._model = chat_model.with_structured_output(LLMAnswer, method="json_schema",
                                                        include_raw=True)

    def generate(self, system: str, user: str) -> GeneratedAnswer:
        try:
            result = self._model.invoke([SystemMessage(system), HumanMessage(user)])
        except anthropic.APITimeoutError as error:   # first: it is an APIError too
            raise LLMTimeout("the LLM provider did not answer in time") from error
        except anthropic.APIError as error:
            raise LLMProviderError(f"the LLM provider failed: {type(error).__name__}") from error

        if result["parsed"] is None:   # cut at max_tokens, or the model refused
            # Only the error's type, and no "from": the parser's message quotes the answer,
            # which may quote a transcript, and must not reach a log (AC-6.5).
            raise LLMProviderError(
                f"the LLM answer can't be read: {type(result['parsing_error']).__name__}")
        usage = result["raw"].usage_metadata
        return GeneratedAnswer(result["parsed"], usage["input_tokens"], usage["output_tokens"])


def load_answer_generator() -> AnswerGenerator | None:
    """Create the generator. Called once, by lifespan (AC-6.4). None without a key: the API
    starts anyway and /ask answers 503 (AC-6.2).

    Creating the client makes no network call, so a wrong key shows up at the first question
    (502). The SDK reads the key from ANTHROPIC_API_KEY itself; here we only check it is set.
    """
    if not os.getenv("ANTHROPIC_API_KEY"):
        return None
    # max_retries=0: the SDK would retry twice by default, and a user would wait up to
    # three times the timeout (AC-6.3). effort "low" is ADR 0008's starting point.
    return AnthropicGenerator(ChatAnthropic(
        model=get_llm_model(), max_tokens=LLM_MAX_TOKENS, effort="low",
        timeout=LLM_TIMEOUT_SECS, max_retries=0))
