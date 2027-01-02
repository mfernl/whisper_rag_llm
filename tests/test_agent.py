"""Spec 007 T6: the agent's loop (app/agent.py, plan section 2)."""
import json
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from zoneinfo import ZoneInfo

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app import agent, agent_tools
from app.agent import (MAX_TOOL_CALLS, RUN_TIMEOUT_SECS, TOO_MANY_CALLS, UNKNOWN_TOOL,
                       AgentContext, AgentState, LLMUsage, ToolStep, call_llm, route_after_llm,
                       run_tools)
from app.agent_llm import AgentAnswer, LLMStep
from app.agent_tools import INVALID_ARGUMENTS, Evidence, ToolResult
from app.llm import LLM_TIMEOUT_SECS, LLMProviderError, LLMTimeout
from tests.test_agent_tools import QueryEmbedder, make_chunk, make_source
from tests.test_retrieval import add_batch, add_chunk

RULES = SystemMessage("the rules", id="m1")
QUESTION = HumanMessage("the question", id="m2")


def make_state(**changes):
    """Supports spec 007 T6: the state at the start of a run."""
    return {"messages": [RULES, QUESTION], "evidence": Evidence(), "steps": [], "usage": [],
            "answer": None, **changes}


def make_context(llm=None, **changes):
    """Supports spec 007 T6: the fixed part of a run, for the user articuno. Its clock is
    stopped at 0, so the run has its 60 seconds."""
    values = {"username": "articuno", "zone": ZoneInfo("Europe/Madrid"), "deadline": 60.0,
              "llm": llm, "embedder": None, "clock": lambda: 0.0, **changes}
    return AgentContext(**values)


# --- Step 1: the state and the context ---

def test_lists_grow_and_the_rest_is_replaced():
    """Spec 007 AC-1.3, AC-4.7: messages, steps and usage keep what earlier nodes wrote;
    evidence and answer have only the last value. Two small nodes run one after the other in a
    real graph, because LangGraph is who applies the reducers."""
    one_label, _ = Evidence().add_chunk(make_chunk(1))
    two_labels, _ = one_label.add_chunk(make_chunk(2))
    search = ToolStep(tool="search_transcript", arguments={}, results=1, error=None)

    def first(state):
        return {"messages": [AIMessage("one", id="m3")], "evidence": one_label,
                "steps": [search], "usage": [LLMUsage(10, 1)], "answer": "old"}

    def second(state):
        return {"messages": [AIMessage("two", id="m4")], "evidence": two_labels,
                "steps": [search], "usage": [LLMUsage(20, 2)], "answer": "new"}

    graph = StateGraph(AgentState)
    graph.add_node("first", first)
    graph.add_node("second", second)
    graph.add_edge(START, "first")
    graph.add_edge("first", "second")
    graph.add_edge("second", END)
    end = graph.compile().invoke(make_state())

    assert [message.content for message in end["messages"]] == [
        "the rules", "the question", "one", "two"]
    assert end["steps"] == [search, search]
    assert end["usage"] == [LLMUsage(10, 1), LLMUsage(20, 2)]
    assert end["evidence"] == two_labels
    assert end["answer"] == "new"


def test_context_cannot_change():
    """Spec 007 AC-5.1: nothing in a run can change whose recordings it searches."""
    context = make_context()

    with pytest.raises(FrozenInstanceError):
        context.username = "zapdos"
    assert context.username == "articuno"


@pytest.mark.parametrize("missing", ["username", "zone", "deadline", "llm", "embedder"])
def test_context_has_no_defaults(missing):
    """Spec 007 AC-5.1: forgetting a field is an error at once. With a default of None, a
    forgotten username would search everybody's recordings."""
    values = {"username": "articuno", "zone": ZoneInfo("Europe/Madrid"), "deadline": 60.0,
              "llm": None, "embedder": None}
    AgentContext(**values)   # with all of them, it works
    del values[missing]

    with pytest.raises(TypeError, match=missing):
        AgentContext(**values)


