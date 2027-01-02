"""Spec 007 AC-6.3, AC-6.4: the questions of the agent's evaluation and the script that asks them
(evaluation/agent_eval.py).

No real LLM and no real embedding model. The real run is by hand; its results are in spec section 5.
"""
import json
from collections import Counter
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from app.agent import ToolStep
from app.llm import LLMAnswer, LLMProviderError, Statement
from evaluation.agent_eval import (EVALUATION_DIR, MeteredAgentLLM, cost_usd, evaluate,
                                   find_problems, load_questions, new_output, reading_sheet,
                                   store_recordings, summary)

KEY = json.loads((EVALUATION_DIR / "agent_questions.json").read_text(encoding="utf-8"))
QUESTIONS = {q["id"]: q for q in KEY["questions"]}
RECORDINGS = {r["id"]: r for r in KEY["recordings"]}
ZONE = ZoneInfo(KEY["time_zone"])
NOW = datetime.fromisoformat(KEY["now"])
TODAY = NOW.astimezone(ZONE).date()


def local_day(recording):
    """Supports spec 007 AC-6.3: the day of a recording for the user, not in UTC."""
    return datetime.fromisoformat(recording["recorded_at"]).astimezone(ZONE).date()


class TestTheFile:

    def test_the_kinds_of_question(self):
        """Spec 007 AC-6.3: 12 questions: 4 of metadata only, 4 combined, 2 of two steps and 2
        without an answer."""
        assert len(QUESTIONS) == len(KEY["questions"]) == 12
        assert Counter(q["kind"] for q in KEY["questions"]) == {
            "metadata": 4, "combined": 4, "two_steps": 2, "unanswerable": 2}

    @pytest.mark.parametrize("question", KEY["questions"], ids=lambda q: q["id"])
    def test_what_each_question_expects(self, question):
        """Spec 007 AC-6.3: each question has its expected answer (none only if it has no answer),
        its tools and its dates."""
        assert (question["answer"] is None) == (question["kind"] == "unanswerable")
        assert question["tools"] == {
            "metadata": ["query_metadata"],
            "combined": ["search_transcript"],
            "two_steps": ["query_metadata", "search_transcript"],
            "unanswerable": ["search_transcript"]}[question["kind"]]
        # Type is a filter of query_metadata only, and a search reads one recording.
        assert ("types" in question) == ("query_metadata" in question["tools"])
        assert ("recording" in question) == ("search_transcript" in question["tools"])
        # Both dates or none, in order and not in the future.
        dates = [question["date_from"], question["date_to"]]
        if dates != [None, None]:
            start, end = map(date.fromisoformat, dates)
            assert start <= end <= TODAY
            if "recording" in question:
                assert start <= local_day(RECORDINGS[question["recording"]]) <= end

    def test_the_recordings(self):
        """Spec 007 AC-6.3: the 4 recordings of spec 006 and one real-time session, all on
        different days before the fixed "now", each with its exported segments."""
        old = json.loads((EVALUATION_DIR / "questions.json").read_text(encoding="utf-8"))
        batches = {r["id"]: r["file"] for r in KEY["recordings"] if r["type"] == "batch"}
        sessions = [r["id"] for r in KEY["recordings"] if r["type"] == "session"]

        # The session is not in questions.json: it would change the results of spec 006.
        assert batches == {r["id"]: r["file"] for r in old["recordings"]}
        assert sessions == ["r5"]
        days = [local_day(r) for r in KEY["recordings"]]
        assert len(set(days)) == 5 and max(days) < TODAY
        for recording in KEY["recordings"]:
            assert recording["duration_ms"] > 0
            assert (EVALUATION_DIR / recording["file"]).is_file()
            assert (EVALUATION_DIR / "segments" / f"{recording['id']}.auto.json").is_file()

    def test_the_cases_that_are_easy_to_get_wrong(self):
        """Spec 007 AC-6.3: a question that says "grabaciones" without "subir" counts both types
        (T8), with a session in those dates; one recording is on another day in UTC (AC-3.7); and
        "now" is a Thursday, so "el jueves pasado" is not today (AC-3.8)."""
        both_types = [q for q in KEY["questions"] if q["kind"] == "metadata"
                      and "grabaciones" in q["question"] and "sub" not in q["question"].lower()]
        assert [q["types"] for q in both_types] == [[None]]
        assert (both_types[0]["date_from"] <= local_day(RECORDINGS["r5"]).isoformat()
                <= both_types[0]["date_to"])
        midnight = datetime.fromisoformat(RECORDINGS["r4"]["recorded_at"])
        assert midnight.astimezone(ZoneInfo("UTC")).date() != local_day(RECORDINGS["r4"])
        assert TODAY.strftime("%w") == "4" and "jueves pasado" in QUESTIONS["a05"]["question"]


