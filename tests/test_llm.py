"""Spec 006 T5: the LLM behind the AnswerGenerator port (app/llm.py, plan section 4.3).

No test here creates a real ChatAnthropic or needs a key: the adapter gets a hand-written
fake chat model that records what it was asked for (AC-6.4).
"""
import json

import anthropic
import httpx2
import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage

import app.llm as llm
from app.config import get_llm_model
from app.llm import (AnthropicGenerator, LLMAnswer, LLMProviderError, LLMTimeout, Statement,
                     load_answer_generator)

REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
ANSWER = LLMAnswer(answered=True, statements=[Statement(text="On Tuesday.", citation_ids=["c1"])])


def status_error(cls, status):
    """Supports spec 006 AC-6.3: an Anthropic SDK error for an HTTP status."""
    return cls("boom", response=httpx2.Response(status, request=REQUEST), body=None)


class FakeChatModel:
    """Supports spec 006 AC-5.4, AC-6.3: stands in for ChatAnthropic. It returns the dict
    that with_structured_output(include_raw=True) returns, or raises `error`."""

    def __init__(self, parsed=ANSWER, parsing_error=None, error=None):
        self.parsed, self.parsing_error, self.error = parsed, parsing_error, error
        self.structured_calls = []   # (schema, options) of each with_structured_output()
        self.invocations = []        # the messages of each invoke()

    def with_structured_output(self, schema, **options):
        self.structured_calls.append((schema, options))
        return self

    def bind_tools(self, *args, **kwargs):
        pytest.fail("the /ask adapter bound tools to the model (AC-5.4)")

    def invoke(self, messages):
        self.invocations.append(messages)
        if self.error is not None:
            raise self.error
        raw = AIMessage(content="", usage_metadata={"input_tokens": 900, "output_tokens": 60,
                                                    "total_tokens": 960})
        return {"raw": raw, "parsed": self.parsed, "parsing_error": self.parsing_error}


class TestAnswerSchema:

    def test_schema_has_no_internal_notes(self):
        """Spec 006 AC-4.2: the docstrings of LLMAnswer and Statement go to the provider as
        descriptions in the JSON schema, so they are part of the prompt: they must not
        mention our criteria or files."""
        schema = json.dumps(LLMAnswer.model_json_schema())

        assert "AC-" not in schema
        assert "app/" not in schema