# --- Step 2: the llm node. Called as a normal function, without a graph ---

# The run has already used a tool, so its next answer is accepted (AC-1.4).
ONE_SEARCH = ToolStep(tool="search_transcript", arguments={"text": "budget"}, results=0,
                      error=None)
FAILED_CALL = ToolStep(tool="search_transcript", arguments={}, results=0, error="Wrong date.")


def run_llm_node(fake_agent_llm, state):
    """Supports spec 007 T6: call the node as LangGraph does, with the context in `runtime`."""
    return call_llm(state, Runtime(context=make_context(fake_agent_llm)))


def test_llm_node_with_a_tool_call(fake_agent_llm):
    """Spec 007 AC-4.7: a tool call adds one message and the tokens, and there is no answer. The
    node returns only what is new: the reducers add it to the rest."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))

    update = run_llm_node(fake_agent_llm, make_state())

    [message] = update["messages"]
    assert message.tool_calls[0]["args"] == {"text": "budget"}
    assert update["usage"] == [LLMUsage(input_tokens=900, output_tokens=60)]
    assert update.get("answer") is None
    assert set(update) <= {"messages", "usage", "answer"}


def test_llm_node_with_the_answer(fake_agent_llm):
    """Spec 007 AC-4.7: the final answer goes into the state, with its message and tokens."""
    fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    update = run_llm_node(fake_agent_llm, make_state(steps=[ONE_SEARCH]))

    assert update["answer"].answered is True
    assert update["answer"].statements[0].text == "It was cut."
    assert len(update["messages"]) == 1
    assert update["usage"] == [LLMUsage(input_tokens=900, output_tokens=60)]


def test_llm_node_sends_the_whole_history(fake_agent_llm):
    """Spec 007 AC-4.3: the LLM gets every message so far, can use its tool, and has at most
    30 s. The node reads the state and doesn't change it."""
    fake_agent_llm.will_answer()
    state = make_state(messages=[RULES, QUESTION, AIMessage("earlier", id="m3")],
                       steps=[ONE_SEARCH])

    run_llm_node(fake_agent_llm, state)

    assert fake_agent_llm.calls == [{
        "messages": [RULES, QUESTION, AIMessage("earlier", id="m3")],
        "allow_tools": True, "timeout": LLM_TIMEOUT_SECS, "force_tool": False}]
    assert len(state["messages"]) == 3
    assert state["usage"] == []


@pytest.mark.parametrize("error", [LLMTimeout("too slow"), LLMProviderError("it failed")])
def test_llm_node_does_not_catch_errors(fake_agent_llm, error):
    """Spec 007 AC-1.5: an error of the LLM leaves the node as it is, so that POST /agent can
    answer 504 or 502."""
    fake_agent_llm.will_fail(error)

    with pytest.raises(type(error)) as raised:
        run_llm_node(fake_agent_llm, make_state())

    assert raised.value is error


@pytest.mark.parametrize("statements", [[], [("I know it.", ["c1"])]],
                         ids=["I don't know", "an answer without evidence"])
def test_llm_node_asks_again_if_no_tool_was_used(fake_agent_llm, statements):
    """Spec 007 AC-1.4: an answer before any tool call is thrown away, and the LLM has to use a
    tool. The history of the second call and the state don't have the first reply. Both calls
    are paid, so both are counted (AC-4.7)."""
    fake_agent_llm.will_answer(*statements)
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))

    update = run_llm_node(fake_agent_llm, make_state())

    first, second = fake_agent_llm.calls
    assert (first["force_tool"], second["force_tool"]) == (False, True)
    assert second["messages"] == [RULES, QUESTION]
    [message] = update["messages"]
    assert message.tool_calls[0]["args"] == {"text": "budget"}
    assert update.get("answer") is None
    assert update["usage"] == [LLMUsage(900, 60), LLMUsage(900, 60)]