def query(results=1, error=None, **arguments):
    """Supports spec 007 AC-6.4: a query_metadata call, as `steps` shows it."""
    return ToolStep("query_metadata", {"order": "newest", **arguments}, results, error)


def search(results=1, error=None, **arguments):
    """Supports spec 007 AC-6.4: a search_transcript call, as `steps` shows it."""
    return ToolStep("search_transcript", {"text": "x", **arguments}, results, error)


WEEK = {"date_from": "2026-12-07", "date_to": "2026-12-13"}
FRIDAY = {"date_from": "2026-12-11", "date_to": "2026-12-11"}
# Made here, so that a change in the real questions doesn't break these tests.
COUNT = {"tools": ["query_metadata"], **WEEK, "types": [None]}
UPLOADS = {**COUNT, "types": [None, "batch"]}
CONTENT = {"tools": ["search_transcript"], **FRIDAY, "recording": "r2"}
LONGEST = {"tools": ["query_metadata", "search_transcript"], **WEEK, "types": [None],
           "recording": "r1"}
SINCE_MONDAY = {**COUNT, "date_from": "2026-12-14", "date_to": "2026-12-17"}
NO_DATES = {"tools": ["search_transcript"], "date_from": None, "date_to": None, "recording": "r1"}
LABELS = {"s1": "r1", "s2": "r2"}


class TestFindProblems:

    @pytest.mark.parametrize("question, steps", [
        (COUNT, [query(**WEEK)]),
        (COUNT, [query(**WEEK, order="longest")]),
        (UPLOADS, [query(**WEEK, type="batch")]),
        (CONTENT, [search(**FRIDAY)]),
        (CONTENT, [search(**FRIDAY), search(**FRIDAY)]),
        (CONTENT, [query(), search(recording="s2")]),
        (CONTENT, [query(**FRIDAY), search(recording="s2", **FRIDAY)]),
        (LONGEST, [query(**WEEK, order="longest"), search(recording="s1")]),
        (NO_DATES, [search()]),
        (NO_DATES, [search(date_to="2026-12-17")]),
        (SINCE_MONDAY, [query(date_from="2026-12-14")]),
        (SINCE_MONDAY, [query(date_from="2026-12-14", date_to="2026-12-20")]),
        (COUNT, [query(results=0, error="Date out of range."), query(**WEEK)]),
    ], ids=["query", "any order", "uploads by type", "search", "two searches",
            "looks the recording up", "recording and date", "two steps", "no dates",
            "until today is no limit", "open end", "end after today", "a corrected call"])
    def test_right(self, question, steps):
        """Spec 007 AC-6.4: the expected tools with the expected dates. A search inside the right
        recording is as good as its date, and a call that didn't run doesn't count."""
        assert find_problems(question, steps, LABELS, TODAY) == []

    @pytest.mark.parametrize("question, steps, problem", [
        (COUNT, [], "query_metadata was not used"),
        (COUNT, [query(error="Date out of range.")], "query_metadata was not used"),
        (CONTENT, [query(**FRIDAY)], "search_transcript was not used"),
        (LONGEST, [search(recording="s1")], "query_metadata was not used"),
        (COUNT, [query(**WEEK), search(**WEEK)], "search_transcript was not needed"),
        (COUNT, [query()], "dates none to none"),
        (COUNT, [query(date_from="2026-12-07", date_to="2026-12-14")],
         "dates 2026-12-07 to 2026-12-14"),
        (COUNT, [query(**WEEK, type="batch")], "type batch"),
        (CONTENT, [search()], "dates none to none"),
        (CONTENT, [search(**FRIDAY), search()], "dates none to none"),
        (CONTENT, [query(), search(recording="s1")], "searched in r1"),
        (CONTENT, [search(recording="s2", **WEEK)], "dates 2026-12-07 to 2026-12-13"),
        (LONGEST, [query(**WEEK), search(**WEEK)], "searched in every recording"),
        (NO_DATES, [search(**FRIDAY)], "dates 2026-12-11 to 2026-12-11"),
    ], ids=["no call", "only a failed call", "no search", "guessed the recording",
            "search for a count", "no dates", "a day more", "sessions left out", "no date",
            "second search without the date", "wrong recording", "right recording, wrong dates",
            "second step without the recording", "invented date"])
    def test_wrong(self, question, steps, problem):
        """Spec 007 AC-6.4: each mistake is found, and named so that a person can check it."""
        problems = find_problems(question, steps, LABELS, TODAY)
        assert len(problems) == 1 and problem in problems[0]


