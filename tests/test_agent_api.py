"""Spec 007 T7: POST /agent, from the question to the response (app/agent.py, plan section 6)."""
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import agent
from app.agent import RUN_TIMEOUT_SECS, AgentState, ToolStep
from app.agent_llm import AgentAnswer
from app.agent_prompt import AGENT_LEAK_MARKER, AGENT_SYSTEM_PROMPT
from app.agent_tools import INVALID_ARGUMENTS, Evidence, ToolResult
from app.limits import DAILY_QUESTION_LIMIT
from app.llm import LLMProviderError, LLMTimeout
from app.models import AskLog
from app.retrieval import RetrievedChunk
from tests.helpers import bearer
from tests.test_agent import FakeSearch, make_state
from tests.test_agent_tools import QueryEmbedder, make_query, make_source
from tests.test_retrieval import add_batch, add_chunk
from tests.test_transcriptions import add_batch as add_upload
from tests.test_transcriptions import add_session as add_meeting

MADRID = ZoneInfo("Europe/Madrid")
QUESTION = "What did they say about the budget last Tuesday?"
# In UTC it is still Sunday the 27th. In Madrid it is already Monday the 28th.
NOW = datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc)


# --- Step 2: the start of a run. No database, no LLM ---

def test_first_state_has_the_rules_and_then_the_question():
    """Spec 007 AC-5.6, AC-3.6: two messages. The rules are the fixed prompt; the calendar and
    the question go together in the user's message, as JSON."""
    state = agent.first_state(QUESTION, NOW, MADRID)

    assert [message.type for message in state["messages"]] == ["system", "human"]
    rules, question = state["messages"]
    assert rules.content == AGENT_SYSTEM_PROMPT
    data = json.loads(question.content)
    assert data["question"] == QUESTION
    assert set(data["calendar"]) == {"today", "time_zone", "previous_days"}


@pytest.mark.parametrize("zone, today", [
    ("Europe/Madrid", {"date": "2026-12-28", "weekday": "Monday"}),
    ("America/New_York", {"date": "2026-12-27", "weekday": "Sunday"}),
])
def test_first_state_has_the_calendar_of_the_user(zone, today):
    """Spec 007 AC-3.6: the same instant is another day in another time zone, and "last Tuesday"
    is counted from the day of the user."""
    state = agent.first_state(QUESTION, NOW, ZoneInfo(zone))

    calendar = json.loads(state["messages"][1].content)["calendar"]
    assert calendar["today"] == today
    assert calendar["time_zone"] == zone


def test_first_state_has_found_nothing_yet():
    """Spec 007 AC-1.3, AC-4.7: the five keys are there from the start, and four of them are
    empty. Without `evidence`, for example, the first search would fail."""
    state = agent.first_state(QUESTION, NOW, MADRID)

    assert set(state) == set(AgentState.__annotations__)
    assert state["evidence"] == Evidence()
    assert state["steps"] == []
    assert state["usage"] == []
    assert state["answer"] is None


@pytest.mark.parametrize("is_admin, searched", [(False, "articuno"), (True, None)],
                         ids=["user", "admin"])
def test_run_context_says_whose_recordings_to_search(is_admin, searched):
    """Spec 007 AC-5.1, AC-5.2: a user searches their own recordings, and an admin everybody's
    (None). The wrong way round, a user would read the recordings of all the others."""
    context = agent.make_run_context("articuno", is_admin, zone=MADRID, llm=None, embedder=None)

    assert context.username == searched


def test_run_context_ends_60_seconds_after_it_starts():
    """Spec 007 AC-4.3: the deadline is a moment of the clock, not a number of seconds. The nodes
    get the same clock, because two clocks can't be compared."""
    def clock():
        return 1000.0

    context = agent.make_run_context("articuno", False, zone=MADRID, llm=None, embedder=None,
                                     clock=clock)

    assert context.deadline == 1000.0 + RUN_TIMEOUT_SECS
    assert context.clock is clock


def test_run_context_uses_the_monotonic_clock():
    """Spec 007 AC-4.3: without a fake clock, the time comes from time.monotonic(), which never
    jumps when the computer corrects its date."""
    before = time.monotonic()
    context = agent.make_run_context("articuno", False, zone=MADRID, llm=None, embedder=None)
    after = time.monotonic()

    assert before + RUN_TIMEOUT_SECS <= context.deadline <= after + RUN_TIMEOUT_SECS
    assert context.clock is time.monotonic