@pytest.mark.parametrize("error", [LLMTimeout("too slow"), LLMProviderError("down")])
def test_llm_node_does_not_catch_errors_of_the_second_try(fake_agent_llm, error):
    """Spec 007 AC-1.4, AC-1.5: if the second call fails, the run fails as with any other call. The
    answer that was thrown away doesn't come back."""
    fake_agent_llm.will_answer(("I know it.", ["c1"]))
    fake_agent_llm.will_fail(error)

    with pytest.raises(type(error)) as raised:
        run_llm_node(fake_agent_llm, make_state())

    assert raised.value is error


@pytest.mark.parametrize("step", [ONE_SEARCH, FAILED_CALL], ids=["found nothing", "failed"])
def test_llm_node_believes_an_answer_after_a_tool_call(fake_agent_llm, step):
    """Spec 007 AC-1.4: "I don't know" after a tool call is a real answer, also if the call found
    nothing or failed: the LLM is called once."""
    fake_agent_llm.will_answer()

    update = run_llm_node(fake_agent_llm, make_state(steps=[step]))

    assert update["answer"].answered is False
    assert len(fake_agent_llm.calls) == 1


def test_llm_node_does_not_force_a_tool_that_was_asked_for(fake_agent_llm):
    """Spec 007 AC-1.4: the normal case. The first reply is a tool call, so there is no second."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))

    run_llm_node(fake_agent_llm, make_state())

    assert [call["force_tool"] for call in fake_agent_llm.calls] == [False]


# --- Step 3: the tools node. Also called without a graph ---

def asks_for(*calls):
    """Supports spec 007 T6: a state whose last message asks for these (name, arguments). Their
    ids are t1, t2..."""
    tool_calls = [{"name": name, "args": arguments, "id": f"t{number}", "type": "tool_call"}
                  for number, (name, arguments) in enumerate(calls, start=1)]
    return make_state(messages=[RULES, QUESTION, AIMessage("", tool_calls=tool_calls, id="m3")])


def run_tools_node(state, **context):
    """Supports spec 007 T6: call the node as LangGraph does."""
    return run_tools(state, Runtime(context=make_context(**context)))


class FakeSearch:
    """Supports spec 007 T6: stands in for search_transcript(), with the same parameters. Each
    call finds one new fragment. `calls` has what it received."""

    def __init__(self):
        self.calls = []

    def __call__(self, arguments, evidence, *, embedder, username, zone):
        self.calls.append({"arguments": arguments, "evidence": evidence, "embedder": embedder,
                           "username": username, "zone": zone})
        number = len(self.calls)
        found, _ = evidence.add_chunk(make_chunk(number))
        return ToolResult(content=f"result {number}", evidence=found, results=1,
                          arguments={"text": arguments["text"]})


@pytest.fixture
def fake_search(monkeypatch):
    """Supports spec 007 T6: app.agent uses a FakeSearch, so there is no database."""
    fake = FakeSearch()
    monkeypatch.setattr(agent, "search_transcript", fake)
    return fake


def test_tools_node_gives_the_search_what_it_needs(fake_search):
    """Spec 007 AC-5.1: the arguments come from the LLM and the labels from the state. The user,
    the time zone and the embedder come from the context, never from the LLM."""
    state = asks_for(("search_transcript", {"text": "budget", "date_from": None}))
    known, _ = Evidence().add_chunk(make_chunk(99))
    state["evidence"] = known

    run_tools_node(state, embedder="the embedder")

    assert fake_search.calls == [{
        "arguments": {"text": "budget", "date_from": None}, "evidence": known,
        "embedder": "the embedder", "username": "articuno", "zone": ZoneInfo("Europe/Madrid")}]


def test_tools_node_splits_the_result(fake_search):
    """Spec 007 AC-1.3: a ToolResult becomes three keys: a message for the LLM, the labels for
    the next search, and a step for the user, with the validated arguments (no date_from)."""
    state = asks_for(("search_transcript", {"text": "budget", "date_from": None}))

    update = run_tools_node(state)

    [message] = update["messages"]
    assert (message.content, message.tool_call_id, message.status) == (
        "result 1", "t1", "success")
    assert set(update["evidence"].chunks) == {"c1"}
    assert update["steps"] == [ToolStep(tool="search_transcript", arguments={"text": "budget"},
                                        results=1, error=None)]
    assert set(update) == {"messages", "evidence", "steps"}


def test_tools_node_tells_the_llm_about_a_wrong_call():
    """Spec 007 AC-4.4: wrong arguments are a message marked as an error, so the LLM can try
    again, and they are also a step. The real search_transcript() rejects them before it
    touches the database."""
    update = run_tools_node(asks_for(("search_transcript", {"text": ""})))

    [message] = update["messages"]
    assert (message.content, message.tool_call_id, message.status) == (
        INVALID_ARGUMENTS, "t1", "error")
    assert update["steps"] == [ToolStep(tool="search_transcript", arguments={}, results=0,
                                        error=INVALID_ARGUMENTS)]


def test_tools_node_when_nothing_is_found(monkeypatch):
    """Spec 007 AC-2.4: a search that finds nothing worked well. It is not an error, for the LLM
    or for the user: 0 results is an answer."""
    def empty_search(arguments, evidence, **context):
        return ToolResult(content="no fragments", evidence=evidence, results=0,
                          arguments=arguments)

    monkeypatch.setattr(agent, "search_transcript", empty_search)

    update = run_tools_node(asks_for(("search_transcript", {"text": "cooking"})))

    [message] = update["messages"]
    assert (message.content, message.status) == ("no fragments", "success")
    assert update["steps"] == [ToolStep(tool="search_transcript", arguments={"text": "cooking"},
                                        results=0, error=None)]


def test_tools_node_with_an_unknown_tool(fake_search):
    """Spec 007 AC-4.4: a tool that doesn't exist runs nothing, and the LLM reads why. Every
    call needs its result, or the provider rejects the next request."""
    update = run_tools_node(asks_for(("delete_recording", {"id": "s1"})))

    assert fake_search.calls == []
    [message] = update["messages"]
    assert (message.content, message.tool_call_id, message.status) == (
        UNKNOWN_TOOL, "t1", "error")
    assert update["steps"] == [ToolStep(tool="delete_recording", arguments={}, results=0,
                                        error=UNKNOWN_TOOL)]


def test_tools_node_runs_the_metadata_tool(monkeypatch):
    """Spec 007 AC-3.1, AC-5.1: query_metadata gets its arguments from the LLM, the labels from
    the state, and the user and the zone from the context. Its result goes the same three ways."""
    calls = []
    known, _ = Evidence().add_chunk(make_chunk(99))
    found, _ = known.add_source(make_source())

    def fake_query(arguments, evidence, **context):
        calls.append((arguments, evidence, context))
        return ToolResult(content="the list", evidence=found, results=1,
                          arguments={"order": "longest"})

    monkeypatch.setattr(agent, "query_metadata", fake_query)
    state = asks_for(("query_metadata", {"order": "Longest"}))
    state["evidence"] = known

    update = run_tools_node(state)

    assert calls == [({"order": "Longest"}, known,
                      {"username": "articuno", "zone": ZoneInfo("Europe/Madrid")})]
    assert [(m.content, m.status) for m in update["messages"]] == [("the list", "success")]
    assert update["evidence"] == found
    assert update["steps"] == [ToolStep(tool="query_metadata", arguments={"order": "longest"},
                                        results=1, error=None)]


def test_tools_node_with_two_calls(fake_search):
    """Spec 007 AC-4.6, AC-2.5: two calls in one reply run one after the other. The second one
    knows the labels of the first, and each result has the id of its own call."""
    state = asks_for(("search_transcript", {"text": "budget"}),
                     ("search_transcript", {"text": "holidays"}))

    update = run_tools_node(state)

    assert [set(call["evidence"].chunks) for call in fake_search.calls] == [set(), {"c1"}]
    assert [(m.content, m.tool_call_id) for m in update["messages"]] == [
        ("result 1", "t1"), ("result 2", "t2")]
    assert [step.arguments for step in update["steps"]] == [{"text": "budget"},
                                                            {"text": "holidays"}]
    assert set(update["evidence"].chunks) == {"c1", "c2"}


def test_tools_node_keeps_the_labels_after_an_unknown_tool(fake_search):
    """Spec 007 AC-2.5: an unknown tool finds nothing, but it doesn't delete what the search
    before it, in the same reply, found."""
    update = run_tools_node(asks_for(("search_transcript", {"text": "budget"}),
                                     ("delete_recording", {"id": "s1"})))

    assert [message.status for message in update["messages"]] == ["success", "error"]
    assert set(update["evidence"].chunks) == {"c1"}


def test_tools_node_does_not_catch_our_errors(monkeypatch):
    """Spec 007 AC-4.4: if the database fails, the error leaves the node: it is a 500, and the
    LLM never reads its text."""
    error = RuntimeError("could not connect to db as whisper_admin")

    def broken_search(*args, **kwargs):
        raise error

    monkeypatch.setattr(agent, "search_transcript", broken_search)

    with pytest.raises(RuntimeError) as raised:
        run_tools_node(asks_for(("search_transcript", {"text": "budget"})))

    assert raised.value is error


def test_tools_node_searches_for_real(db_session, user, read_only_on_test_db):
    """Spec 007 AC-2.1, AC-5.5: with the real search and the test database, the fragment is in
    the tool's message, and the step counts it. (Needs Docker.)"""
    add_batch(db_session, "articuno", "b1")
    add_chunk(db_session, 0.9, "The budget was cut", batch_id="b1")

    update = run_tools_node(asks_for(("search_transcript", {"text": "budget"})),
                            embedder=QueryEmbedder())

    [message] = update["messages"]
    [fragment] = json.loads(message.content)["fragments"]
    assert (fragment["id"], fragment["text"]) == ("c1", "The budget was cut")
    assert update["steps"][0].results == 1


