"""Spec 007 T5: the agent's LLM behind its port (app/agent_llm.py, plan section 3).

The adapter is tested with the real ChatAnthropic against fake_anthropic (conftest.py), an HTTP
server on this machine. So the tests see the exact request, and need no key and no network.
"""
import json
import traceback

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

import app.agent_llm as agent_llm
from app.agent import TOOLS
from app.agent_llm import AgentAnswer, AnthropicAgentLLM, load_agent_llm
from app.llm import LLMProviderError, LLMTimeout

HISTORY = [SystemMessage("the rules"), HumanMessage("the question")]

# Content blocks, as the provider sends them. An unused filter arrives as null.
THINKING = {"type": "thinking", "thinking": "", "signature": "signed-by-the-provider"}
TOOL_CALL = {"type": "tool_use", "id": "toolu_1", "name": "search_transcript",
             "input": {"text": "budget", "date_from": None, "date_to": None, "recording": None}}
ANSWER = {"answered": True, "statements": [{"text": "It was cut.", "citation_ids": ["c1"]}]}


def text(content):
    """Supports spec 007 T5: a text block."""
    return {"type": "text", "text": content}


def next_step(server, messages=HISTORY, allow_tools=True, timeout=5, force_tool=False):
    """Supports spec 007 T5: one step of the real adapter, against the fake server."""
    chat_model = ChatAnthropic(model="claude-haiku-5-5", max_tokens=2048, effort="low",
                               max_retries=0, api_key="test-not-a-key", base_url=server.url)
    return AnthropicAgentLLM(chat_model).next_step(messages, allow_tools=allow_tools,
                                                   timeout=timeout, force_tool=force_tool)


def test_reads_a_tool_call(fake_anthropic):
    """Spec 007 AC-4.7: a tool call is a step with no answer. It keeps the name, the arguments
    and the id of the call, and the tokens."""
    fake_anthropic.reply(THINKING, TOOL_CALL, stop_reason="tool_use")

    step = next_step(fake_anthropic)

    assert step.answer is None
    [call] = step.message.tool_calls
    assert (call["name"], call["args"], call["id"]) == (
        "search_transcript", TOOL_CALL["input"], "toolu_1")
    assert (step.input_tokens, step.output_tokens) == (900, 60)


def test_reads_the_final_answer(fake_anthropic):
    """Spec 007 AC-4.7: the final JSON becomes an AgentAnswer, with the tokens. It is read
    also when a thinking block comes before it."""
    fake_anthropic.reply(THINKING, text(json.dumps(ANSWER)))

    step = next_step(fake_anthropic)

    assert step.answer == AgentAnswer.model_validate(ANSWER)
    assert (step.input_tokens, step.output_tokens) == (900, 60)