def test_old_questions_expect_one_search_without_dates():
    """Spec 007 AC-6.4: the 24 questions of spec 006 go with the 12 new ones, in the same form.
    They name no date, so the right call is a search without one."""
    questions = load_questions(KEY)

    old = [q for q in questions if q["kind"].startswith("old")]
    assert questions[:12] == KEY["questions"]
    assert Counter(q["kind"] for q in old) == {"old": 20, "old_unanswerable": 4}
    assert all(q["tools"] == ["search_transcript"] for q in old)
    assert all(q["date_from"] is None and q["date_to"] is None for q in old)
    assert (old[0]["question"], old[0]["answer"], old[0]["recording"]) == (
        "¿De dónde son los guacamayos barba azules?", "De el norte de Bolivia.", "r1")
    assert old[-1]["answer"] is None


# A small answer key for the whole script: a batch and a session, one question of each group.
SMALL_KEY = {
    "now": KEY["now"], "time_zone": KEY["time_zone"],
    "recordings": [
        {"id": "r1", "type": "batch", "recorded_at": "2026-12-08T10:00:00+01:00",
         "duration_ms": 60_000},
        {"id": "r5", "type": "session", "recorded_at": "2026-12-10T16:00:00+01:00",
         "duration_ms": 30_000}]}
SMALL_QUESTIONS = [
    {"id": "a01", "kind": "metadata", "question": "¿Cuántas?", "answer": "Dos.", **COUNT},
    {"id": "a09", "kind": "two_steps", "question": "¿La más larga?", "answer": "Un nido.",
     **LONGEST},
    {"id": "q01", "kind": "old", "question": "¿Nidos?", "answer": "En árboles.", **NO_DATES},
    {"id": "q21", "kind": "old_unanswerable", "question": "¿Quién?", "answer": None,
     **NO_DATES, "recording": None}]


@pytest.fixture
def segments_dir(tmp_path):
    """Supports spec 007 AC-6.4: the exported segments of the two small recordings."""
    for recording, text in (("r1", "Hace el nido en los árboles."), ("r5", "La demo es en enero.")):
        (tmp_path / f"{recording}.auto.json").write_text(json.dumps(
            {"segments": [{"start": 0.0, "end": 20.0, "text": text}]}), encoding="utf-8")
    return tmp_path