# --- Step 4: the graph. The two nodes together: the loop runs from start to end ---

def test_route_to_the_tools():
    """Spec 007 T6 (plan section 2): the LLM asked for a tool, so the tools node is next."""
    assert route_after_llm(asks_for(("search_transcript", {"text": "budget"}))) == "tools"


def test_route_to_the_end():
    """Spec 007 T6 (plan section 2): the LLM answered, so the run ends. "I don't know" is an
    answer too."""
    for answered in (True, False):
        state = make_state(messages=[RULES, QUESTION, AIMessage("the answer", id="m3")],
                           answer=AgentAnswer(answered=answered, statements=[]))

        assert route_after_llm(state) == END


def run_agent(llm, **context):
    """Supports spec 007 T6: a whole run, from the question to the final state."""
    return agent.AGENT_GRAPH.invoke(make_state(), context=make_context(llm, **context))


def test_agent_searches_and_answers(fake_agent_llm, fake_search):
    """Spec 007 AC-1.3, AC-4.7: the loop. The LLM asks for a search, our code runs it, the LLM
    reads the result and answers. The end state has the whole conversation."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    end = run_agent(fake_agent_llm)

    assert [message.type for message in end["messages"]] == [
        "system", "human", "ai", "tool", "ai"]
    assert end["answer"].statements[0].text == "It was cut."
    assert end["steps"] == [ToolStep(tool="search_transcript", arguments={"text": "budget"},
                                     results=1, error=None)]
    assert set(end["evidence"].chunks) == {"c1"}
    assert len(end["usage"]) == 2


def test_agent_reads_the_result_of_its_search(fake_agent_llm, fake_search):
    """Spec 007 AC-5.5: in its second call, the LLM gets the first messages, its own request and
    the tool's result, in that order. The result is only inside a tool message."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_answer()

    run_agent(fake_agent_llm)

    first, second = (call["messages"] for call in fake_agent_llm.calls)
    assert first == [RULES, QUESTION]
    assert second[:2] == [RULES, QUESTION]
    request, result = second[2:]
    assert request.tool_calls[0]["id"] == result.tool_call_id
    assert (result.type, result.content) == ("tool", "result 1")