def test_request_has_the_two_tools_and_the_format(fake_anthropic):
    """Spec 007 AC-4.6, AC-5.1, AC-5.3: exactly two tools go with `strict`, one call at a time,
    next to the format of the answer, and neither has a field for a user."""
    fake_anthropic.reply(text(json.dumps(ANSWER)))

    next_step(fake_anthropic)

    [request] = fake_anthropic.requests
    assert {tool["name"]: set(tool["input_schema"]["properties"]) for tool in request["tools"]} == {
        "search_transcript": {"text", "date_from", "date_to", "recording"},
        "query_metadata": {"date_from", "date_to", "type", "order"}}
    assert [tool["strict"] for tool in request["tools"]] == [True, True]
    assert request["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    answer_format = request["output_config"]["format"]
    assert answer_format["type"] == "json_schema"
    assert set(answer_format["schema"]["properties"]) == {"answered", "statements"}


def test_the_tools_sent_are_the_ones_that_run(fake_anthropic):
    """Spec 007 AC-5.3: the names that the LLM gets are those that the graph knows."""
    fake_anthropic.reply(text(json.dumps(ANSWER)))

    next_step(fake_anthropic)

    assert tuple(tool["name"] for tool in fake_anthropic.requests[0]["tools"]) == TOOLS


def test_last_call_cannot_use_the_tools(fake_anthropic):
    """Spec 007 AC-4.2: with allow_tools=False the LLM can't call a tool, but both stay in the
    request, because the history mentions them. "none" takes no other field."""
    fake_anthropic.reply(text(json.dumps(ANSWER)))

    step = next_step(fake_anthropic, allow_tools=False)

    [request] = fake_anthropic.requests
    assert request["tool_choice"] == {"type": "none"}
    assert [tool["name"] for tool in request["tools"]] == ["search_transcript", "query_metadata"]
    assert "format" in request["output_config"]
    assert step.answer == AgentAnswer.model_validate(ANSWER)


def test_a_forced_call_must_use_a_tool(fake_anthropic):
    """Spec 007 AC-1.4: with force_tool=True the API can't answer yet: "any" means one of the
    tools, and still one call at a time (AC-4.6). The rest of the request is the same."""
    fake_anthropic.reply(TOOL_CALL, stop_reason="tool_use")
    fake_anthropic.reply(TOOL_CALL, stop_reason="tool_use")

    next_step(fake_anthropic)
    step = next_step(fake_anthropic, force_tool=True)

    normal, forced = fake_anthropic.requests
    assert forced.pop("tool_choice") == {"type": "any", "disable_parallel_tool_use": True}
    assert normal.pop("tool_choice")["type"] == "auto"
    assert forced == normal
    assert step.message.tool_calls[0]["name"] == "search_transcript"


def test_reply_goes_back_as_it_came(fake_anthropic):
    """Spec 007 T5 (plan section 3): the thinking block and the tool call return to the provider
    unchanged, followed by the tool's result. next_step() doesn't touch the history: the graph
    adds the messages (T6)."""
    fake_anthropic.reply(THINKING, TOOL_CALL, stop_reason="tool_use")
    fake_anthropic.reply(text(json.dumps(ANSWER)))
    history = list(HISTORY)

    step = next_step(fake_anthropic, history)
    assert history == HISTORY
    next_step(fake_anthropic,
              history + [step.message, ToolMessage("the fragments", tool_call_id="toolu_1")])

    _, reply, result = fake_anthropic.requests[1]["messages"]
    assert reply == {"role": "assistant", "content": [THINKING, TOOL_CALL]}
    assert result["role"] == "user"
    [block] = result["content"]
    assert (block["type"], block["tool_use_id"]) == ("tool_result", "toolu_1")
    assert "the fragments" in json.dumps(block["content"])


def test_timeout_is_llm_timeout(fake_anthropic):
    """Spec 007 AC-1.5, AC-4.3: a provider slower than `timeout` is LLMTimeout (504)."""
    fake_anthropic.reply(text(json.dumps(ANSWER)), delay=1)

    with pytest.raises(LLMTimeout):
        next_step(fake_anthropic, timeout=0.2)


@pytest.mark.parametrize("status", [401, 429, 500])
def test_api_error_is_provider_error(fake_anthropic, status):
    """Spec 007 AC-1.5: an error of the API is LLMProviderError (502), after one request."""
    fake_anthropic.reply(status=status)

    with pytest.raises(LLMProviderError):
        next_step(fake_anthropic)

    assert len(fake_anthropic.requests) == 1


SECRET = "SECRET MEETING"
SECRET_ANSWER = json.dumps({"answered": True,
                            "statements": [{"text": SECRET, "citation_ids": ["c1"]}]})
SECRET_CALL = {**TOOL_CALL, "input": {**TOOL_CALL["input"], "text": SECRET}}


@pytest.mark.parametrize("content, stop_reason, allow_tools", [
    pytest.param([text(SECRET)], "end_turn", True, id="not JSON"),
    pytest.param([text(json.dumps({"answered": SECRET, "statements": []}))], "end_turn", True,
                 id="JSON of another shape"),
    pytest.param([text(SECRET_ANSWER[:-10])], "max_tokens", True, id="cut answer"),
    # Whole and valid JSON on purpose: the stop reason decides, not the text.
    pytest.param([text(SECRET_ANSWER)], "refusal", True, id="refusal"),
    pytest.param([SECRET_CALL], "max_tokens", True, id="cut tool call"),
    pytest.param([SECRET_CALL], "tool_use", False, id="tool call in the last step"),
])
def test_unusable_reply_is_provider_error(fake_anthropic, content, stop_reason, allow_tools):
    """Spec 007 AC-1.5, AC-4.7: a reply that can't be used is LLMProviderError, and the error
    doesn't quote it: it could hold a transcript, and errors are logged."""
    fake_anthropic.reply(*content, stop_reason=stop_reason)

    with pytest.raises(LLMProviderError) as error:
        next_step(fake_anthropic, allow_tools=allow_tools)

    # The whole traceback, as a log would show it.
    assert SECRET not in "".join(traceback.format_exception(error.value))
    assert error.value.__cause__ is None


def test_schema_has_no_internal_notes():
    """Spec 007 AC-5.6: the docstrings of AgentAnswer and AgentStatement are part of the prompt,
    so both have one, and none names our criteria, our files or the "c5" of /ask."""
    schema = AgentAnswer.model_json_schema()

    assert schema["description"]
    assert schema["$defs"]["AgentStatement"]["description"]
    sent = json.dumps(schema)
    assert not [note for note in ("AC-", "spec", "Spec", ".py", "TODO", "/ask", "c5")
                if note in sent]


@pytest.fixture
def chat_anthropic_calls(monkeypatch):
    """Supports spec 007 AC-4.3: records the arguments of each ChatAnthropic that
    app.agent_llm creates. The client is real, but creating it makes no request."""
    calls = []

    def recording_chat_anthropic(**kwargs):
        calls.append(kwargs)
        return ChatAnthropic(**kwargs)

    monkeypatch.setattr(agent_llm, "ChatAnthropic", recording_chat_anthropic)
    return calls


@pytest.mark.parametrize("key", [None, ""], ids=["unset", "empty"])
def test_load_without_a_key(monkeypatch, chat_anthropic_calls, key):
    """Spec 007 AC-1.5, AC-7.4: with no key (or the empty one of "ANTHROPIC_API_KEY=" in .env)
    there is no LLM (503), and nothing fails. The fixture no_llm_key has removed the real one."""
    if key is not None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)

    assert load_agent_llm() is None
    assert chat_anthropic_calls == []


def test_load_uses_the_settings(monkeypatch, chat_anthropic_calls):
    """Spec 007 AC-4.3: the model of the environment, one attempt, and the limits of /ask."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    monkeypatch.setenv("LLM_MODEL", "some-other-model")

    assert isinstance(load_agent_llm(), AnthropicAgentLLM)
    assert chat_anthropic_calls == [{"model": "some-other-model", "max_tokens": 2048,
                                     "effort": "low", "timeout": 30, "max_retries": 0}]