class TestAnthropicGenerator:

    def test_asks_for_native_structured_output_without_tools(self):
        """Spec 006 AC-5.4, AC-4.2: the adapter asks for an LLMAnswer with Anthropic's native
        structured output, and gives the model no tools (the fake fails on bind_tools)."""
        model = FakeChatModel()

        AnthropicGenerator(model).generate("the rules", "the data")

        assert model.structured_calls == [
            (LLMAnswer, {"method": "json_schema", "include_raw": True})]

    def test_system_and_user_stay_separate_messages(self):
        """Spec 006 AC-5.1: the rules go only in the system message and the untrusted data
        only in the user message, both unchanged (braces are not template fields)."""
        model = FakeChatModel()

        AnthropicGenerator(model).generate("the rules", '{"fragments": []}')

        [messages] = model.invocations
        assert [(m.type, m.content) for m in messages] == [
            ("system", "the rules"), ("human", '{"fragments": []}')]

    def test_returns_answer_and_token_counts(self):
        """Spec 006 AC-6.5: the parsed answer comes back with the provider's token counts,
        which /ask logs."""
        generated = AnthropicGenerator(FakeChatModel()).generate("s", "u")

        assert generated.answer == ANSWER
        assert (generated.input_tokens, generated.output_tokens) == (900, 60)

    def test_timeout_is_llm_timeout(self):
        """Spec 006 AC-6.3: the provider's timeout becomes LLMTimeout (504), not the general
        provider error, although APITimeoutError is also an APIError."""
        model = FakeChatModel(error=anthropic.APITimeoutError(request=REQUEST))

        with pytest.raises(LLMTimeout):
            AnthropicGenerator(model).generate("s", "u")

    @pytest.mark.parametrize("error", [
        status_error(anthropic.InternalServerError, 500),
        status_error(anthropic.RateLimitError, 429),
        status_error(anthropic.AuthenticationError, 401),
        anthropic.APIConnectionError(request=REQUEST),
    ], ids=["500", "429", "401", "no connection"])
    def test_api_error_is_provider_error_without_retry(self, error):
        """Spec 006 AC-6.3: any other API error becomes LLMProviderError (502), after one
        single call (no retries)."""
        model = FakeChatModel(error=error)

        with pytest.raises(LLMProviderError):
            AnthropicGenerator(model).generate("s", "u")
        assert len(model.invocations) == 1

    def test_unparseable_answer_is_provider_error_without_its_text(self):
        """Spec 006 AC-6.3, AC-6.5: an answer that isn't valid JSON (e.g. cut at max_tokens)
        is a provider error, and the error holds none of the answer's text, so logging it
        can't leak a transcript."""
        broken = OutputParserException("Invalid json output: SECRET MEETING")
        model = FakeChatModel(parsed=None, parsing_error=broken)

        with pytest.raises(LLMProviderError) as error:
            AnthropicGenerator(model).generate("s", "u")
        assert "SECRET MEETING" not in str(error.value)
        assert error.value.__cause__ is None

    def test_a_bug_in_our_code_is_not_hidden(self):
        """Spec 006 AC-6.3: only the provider's errors are translated; a programming error
        still surfaces as itself instead of looking like a provider failure."""
        with pytest.raises(KeyError):
            AnthropicGenerator(FakeChatModel(error=KeyError("bug"))).generate("s", "u")


@pytest.fixture
def chat_anthropic_calls(monkeypatch):
    """Supports spec 006 AC-6.3: replaces ChatAnthropic inside app.llm with a fake that
    records its arguments, so no real client is created."""
    calls = []

    def fake_chat_anthropic(**kwargs):
        calls.append(kwargs)
        return FakeChatModel()

    monkeypatch.setattr(llm, "ChatAnthropic", fake_chat_anthropic)
    return calls


class TestLoadAnswerGenerator:

    @pytest.mark.parametrize("key", [None, ""], ids=["unset", "empty"])
    def test_no_key_gives_none(self, key, monkeypatch, chat_anthropic_calls):
        """Spec 006 AC-6.2: without a key (or with the empty one of "ANTHROPIC_API_KEY=" in
        .env) there is no generator and no client is created."""
        if key is not None:
            monkeypatch.setenv("ANTHROPIC_API_KEY", key)

        assert load_answer_generator() is None
        assert chat_anthropic_calls == []

    def test_key_gives_the_configured_client(self, monkeypatch, chat_anthropic_calls):
        """Spec 006 AC-6.1, AC-6.3: the model id comes from the environment, one attempt of
        at most 30 s, and our code never passes the key (the SDK reads it itself)."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
        monkeypatch.setenv("LLM_MODEL", "some-other-model")

        assert isinstance(load_answer_generator(), AnthropicGenerator)
        assert chat_anthropic_calls == [{"model": "some-other-model", "max_tokens": 2048,
                                         "effort": "low", "timeout": 30, "max_retries": 0}]


class TestModelSetting:

    def test_default_model(self, monkeypatch):
        """Spec 006 AC-6.1: without LLM_MODEL, the model is the constitution's (section 1)."""
        monkeypatch.delenv("LLM_MODEL", raising=False)

        assert get_llm_model() == "claude-haiku-5-5"

    def test_model_from_environment(self, monkeypatch):
        """Spec 006 AC-6.1: LLM_MODEL chooses another model without a code change."""
        monkeypatch.setenv("LLM_MODEL", "some-other-model")

        assert get_llm_model() == "some-other-model"