def test_agent_searches_before_it_gives_up(fake_agent_llm, fake_search):
    """Spec 007 AC-1.4: an LLM that says "I don't know" at once has to search, and then it finds
    the answer. The first reply is not in the conversation, but its tokens are counted."""
    fake_agent_llm.will_answer()
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    end = run_agent(fake_agent_llm)

    assert end["answer"].statements[0].text == "It was cut."
    assert [message.type for message in end["messages"]] == [
        "system", "human", "ai", "tool", "ai"]
    assert (len(end["steps"]), len(end["usage"])) == (1, 3)


def test_agent_asks_again_only_once(fake_agent_llm, fake_search):
    """Spec 007 AC-1.4, AC-4.2: if the second reply is an answer too, which the API doesn't allow,
    the run ends with it. It never asks a third time."""
    fake_agent_llm.will_answer()
    fake_agent_llm.will_answer()

    end = run_agent(fake_agent_llm)

    assert end["answer"].answered is False
    assert (end["steps"], fake_search.calls, len(fake_agent_llm.calls)) == ([], [], 2)


def test_agent_can_search_again(fake_agent_llm, fake_search):
    """Spec 007 AC-4.4, AC-2.5: after a wrong call the LLM can try again. The labels and the
    steps of every turn are kept."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_call(("delete_recording", {"id": "s1"}))
    fake_agent_llm.will_call(("search_transcript", {"text": "money"}))
    fake_agent_llm.will_answer(("It was cut.", ["c2"]))

    end = run_agent(fake_agent_llm)

    assert [step.error for step in end["steps"]] == [None, UNKNOWN_TOOL, None]
    assert set(end["evidence"].chunks) == {"c1", "c2"}
    assert len(end["usage"]) == 4


def test_agent_runs_share_nothing(fake_agent_llm, fake_search):
    """Spec 007 AC-5.2: two users ask the same compiled graph. The second run starts empty, and
    each search is for its own user."""
    for _ in range(2):
        fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        fake_agent_llm.will_answer()

    run_agent(fake_agent_llm, username="articuno")
    end = run_agent(fake_agent_llm, username="zapdos")

    assert [call["username"] for call in fake_search.calls] == ["articuno", "zapdos"]
    assert fake_search.calls[1]["evidence"] == Evidence()
    assert (len(end["messages"]), len(end["steps"]), len(end["usage"])) == (5, 1, 2)


def test_agent_lets_the_llm_errors_out(fake_agent_llm, fake_search):
    """Spec 007 AC-1.5: an LLM error in the second call leaves the graph as the same object, so
    POST /agent can answer 504."""
    error = LLMTimeout("too slow")
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_fail(error)

    with pytest.raises(LLMTimeout) as raised:
        run_agent(fake_agent_llm)

    assert raised.value is error


def test_agent_lets_our_errors_out(fake_agent_llm, monkeypatch):
    """Spec 007 AC-4.4: if the database fails, the error leaves the graph (it will be a 500), and
    the LLM is not called again, so it never reads its text."""
    error = RuntimeError("could not connect to db as whisper_admin")

    def broken_search(*args, **kwargs):
        raise error

    monkeypatch.setattr(agent, "search_transcript", broken_search)
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))

    with pytest.raises(RuntimeError) as raised:
        run_agent(fake_agent_llm)

    assert raised.value is error
    assert len(fake_agent_llm.calls) == 1


def test_agent_searches_for_real(fake_agent_llm, db_session, user, other_user,
                                 read_only_on_test_db):
    """Spec 007 AC-5.2, AC-5.5: the loop with the real search and the test database. The LLM is
    the only fake. It reads articuno's fragment and never zapdos's, which is closer. (Needs
    Docker.)"""
    add_batch(db_session, "articuno", "b1")
    add_batch(db_session, "zapdos", "b2")
    add_chunk(db_session, 0.9, "The budget was cut", batch_id="b1")
    add_chunk(db_session, 0.95, "The secret of zapdos", batch_id="b2")
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    end = run_agent(fake_agent_llm, embedder=QueryEmbedder())

    read = fake_agent_llm.calls[1]["messages"][-1].content
    assert "The budget was cut" in read
    assert "zapdos" not in read
    assert end["steps"][0].results == 1


# --- Step 5: the limits ---

SEARCH = ("search_transcript", {"text": "budget"})


def test_agent_stops_after_four_tool_calls(fake_agent_llm, fake_search):
    """Spec 007 AC-4.1, AC-4.2: an LLM that always wants a tool gets 4 calls. Repeated and
    failed ones count. The fifth call to the LLM can't use tools, so it has to answer. This is
    the longest run, and it fits in LangGraph's own limit."""
    fake_agent_llm.will_call(SEARCH)
    fake_agent_llm.will_call(SEARCH)
    fake_agent_llm.will_call(("delete_recording", {"id": "s1"}))
    fake_agent_llm.will_call(SEARCH)
    fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    end = run_agent(fake_agent_llm)

    assert [call["allow_tools"] for call in fake_agent_llm.calls] == [
        True, True, True, True, False]
    assert len(end["steps"]) == MAX_TOOL_CALLS
    assert end["answer"].answered is True