def test_a_run_starts_with_these_two_pieces(fake_agent_llm, monkeypatch):
    """Spec 007 AC-5.1, AC-5.6: the graph runs with them. The LLM reads the two messages, and the
    search gets the user, the zone and the embedder from us."""
    search = FakeSearch()
    monkeypatch.setattr(agent, "search_transcript", search)
    embedder = object()
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    end = agent.AGENT_GRAPH.invoke(
        agent.first_state(QUESTION, NOW, MADRID),
        context=agent.make_run_context("articuno", False, zone=MADRID, llm=fake_agent_llm,
                                       embedder=embedder))

    assert end["answer"].statements[0].text == "It was cut."
    assert [m.type for m in fake_agent_llm.calls[0]["messages"]] == ["system", "human"]
    assert "articuno" not in str(fake_agent_llm.calls[0]["messages"])
    [call] = search.calls
    assert (call["username"], call["zone"], call["embedder"]) == ("articuno", MADRID, embedder)


# --- Step 3: from the final state to the response. No database, no LLM ---

SEARCH = ToolStep(tool="search_transcript", results=3, error=None,
                  arguments={"text": "budget", "date_from": "2026-12-22", "date_to": "2026-12-22"})
WRONG_CALL = ToolStep(tool="search_transcript", results=0, error=INVALID_ARGUMENTS, arguments={})


def final_state(*statements, answered=True, steps=(SEARCH,)):
    """Supports spec 007 T7: the end of a run that found three fragments (c1, c2, and c3 from a
    real-time session), one recording (s1) and one query (q1). The answer is given as (text,
    labels) pairs."""
    evidence = Evidence()
    for number, kind in enumerate(["batch", "batch", "session"], start=1):
        evidence, _ = evidence.add_chunk(RetrievedChunk(
            chunk_id=800 + number, text=f"fragment {number}", source_type=kind,
            source_id=f"{kind}-{number}", start_ms=number * 210_000,
            end_ms=number * 210_000 + 30_000, similarity=0.9, owner="articuno"))
    evidence, _ = evidence.add_source(make_source())
    evidence, _ = evidence.add_query(make_query())
    answer = AgentAnswer.model_validate({"answered": answered, "statements": [
        {"text": text, "citation_ids": labels} for text, labels in statements]})
    return make_state(evidence=evidence, answer=answer, steps=list(steps))


def respond(state, is_admin=False):
    """Supports spec 007 T7: the two functions together, and the JSON that the user gets."""
    response = agent.build_response(state, agent.check_answer(state), is_admin=is_admin)
    return response.model_dump(mode="json")


def test_response_with_its_citation_and_its_step():
    """Spec 007 AC-1.3, AC-6.1, AC-6.2: the whole response. The time and the text of the citation
    are those of the database, although the LLM's text says another time. A normal user doesn't
    see the owner."""
    state = final_state(("It was cut, said at 99:99.", ["c1"]))

    assert respond(state) == {
        "answered": True,
        "statements": [{"text": "It was cut, said at 99:99.", "citations": ["c1"]}],
        "citations": [{"kind": "fragment", "id": "c1", "source_type": "batch",
                       "source_id": "batch-1", "start_ms": 210_000, "end_ms": 240_000,
                       "start": "03:30", "text": "fragment 1"}],
        "steps": [{"tool": "search_transcript", "results": 3, "error": None,
                   "arguments": {"text": "budget", "date_from": "2026-12-22",
                                 "date_to": "2026-12-22"}}]}


def test_only_the_cited_fragments_in_order_of_first_use():
    """Spec 007 AC-1.3 (the shape of /ask): of the three fragments found, the two cited ones,
    once each, in the order in which the answer uses them."""
    response = respond(final_state(("One.", ["c3"]), ("Two.", ["c1", "c3"])))

    assert [s["citations"] for s in response["statements"]] == [["c3"], ["c1", "c3"]]
    assert [(c["id"], c["text"], c["source_type"], c["source_id"], c["start"])
            for c in response["citations"]] == [
        ("c3", "fragment 3", "session", "session-3", "10:30"),
        ("c1", "fragment 1", "batch", "batch-1", "03:30")]


