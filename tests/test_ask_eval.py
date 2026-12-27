"""Spec 006 AC-4.7: the pure parts of the end-to-end evaluation script (evaluation/ask_eval.py).

No API, no database and no LLM. The real run is by hand; its results are in spec section 5.
"""
import logging

import pytest

from app.answers import LEAK_MARKER
from app.ask import ask_question
from app.llm import GeneratedAnswer, LLMAnswer, Statement
from app.models import time_now
from app.retrieval import RetrievedChunk
from evaluation.ask_eval import hit_rank, parse_log, reading_sheet

CHUNKS = [RetrievedChunk(chunk_id=i, text="dos huevos", source_type="batch", source_id="u#1",
                         start_ms=0, end_ms=45_000, similarity=0.9, owner="articuno")
          for i in (7, 3)]


class ScriptedGenerator:
    """Supports spec 006 AC-4.7: one good statement and one that leaks the prompt."""

    def generate(self, system, user):
        return GeneratedAnswer(LLMAnswer(answered=True, statements=[
            Statement(text="Ponen dos huevos.", citation_ids=["c1"]),
            Statement(text=LEAK_MARKER, citation_ids=["c1"])]), 1030, 51)


def test_parse_log_reads_the_line_ask_writes(db_session, user, monkeypatch, caplog):
    """Spec 006 AC-4.7: the script reads the line /ask really logs. If its format changes, this
    fails instead of the script believing that the LLM was never called."""
    monkeypatch.setattr("app.ask.embed_query", lambda embedder, question: None)
    monkeypatch.setattr("app.ask.search_chunks", lambda *args, **kwargs: CHUNKS)
    monkeypatch.setattr(logging.getLogger("app"), "propagate", True)
    with caplog.at_level(logging.INFO, logger="app"):
        ask_question(db_session, None, ScriptedGenerator(), user, "¿Cuántos?", time_now())

    call = parse_log(caplog.text)

    assert call.pop("latency_ms") >= 0
    assert call == {"chunk_ids": [7, 3], "input_tokens": 1030, "output_tokens": 51,
                    "removed_citations": 0, "removed_statements": 0, "filtered": 1}


def test_parse_log_without_an_llm_call():
    """Spec 006 AC-4.7: no /ask line means the LLM was not called (AC-4.5); two lines mean
    another question got in, so the numbers can't be trusted."""
    line = ("ask chunks=[1] input_tokens=1 output_tokens=1 latency_ms=1 removed_citations=0 "
            "removed_statements=0 filtered=0\n")
    assert parse_log('INFO: "POST /ask HTTP/1.1" 200 OK') is None
    with pytest.raises(RuntimeError):
        parse_log(line * 2)


def test_hit_rank():
    """Spec 006 AC-4.7 (plan P5): the rank of the first chunk that overlaps the expected range
    of the right recording; None if no chunk does or the question is unanswerable."""
    question = {"answerable": True, "recording": "r1", "start_s": 41.0, "end_s": 45.0}
    hit = {"recording": "r1", "start_ms": 40_000, "end_ms": 85_000}
    other_recording = {**hit, "recording": "r2"}

    assert hit_rank(question, [other_recording, hit]) == 2
    assert hit_rank(question, [other_recording]) is None
    assert hit_rank({"answerable": False}, [hit]) is None


def test_reading_sheet_shows_each_statement_and_its_chunk():
    """Spec 006 AC-4.7: the reader sees the statement, the text it cites, and why a question
    has no answer."""
    answered = {"question_id": "q01", "question": "¿Cuántos huevos?", "expected_answer": "Dos.",
                "answered": True, "llm_call": {},
                "statements": [{"text": "Ponen dos.", "citations": ["c1"]}],
                "citations": [{"id": "c1", "recording": "r1", "start": "00:41",
                               "text": "dos huevos"}]}
    unknown = {"question_id": "q02", "question": "¿Quién?", "expected_answer": None,
               "answered": False, "llm_call": None, "statements": [], "citations": []}

    sheet = reading_sheet([answered, unknown])

    assert "Ponen dos. [c1]" in sheet
    assert "> **c1**, r1 from 00:41: dos huevos" in sheet
    assert "LLM not called" in sheet