def test_agent_makes_six_llm_calls_at_most(fake_agent_llm, fake_search):
    """Spec 007 AC-1.4, AC-4.2: the most expensive run has the second try and then the 4 tool calls.
    The second try is not a step of the graph, so it doesn't use up LangGraph's own limit."""
    fake_agent_llm.will_answer()
    for _ in range(MAX_TOOL_CALLS):
        fake_agent_llm.will_call(SEARCH)
    fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    end = run_agent(fake_agent_llm)

    assert [(call["allow_tools"], call["force_tool"]) for call in fake_agent_llm.calls] == [
        (True, False), (True, True), (True, False), (True, False), (True, False), (False, False)]
    assert (len(end["steps"]), len(end["usage"])) == (MAX_TOOL_CALLS, 6)


def test_tools_node_does_not_run_the_calls_over_the_limit(fake_search):
    """Spec 007 AC-4.1, AC-4.6: 3 calls are used, and one reply asks for 3 more. Only the first
    one runs. The others get an error result, because every request needs one."""
    used = ToolStep(tool="search_transcript", arguments={}, results=1, error=None)
    state = {**asks_for(SEARCH, SEARCH, SEARCH), "steps": [used] * 3}

    update = run_tools_node(state)

    assert len(fake_search.calls) == 1
    assert [(m.content, m.tool_call_id, m.status) for m in update["messages"]] == [
        ("result 1", "t1", "success"), (TOO_MANY_CALLS, "t2", "error"),
        (TOO_MANY_CALLS, "t3", "error")]
    assert [step.error for step in update["steps"]] == [None, TOO_MANY_CALLS, TOO_MANY_CALLS]
    assert set(update["evidence"].chunks) == {"c1"}