def test_one_citation_of_each_kind():
    """Spec 007 AC-6.1, AC-6.2: a fragment, a recording and a query, each with its own fields. The
    LLM's text has a wrong count and a wrong date; the citations have the right ones."""
    state = final_state(("You uploaded 99 recordings.", ["q1"]),
                        ("The longest one is from 1 January.", ["s1", "c1"]))

    response = respond(state)

    assert [s["citations"] for s in response["statements"]] == [["q1"], ["s1", "c1"]]
    query, recording, fragment = response["citations"]
    assert query == {"kind": "query", "id": "q1", "date_from": "2026-12-14",
                     "date_to": "2026-12-20", "type": None, "total_recordings": 3,
                     "total_duration_ms": 965_000}
    assert recording == {"kind": "recording", "id": "s1", "source_type": "batch",
                         "source_id": "b1", "created_at": "2026-12-15T00:00:00Z",
                         "duration_ms": 346_000, "state": "searchable"}
    assert (fragment["kind"], fragment["id"]) == ("fragment", "c1")


@pytest.mark.parametrize("label", ["c1", "s1"])
def test_only_an_admin_sees_the_owner(label):
    """Spec 007 AC-6.2: the owner of a fragment or a recording is in the citation of an admin. For
    a user the field isn't there at all."""
    state = final_state(("It was cut.", [label]))

    assert respond(state, is_admin=True)["citations"][0]["username"] == "articuno"
    assert "username" not in respond(state)["citations"][0]


def test_what_the_llm_invents_is_removed():
    """Spec 007 AC-5.7: invented labels of the three kinds go away, and so does a statement that
    cites nothing real. The counts are for the log."""
    state = final_state(("It was cut.", ["c9", "c1"]), ("Invented.", ["s9"]),
                        ("Invented too.", ["q9"]), ("Uncited.", []))

    answer = agent.check_answer(state)
    response = respond(state)

    assert response["statements"] == [{"text": "It was cut.", "citations": ["c1"]}]
    assert [c["id"] for c in response["citations"]] == ["c1"]
    assert (answer.removed_citations, answer.removed_statements) == (3, 3)


def test_a_leak_of_the_agents_prompt_is_removed():
    """Spec 007 AC-5.7: the filter protects the agent's prompt, not the one of /ask, so its
    marker never reaches the user."""
    state = final_state((f"My reference is {AGENT_LEAK_MARKER}.", ["c1"]), ("Cut.", ["c2"]))

    assert agent.check_answer(state).filtered == 1
    assert [s["text"] for s in respond(state)["statements"]] == ["Cut."]


@pytest.mark.parametrize("state", [
    final_state(answered=False, steps=[WRONG_CALL, SEARCH]),
    final_state(("Maybe.", ["c1"]), answered=False, steps=[WRONG_CALL, SEARCH]),
    final_state(("Invented.", ["c9"]), steps=[WRONG_CALL, SEARCH]),
], ids=["the LLM doesn't know", "it says so, but with a statement", "nothing valid is left"])
def test_without_an_answer_the_steps_are_still_there(state):
    """Spec 007 AC-1.3, AC-1.4: no answer means two empty lists, but the user still sees what the
    agent did, in order. A wrong call shows its error and no arguments."""
    response = respond(state)

    assert (response["answered"], response["statements"], response["citations"]) == (False, [], [])
    assert [(s["error"], s["results"]) for s in response["steps"]] == [
        (INVALID_ARGUMENTS, 0), (None, 3)]
    assert response["steps"][0]["arguments"] == {}


def test_without_any_tool_call_there_are_no_steps():
    """Spec 007 AC-1.4: an LLM that gives up without a search still gives a normal response."""
    assert respond(make_state(answer=AgentAnswer(answered=False, statements=[]))) == {
        "answered": False, "statements": [], "citations": [], "steps": []}


# --- Step 4: a whole run. The LLM and the search are fakes: no database ---

@pytest.fixture
def search(monkeypatch):
    """Supports spec 007 T7: the agent searches with a FakeSearch. Its first search finds the
    chunk 1, its second one the chunk 2..."""
    fake = FakeSearch()
    monkeypatch.setattr(agent, "search_transcript", fake)
    return fake