@pytest.fixture
def results(db_session, read_only_on_test_db, fake_embedder, fake_agent_llm, fake_answer_generator,
            segments_dir, monkeypatch):
    """Supports spec 007 AC-6.4: the whole evaluation of the small key with fake models. The LLM
    answers q01 at first without a tool (AC-1.4), and fails in the last question."""
    # The fake vectors have no meaning, so no similarity would pass the threshold.
    monkeypatch.setattr("app.agent_tools.RELEVANCE_THRESHOLD", -1)
    monkeypatch.setattr("app.ask.RELEVANCE_THRESHOLD", -1)
    fake_agent_llm.will_call(("query_metadata", WEEK))
    fake_agent_llm.will_answer(("Tienes dos.", ["q1"]))
    fake_agent_llm.will_call(("query_metadata", {**WEEK, "order": "longest"}))
    fake_agent_llm.will_call(("search_transcript", {"text": "nido", "recording": "s1"}))
    fake_agent_llm.will_answer(("En los árboles.", ["c1"]))
    fake_agent_llm.will_answer()
    fake_agent_llm.will_call(("search_transcript", {"text": "nido", **FRIDAY}))
    fake_agent_llm.will_answer()
    fake_agent_llm.will_fail(LLMProviderError("down"))
    fake_answer_generator.answer = LLMAnswer(answered=True, statements=[
        Statement(text="En árboles.", citation_ids=["c1"])])

    user = store_recordings(db_session, fake_embedder, SMALL_KEY["recordings"], segments_dir)
    saved = []
    results = evaluate(db_session, fake_embedder, fake_agent_llm, fake_answer_generator, user,
                       SMALL_KEY, SMALL_QUESTIONS, save=lambda r: saved.append(len(r)))
    # Saved after each question, so a crash doesn't lose the answers already paid.
    assert saved == [1, 2, 3, 4]
    return {r["question_id"]: r for r in results}