class SlowLLM:
    """Supports spec 007 AC-4.3: an LLM whose calls take `seconds` of a fake clock, so the test
    doesn't wait. now() is the clock."""

    def __init__(self, llm, seconds):
        self.llm, self.seconds, self.time = llm, seconds, 1000.0

    def now(self):
        return self.time

    def next_step(self, messages, **options):
        self.time += self.seconds
        return self.llm.next_step(messages, **options)


def test_agent_gives_each_call_the_time_that_is_left(fake_agent_llm, fake_search):
    """Spec 007 AC-4.3: 30 seconds for each call at most, and never more than what is left of
    the 60. With calls of 25 s, the third one has only 10 s."""
    for _ in range(2):
        fake_agent_llm.will_call(SEARCH)
    fake_agent_llm.will_answer()
    slow = SlowLLM(fake_agent_llm, seconds=25)

    run_agent(slow, clock=slow.now, deadline=slow.now() + RUN_TIMEOUT_SECS)

    assert [call["timeout"] for call in fake_agent_llm.calls] == [30, 30, 10]


def test_the_second_try_uses_the_time_of_the_run(fake_agent_llm, fake_search):
    """Spec 007 AC-4.3: asking again gives the run no more time. After a call of 40 s, the second
    one has the 20 s that are left."""
    fake_agent_llm.will_answer()
    fake_agent_llm.will_call(SEARCH)
    fake_agent_llm.will_answer()
    slow = SlowLLM(fake_agent_llm, seconds=40)

    with pytest.raises(LLMTimeout):
        run_agent(slow, clock=slow.now, deadline=slow.now() + RUN_TIMEOUT_SECS)

    assert [call["timeout"] for call in fake_agent_llm.calls] == [30, 20]