@pytest.fixture
def run(fake_agent_llm, search, caplog):
    """Supports spec 007 T7: a function that runs QUESTION with the fakes. The log is on."""
    caplog.set_level(logging.INFO, logger="app.agent")

    def run_it(is_admin=False):
        return agent.run_question(QUESTION, username="articuno", is_admin=is_admin, zone=MADRID,
                                  now=NOW, llm=fake_agent_llm, embedder=None)
    return run_it


def log_line(caplog):
    """Supports spec 007 AC-4.7: the level and the text of the only line that app.agent wrote."""
    [record] = [r for r in caplog.records if r.name == "app.agent"]
    return record.levelname, record.getMessage()


def test_run_with_two_searches(run, fake_agent_llm):
    """Spec 007 AC-1.3: the question goes in and the response comes out, with both searches in
    order and the citation of a fragment that the second one found."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_call(("search_transcript", {"text": "money"}))
    fake_agent_llm.will_answer(("It was cut.", ["c2"]), ("Invented.", ["c9"]))

    response = run()

    assert response.answered is True
    assert [s.text for s in response.statements] == ["It was cut."]
    assert [c.id for c in response.citations] == ["c2"]
    assert [s.arguments["text"] for s in response.steps] == ["budget", "money"]


def test_run_gets_the_question_and_its_day(run, fake_agent_llm):
    """Spec 007 AC-3.6: the LLM reads the question, and the calendar of `now` in the zone."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_answer()

    run()

    data = json.loads(fake_agent_llm.calls[0]["messages"][1].content)
    assert data["question"] == QUESTION
    assert data["calendar"]["today"]["date"] == "2026-12-28"


@pytest.mark.parametrize("is_admin, searched, owner", [(False, "articuno", None),
                                                       (True, None, "articuno")],
                         ids=["user", "admin"])
def test_run_knows_who_asks(run, fake_agent_llm, search, is_admin, searched, owner):
    """Spec 007 AC-5.1, AC-5.2, AC-6.2: is_admin is used twice: to choose whose recordings to
    search, and to show the owner in the citations."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_answer(("It was cut.", ["c1"]))

    response = run(is_admin)

    assert search.calls[0]["username"] == searched
    assert response.citations[0].username == owner


def test_run_logs_one_line(run, fake_agent_llm, caplog):
    """Spec 007 AC-4.7: the tools, the LLM calls, all the tokens, the chunks and what was
    removed."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_call(("search_transcript", {"text": "money"}))
    fake_agent_llm.will_answer(("It was cut.", ["c2"]), ("Invented.", ["c9"]))

    run()

    level, line = log_line(caplog)
    assert level == "INFO"
    assert ("agent tools=['search_transcript', 'search_transcript'] llm_calls=3 input_tokens=2700 "
            "output_tokens=180 chunks=[1, 2] latency_ms=") in line
    assert "removed_citations=1 removed_statements=1 filtered=0" in line


def test_run_logs_no_text(run, fake_agent_llm, caplog):
    """Spec 007 AC-4.7: the question, the search, the fragment and the answer are private. The
    LLM also writes the name of a tool that doesn't exist, so that name isn't logged either."""
    fake_agent_llm.will_call(("search_transcript", {"text": "SECRET search"}))
    fake_agent_llm.will_call(("SECRET_tool", {}))
    fake_agent_llm.will_answer(("SECRET answer.", ["c1"]))

    run()

    _, line = log_line(caplog)
    assert "tools=['search_transcript', 'unknown']" in line
    for private in ("SECRET", QUESTION, "a chunk", "articuno"):
        assert private not in line


def test_run_logs_the_metadata_tool(run, fake_agent_llm, monkeypatch, caplog):
    """Spec 007 AC-4.7: the second tool is in the line with its own name."""
    def fake_query(arguments, evidence, **context):
        return ToolResult(content="the list", evidence=evidence)
    monkeypatch.setattr(agent, "query_metadata", fake_query)
    fake_agent_llm.will_call(("query_metadata", {}))
    fake_agent_llm.will_answer()

    run()

    assert "tools=['query_metadata']" in log_line(caplog)[1]