class TestTheRun:

    def test_the_agent_reads_the_recordings_with_their_dates(self, results):
        """Spec 007 AC-6.3, AC-6.4: a batch and a closed session, ingested on their fixed dates, are
        what the agent counts, and "s1" is known to be r1."""
        count, longest = results["a01"]["agent"], results["a09"]["agent"]

        assert (count["problems"], longest["problems"]) == ([], [])
        assert count["citations"][0]["total_recordings"] == 2
        assert count["citations"][0]["total_duration_ms"] == 90_000
        assert longest["labels"]["s1"] == "r1"
        assert longest["citations"][0]["source_id"] == "evaluation#r1"
        assert longest["citations"][0]["text"] == "Hace el nido en los árboles."

    def test_what_is_recorded_of_a_question(self, results):
        """Spec 007 AC-6.4: tools and dates, right or wrong, LLM calls, tokens and time."""
        agent = results["a09"]["agent"]

        assert [s["tool"] for s in agent["steps"]] == ["query_metadata", "search_transcript"]
        assert agent["steps"][0]["arguments"] == {**WEEK, "order": "longest"}
        assert (agent["llm_calls"], agent["input_tokens"], agent["output_tokens"]) == (3, 2700, 180)
        assert agent["seconds"] >= 0
        assert "2026-12-11" in results["q01"]["agent"]["problems"][0]

    def test_the_forced_calls_are_counted(self, results):
        """Spec 007 AC-1.4, AC-6.4: how often the LLM answered without a tool is part of the result.
        The sheet shows it in the question that needed it, and only there."""
        forced = {name: r["agent"]["forced_calls"] for name, r in results.items()}
        text = reading_sheet(list(results.values()))

        assert forced == {"a01": 0, "a09": 0, "q01": 1, "q21": 0}
        assert results["q01"]["agent"]["llm_calls"] == 3
        assert "Questions where the agent was forced to use a tool: 1 of 4" in text
        assert text.count("**Forced calls:** 1") == text.count("**Forced calls:**") == 1
        assert text.index("## q01.") < text.index("**Forced calls:**") < text.index("## q21.")

    def test_only_the_old_questions_go_to_ask(self, results):
        """Spec 007 AC-6.4 (plan P2): /ask answers the old questions over the same chunks, to
        compare both on equal terms."""
        assert results["a01"]["ask"] is None
        ask = results["q01"]["ask"]
        assert ask["statements"] == [{"text": "En árboles.", "citations": ["c1"]}]
        assert (ask["llm_calls"], ask["input_tokens"], ask["output_tokens"]) == (1, 900, 60)

    def test_a_failed_question_is_recorded(self, results):
        """Spec 007 AC-6.4: a 502 or a 504 is a result too, and the run goes on."""
        agent = results["q21"]["agent"]

        assert "502" in agent["error"]
        assert agent["problems"] == ["the run failed"]
        assert results["q21"]["ask"]["answered"] is True

    def test_the_sheet_to_read_the_answers(self, results):
        """Spec 007 AC-6.4: the reader sees what was expected, the tools and dates, each statement
        and the text or the numbers it cites."""
        sheet = reading_sheet(list(results.values()))

        assert "**Expected:** Dos." in sheet
        assert "query_metadata date_from=2026-12-07 date_to=2026-12-13 order=longest" in sheet
        assert "search_transcript text=nido recording=s1 (r1)" in sheet
        assert "**Agent:** En los árboles. [c1]" in sheet
        assert "**/ask:** En árboles. [c1]" in sheet
        assert "> **c1**, r1 from 00:00: Hace el nido en los árboles." in sheet
        assert "> **q1**, 2026-12-07 to 2026-12-13: 2 recordings, 01:30" in sheet
        assert "**Tools and dates:** wrong" in sheet
        assert "502" in sheet

    def test_the_summary(self, results):
        """Spec 007 AC-6.4, AC-6.5: the parts of the gate that need no reader, and the cost by
        number of tool calls, for the table of R4."""
        text = summary(list(results.values()))

        assert "New questions, right tools and dates: 2 of 2" in text
        # A failed question is not "I don't know".
        assert "Old unanswerable questions without an answer: agent 0 of 1, /ask 0 of 1" in text
        # The mean of a01 (2 LLM calls) and q01 (3, one of them forced).
        assert "| 1 | 2 | 2250 | 150 |" in text
        assert "| 2 | 1 | 2700 | 180 |" in text


def test_the_meter_counts_a_forced_call_that_fails(fake_agent_llm):
    """Spec 007 AC-6.4: the meter passes force_tool on, and counts it before the call: a question
    that ends in a 502 there needed the second try too."""
    fake_agent_llm.will_fail(LLMProviderError("down"))
    meter = MeteredAgentLLM(fake_agent_llm)

    with pytest.raises(LLMProviderError):
        meter.next_step([], allow_tools=True, timeout=5, force_tool=True)

    assert fake_agent_llm.calls[0]["force_tool"] is True
    assert (meter.forced_calls, meter.llm_calls) == (1, 0)
    meter.reset()
    assert meter.forced_calls == 0


def test_cost():
    """Spec 007 AC-6.4: the prices of ADR 0008, 0.10 USD per million input tokens and 0.50 per
    million output tokens."""
    assert cost_usd(6200, 460) == pytest.approx(0.00085)


def test_a_second_run_does_not_overwrite_the_first(tmp_path, monkeypatch):
    """Spec 007 AC-6.4: every run has its own files, also two on the same day. Its answers were paid
    and read by a person."""
    monkeypatch.setattr("evaluation.agent_eval.RESULTS_DIR", tmp_path)
    names = []
    for _ in range(3):
        output = new_output(date(2026, 12, 31))
        output.with_suffix(".json").touch()
        names.append(output.name)

    assert names == ["2026-12-31-agent", "2026-12-31-agent-2", "2026-12-31-agent-3"]