def test_agent_stops_when_there_is_no_time(fake_agent_llm, fake_search):
    """Spec 007 AC-4.3: no single call is too slow, but two of 30 s use the whole minute. The
    third one is not made: LLMTimeout, which is a 504."""
    for _ in range(3):
        fake_agent_llm.will_call(SEARCH)
    slow = SlowLLM(fake_agent_llm, seconds=30)

    with pytest.raises(LLMTimeout):
        run_agent(slow, clock=slow.now, deadline=slow.now() + RUN_TIMEOUT_SECS)

    assert len(fake_agent_llm.calls) == 2


def test_agent_has_a_second_barrier(fake_search):
    """Spec 007 AC-4.2: an LLM that ignores allow_tools and never answers can't run forever.
    LangGraph stops it, long before its default of 10,007 steps."""
    class Stubborn:
        calls = 0

        def next_step(self, messages, **options):
            self.calls += 1
            if self.calls > 20:
                pytest.fail("the graph has no recursion_limit")
            call = {"name": SEARCH[0], "args": SEARCH[1], "id": f"t{self.calls}",
                    "type": "tool_call"}
            return LLMStep(message=AIMessage("", tool_calls=[call]), answer=None,
                           input_tokens=900, output_tokens=60)

    with pytest.raises(GraphRecursionError):
        run_agent(Stubborn())
    assert len(fake_search.calls) == MAX_TOOL_CALLS


def test_no_database_session_while_the_llm_thinks(fake_agent_llm, db_session, user,
                                                  read_only_on_test_db, monkeypatch):
    """Spec 007 AC-4.6: an LLM call takes seconds, and a session holds a connection. So the
    session of each search is closed before the LLM is called again. (Needs Docker.)"""
    add_batch(db_session, "articuno", "b1")
    add_chunk(db_session, 0.9, "The budget was cut", batch_id="b1")
    real_session = agent_tools.read_only_session
    is_open, opened, seen = [], [], []

    @contextmanager
    def watched_session():
        with real_session() as db:
            is_open.append(db)
            opened.append(db)
            try:
                yield db
            finally:
                is_open.remove(db)

    monkeypatch.setattr(agent_tools, "read_only_session", watched_session)

    class WatchingLLM:
        def next_step(self, messages, **options):
            seen.append(len(is_open))
            return fake_agent_llm.next_step(messages, **options)

    fake_agent_llm.will_call(SEARCH)
    fake_agent_llm.will_answer()

    run_agent(WatchingLLM(), embedder=QueryEmbedder())

    assert len(opened) == 1   # the search did open one
    assert seen == [0, 0]