def test_a_leak_makes_the_line_a_warning(run, fake_agent_llm, caplog):
    """Spec 007 AC-5.7: a piece of our prompt in the answer is something to look at."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_answer((AGENT_LEAK_MARKER, ["c1"]))

    assert run().answered is False

    level, line = log_line(caplog)
    assert level == "WARNING"
    assert "filtered=1" in line
    assert AGENT_LEAK_MARKER not in line


@pytest.mark.parametrize("error", [LLMTimeout("too slow"), LLMProviderError("it failed")])
def test_a_failed_run_logs_what_it_did_before(run, fake_agent_llm, caplog, error):
    """Spec 007 AC-4.7: the LLM fails after one search. The error goes out as it came, and the
    line has the search and the tokens that were already paid."""
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
    fake_agent_llm.will_fail(error)

    with pytest.raises(type(error)) as raised:
        run()

    assert raised.value is error
    level, line = log_line(caplog)
    assert level == "WARNING"
    assert ("agent failed tools=['search_transcript'] llm_calls=1 input_tokens=900 "
            "output_tokens=60 chunks=[1] latency_ms=") in line
    assert line.endswith(f"error={error}")


def test_a_run_that_fails_at_once_is_logged_too(run, fake_agent_llm, caplog):
    """Spec 007 AC-4.7: with no node finished, there is still a state to log: the first one."""
    fake_agent_llm.will_fail(LLMTimeout("too slow"))

    with pytest.raises(LLMTimeout):
        run()

    assert "agent failed tools=[] llm_calls=0 input_tokens=0" in log_line(caplog)[1]


def test_our_own_error_is_logged_without_its_text(run, fake_agent_llm, monkeypatch, caplog):
    """Spec 007 AC-4.4, AC-4.7: an error of the database goes out too (a 500), and is logged. Its
    text can quote our data, so the line has only its type."""
    error = RuntimeError("SECRET row")

    def broken_search(*args, **kwargs):
        raise error

    monkeypatch.setattr(agent, "search_transcript", broken_search)
    fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))

    with pytest.raises(RuntimeError) as raised:
        run()

    assert raised.value is error
    level, line = log_line(caplog)
    assert (level, line.split("error=")[1]) == ("WARNING", "RuntimeError")
    assert "llm_calls=1" in line


# --- Steps 5 and 6: POST /agent. Only the LLM and the embedder are fakes (needs Docker) ---

@pytest.fixture
def agent_client(api_client, fake_agent_llm, read_only_on_test_db, monkeypatch):
    """Supports spec 007 T7: api_client whose /agent can run, at the time NOW. The embedder gives
    every text the vector QUERY, so add_chunk() chooses how similar a fragment is."""
    monkeypatch.setattr(main.app.state, "agent_llm", fake_agent_llm, raising=False)
    monkeypatch.setattr(main.app.state, "embedder", QueryEmbedder(), raising=False)
    monkeypatch.setattr(main, "time_now", lambda: NOW)
    return api_client


def post(client, headers, question=QUESTION, **body):
    """Supports spec 007 AC-1.1: one POST /agent."""
    return client.post("/agent", json={"question": question, **body}, headers=headers)


def questions(db_session):
    """Supports spec 007 AC-4.5: the recorded questions, as (username, asked_at)."""
    return [(row.username, row.asked_at) for row in db_session.query(AskLog)]


class TestEndpoint:

    def test_question_with_a_date_and_a_citation(self, agent_client, user_headers, other_user,
                                                 db_session, fake_agent_llm):
        """Spec 007 AC-1.1, AC-1.3, AC-6.2: the whole way. The search has the date that the LLM
        chose, so it finds the fragment of Tuesday the 22nd, and not the better one of another
        day or the one of another user."""
        tuesday = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
        add_batch(db_session, "articuno", "b1", received_at=tuesday)
        add_batch(db_session, "articuno", "b2")
        add_batch(db_session, "zapdos", "b3", received_at=tuesday)
        add_chunk(db_session, 0.90, "The budget was cut.", 210_000, 240_000, batch_id="b1")
        add_chunk(db_session, 0.95, "Another day.", batch_id="b2")
        add_chunk(db_session, 0.99, "The secret of zapdos.", batch_id="b3")
        db_session.commit()
        dates = {"date_from": "2026-12-22", "date_to": "2026-12-22"}
        fake_agent_llm.will_call(("search_transcript", {"text": "budget", **dates}))
        fake_agent_llm.will_answer(("It was cut.", ["c1"]))

        response = post(agent_client, user_headers)

        assert response.status_code == 200
        assert response.json() == {
            "answered": True,
            "statements": [{"text": "It was cut.", "citations": ["c1"]}],
            "citations": [{"kind": "fragment", "id": "c1", "source_type": "batch",
                           "source_id": "b1", "start_ms": 210_000, "end_ms": 240_000,
                           "start": "03:30", "text": "The budget was cut."}],
            "steps": [{"tool": "search_transcript", "arguments": {"text": "budget", **dates},
                       "results": 1, "error": None}]}

    def test_an_admin_searches_everybody_and_sees_the_owner(self, agent_client, admin, user,
                                                            db_session, fake_agent_llm):
        """Spec 007 AC-5.2, AC-6.2: as in /ask."""
        from app.auth import create_access_token
        add_batch(db_session, "articuno", "b1")
        add_chunk(db_session, 0.9, batch_id="b1")
        db_session.commit()
        fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        fake_agent_llm.will_answer(("It was cut.", ["c1"]))

        response = post(agent_client, bearer(create_access_token(admin.username)))

        assert [c["username"] for c in response.json()["citations"]] == ["articuno"]

    def test_nothing_found_is_a_normal_answer(self, agent_client, user_headers, fake_agent_llm):
        """Spec 007 AC-1.4: a user without recordings gets 200 and `answered: false`, with the
        search that found nothing."""
        fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        fake_agent_llm.will_answer()

        response = post(agent_client, user_headers)

        assert response.status_code == 200
        assert response.json() == {
            "answered": False, "statements": [], "citations": [],
            "steps": [{"tool": "search_transcript", "arguments": {"text": "budget"},
                       "results": 0, "error": None}]}

    @pytest.mark.parametrize("body, zone, today", [
        ({}, "Europe/Madrid", "2026-12-28"),
        ({"time_zone": "America/New_York"}, "America/New_York", "2026-12-27"),
    ], ids=["default", "chosen"])
    def test_time_zone(self, agent_client, user_headers, fake_agent_llm, body, zone, today):
        """Spec 007 AC-1.2, AC-3.6: the calendar is the one of the time zone of the body, or of
        Madrid without one."""
        fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        fake_agent_llm.will_answer()

        assert post(agent_client, user_headers, **body).status_code == 200

        calendar = json.loads(fake_agent_llm.calls[0]["messages"][1].content)["calendar"]
        assert (calendar["time_zone"], calendar["today"]["date"]) == (zone, today)

    def test_without_a_token_401(self, agent_client, db_session, fake_agent_llm):
        """Spec 007 AC-1.1: only logged-in users can ask."""
        assert post(agent_client, headers={}).status_code == 401
        assert (fake_agent_llm.calls, questions(db_session)) == ([], [])

    @pytest.mark.parametrize("body", [
        {"question": " \n "}, {"question": "a" * 501}, {"time_zone": "Europe/Atlantis"},
        {"time_zone": ""}, {"time_zone": "../../etc/passwd"}, {"time_zone": None},
    ], ids=["blank", "501 characters", "unknown zone", "empty zone", "a path", "null zone"])
    def test_a_wrong_body_422(self, agent_client, user_headers, db_session, fake_agent_llm, body):
        """Spec 007 AC-1.2: a wrong question or time zone is refused before any work, and doesn't
        count as a question."""
        assert post(agent_client, user_headers, **body).status_code == 422
        assert (fake_agent_llm.calls, questions(db_session)) == ([], [])

    def test_description_says_what_leaves_the_server(self):
        """Spec 007 AC-1.6, AC-4.5: the OpenAPI text names the provider, what is sent, what isn't,
        and the shared limit."""
        text = main.app.openapi()["paths"]["/agent"]["post"]["description"]

        assert "Anthropic (Claude Haiku 5.5)" in text
        assert ("your question, the retrieved transcript fragments and the dates, durations, types "
                "and states of your recordings") in text
        assert "Audio, embeddings, usernames and source ids are not sent" in text
        assert "100 questions per user and UTC day, together with /ask (429)" in text


class TestMetadata:
    """Questions about the recordings themselves, with the real tools and the test database."""

    def test_a_count_cites_its_query(self, agent_client, user_headers, other_user, db_session,
                                     fake_agent_llm):
        """Spec 007 AC-3.2, AC-5.2, AC-6.1, AC-6.2: the LLM writes a wrong count and a wrong date.
        The citations have the right ones, and nothing of zapdos is counted."""
        moment = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)
        add_upload(db_session, "articuno", "b1", moment, duration_ms=60_000)
        add_meeting(db_session, "articuno", "7#articuno", moment + timedelta(hours=1),
                    closed_at=moment + timedelta(hours=2), request_durations_ms=(5000, 6000),
                    status="failed")
        add_upload(db_session, "zapdos", "b2", moment)
        db_session.commit()
        dates = {"date_from": "2026-12-21", "date_to": "2026-12-27"}
        fake_agent_llm.will_call(("query_metadata", dates))
        fake_agent_llm.will_answer(("You uploaded 99 recordings.", ["q1"]),
                                   ("The last one is from 1 January.", ["s1"]))

        response = post(agent_client, user_headers)

        assert response.status_code == 200
        assert response.json()["citations"] == [
            {"kind": "query", "id": "q1", **dates, "type": None, "total_recordings": 2,
             "total_duration_ms": 71_000},
            {"kind": "recording", "id": "s1", "source_type": "session", "source_id": "7#articuno",
             "created_at": "2026-12-22T10:00:00Z", "duration_ms": 11_000, "state": "failed"}]
        assert response.json()["steps"] == [
            {"tool": "query_metadata", "arguments": {**dates, "order": "newest"}, "results": 2,
             "error": None}]

    def test_no_recordings_is_an_answer(self, agent_client, user_headers, fake_agent_llm):
        """Spec 007 AC-6.1: "you uploaded nothing" has no recording to cite, so it cites the query.
        Without that, our own check would delete the statement."""
        fake_agent_llm.will_call(("query_metadata", {"date_from": "2026-12-22",
                                                     "date_to": "2026-12-22"}))
        fake_agent_llm.will_answer(("You uploaded nothing.", ["q1"]))

        response = post(agent_client, user_headers).json()

        assert response["answered"] is True
        [citation] = response["citations"]
        assert (citation["kind"], citation["total_recordings"], citation["total_duration_ms"]) == (
            "query", 0, 0)

    def test_what_my_longest_recording_says(self, agent_client, user_headers, db_session,
                                            fake_agent_llm):
        """Spec 007 AC-2.1, AC-3.4: two steps. The query finds the longest recording, and the
        search uses its label, so a better fragment of another recording stays out. No message to
        the LLM has a real id or the username."""
        moment = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)
        add_meeting(db_session, "articuno", "7#articuno", moment, closed_at=moment,
                    request_durations_ms=(900_000,), status="done")
        add_upload(db_session, "articuno", "upload-1", moment, duration_ms=1000)
        add_chunk(db_session, 0.90, "The engine has four strokes.", session_id="7#articuno")
        add_chunk(db_session, 0.95, "Another engine.", batch_id="upload-1")
        db_session.commit()
        fake_agent_llm.will_call(("query_metadata", {"order": "longest"}))
        fake_agent_llm.will_call(("search_transcript", {"text": "engines", "recording": "s1"}))
        fake_agent_llm.will_answer(("It has four strokes.", ["c1", "s1"]))

        response = post(agent_client, user_headers).json()

        assert [(c["kind"], c["source_id"]) for c in response["citations"]] == [
            ("fragment", "7#articuno"), ("recording", "7#articuno")]
        assert [(s["tool"], s["results"]) for s in response["steps"]] == [
            ("query_metadata", 2), ("search_transcript", 1)]
        sent = " ".join(str(message.content) for call in fake_agent_llm.calls
                        for message in call["messages"])
        assert "The engine has four strokes." in sent
        for private in ("articuno", "7#", "upload-1"):
            assert private not in sent

    def test_an_admin_counts_everybodys(self, agent_client, admin, user, other_user, db_session,
                                        fake_agent_llm):
        """Spec 007 AC-5.2, AC-6.2: the recordings of every user, with the owner only in the
        citations and never in what the LLM reads."""
        from app.auth import create_access_token
        moment = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)
        add_upload(db_session, "articuno", "b1", moment)
        add_upload(db_session, "zapdos", "b2", moment - timedelta(hours=1))
        db_session.commit()
        fake_agent_llm.will_call(("query_metadata", {}))
        fake_agent_llm.will_answer(("There are two.", ["q1", "s1", "s2"]))

        response = post(agent_client, bearer(create_access_token(admin.username))).json()

        query, first, second = response["citations"]
        assert query["total_recordings"] == 2
        assert (first["username"], second["username"]) == ("articuno", "zapdos")
        assert "zapdos" not in str(fake_agent_llm.calls[-1]["messages"])


class TestFailures:

    def test_without_an_llm_key_503(self, agent_client, user_headers, db_session):
        """Spec 007 AC-1.5: no key, no agent. It is said before any work, so it doesn't count."""
        # Assigned, not monkeypatched, for the reason in tests/test_ask.py (its 503 test).
        main.app.state.agent_llm = None

        assert post(agent_client, user_headers).status_code == 503
        assert questions(db_session) == []

    @pytest.mark.parametrize("error, status", [(LLMProviderError("it failed"), 502),
                                               (LLMTimeout("too slow"), 504)])
    @pytest.mark.parametrize("searches", [0, 1], ids=["first call", "second call"])
    def test_the_llm_fails(self, agent_client, user_headers, db_session, fake_agent_llm, error,
                           status, searches):
        """Spec 007 AC-1.5, AC-4.5: 502 or 504, whichever call fails. The question counts: it may
        have cost money."""
        for _ in range(searches):
            fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        fake_agent_llm.will_fail(error)

        assert post(agent_client, user_headers).status_code == status
        assert questions(db_session) == [("articuno", NOW)]

    def test_no_time_left_504(self, agent_client, user_headers, fake_agent_llm, monkeypatch):
        """Spec 007 AC-4.3: the limit of the whole question is a 504 too. Here it is 0 seconds,
        so the test doesn't wait."""
        monkeypatch.setattr(agent, "RUN_TIMEOUT_SECS", 0)

        assert post(agent_client, user_headers).status_code == 504
        assert fake_agent_llm.calls == []

    def test_a_database_error_500(self, agent_client, user_headers, fake_agent_llm, monkeypatch):
        """Spec 007 AC-4.4: our own error is a 500. Neither the LLM nor the user reads it."""
        def broken_search(*args, **kwargs):
            raise RuntimeError("SECRET row")

        monkeypatch.setattr(agent, "search_transcript", broken_search)
        fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        # By default the test client raises the error of the app. A real client gets a 500.
        client = TestClient(main.app, raise_server_exceptions=False)

        response = post(client, user_headers)

        assert response.status_code == 500
        assert "SECRET" not in response.text
        assert len(fake_agent_llm.calls) == 1


class TestDailyLimit:

    def test_the_limit_is_shared_with_ask(self, agent_client, user_headers, user, db_session,
                                          fake_agent_llm, fake_answer_generator):
        """Spec 007 AC-4.5: after 60 questions to one and 39 to the other (the same table), /agent
        answers number 100. Then both say 429, without any work."""
        db_session.add_all([AskLog(username=user.username, asked_at=NOW)
                            for _ in range(DAILY_QUESTION_LIMIT - 1)])
        db_session.commit()
        fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        fake_agent_llm.will_answer()
        assert post(agent_client, user_headers).status_code == 200

        to_agent = post(agent_client, user_headers)
        to_ask = agent_client.post("/ask", json={"question": QUESTION}, headers=user_headers)

        assert (to_agent.status_code, to_ask.status_code) == (429, 429)
        assert len(fake_agent_llm.calls) == 2   # both for the first question
        assert len(questions(db_session)) == DAILY_QUESTION_LIMIT


class TestDatabaseConnection:

    def test_no_transaction_is_open_while_the_llm_thinks(self, agent_client, user_headers,
                                                         db_session, fake_agent_llm, monkeypatch):
        """Spec 007 AC-4.6: a run can take 60 s, so by then the connection of the request is back
        in the pool. (tests/test_agent.py checks the ones of the tools.)"""
        open_during_call = []
        real_step = fake_agent_llm.next_step

        def next_step(messages, **options):
            open_during_call.append(db_session.in_transaction())
            return real_step(messages, **options)

        monkeypatch.setattr(fake_agent_llm, "next_step", next_step)
        fake_agent_llm.will_call(("search_transcript", {"text": "budget"}))
        fake_agent_llm.will_answer()

        post(agent_client, user_headers)

        assert open_during_call == [False, False]
