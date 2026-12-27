"""Spec 006 AC-1.5, AC-1.8: the retrieval evaluation script (plan section 2.4).

The embedding model is faked and the answer key is a small one in tmp_path, so no model, no
database and no Docker. The real comparison is run by hand (AC-1.6).
"""
import json

import numpy as np
import pytest

from evaluation import retrieval_eval
from evaluation.retrieval_eval import (SETUPS, QuestionResult, RankedChunk, Setup,
                                       evaluate_setup, make_setup_5, rank_chunks,
                                       suggest_threshold)

# One axis per topic: a text's vector has a 1 for each topic it mentions, so the similarities
# are known in advance.
TOPICS = ["huevos", "motor", "eggs"]


class FakeEmbedder:
    """Supports spec 006 AC-1.5: topic vectors, and it keeps the texts it was given."""

    def __init__(self):
        self.texts = []

    def encode(self, texts, /, *, batch_size, normalize_embeddings):
        self.texts.extend(texts)
        vectors = np.array([[float(topic in text) for topic in TOPICS] + [0.01]
                            for text in texts])
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


ANSWER_KEY = {
    "recordings": [{"id": "r1", "file": "r1.mp3", "language": "es"},
                   {"id": "r2", "file": "r2.mp3", "language": "en"}],
    "questions": [
        {"id": "q01", "answerable": True, "question_es": "¿Cuántos huevos?",
         "question_en": "How many eggs?", "recording": "r1", "start_s": 41.0, "end_s": 45.0},
        {"id": "q02", "answerable": True, "question_es": "¿Qué motor?",
         "question_en": "Which engine?", "recording": "r1", "start_s": 41.0, "end_s": 45.0},
        {"id": "q03", "answerable": True, "question_es": "¿Y el final?",
         "question_en": "And the end?", "recording": "r1", "start_s": 900.0, "end_s": 905.0},
        {"id": "q04", "answerable": False, "question_es": "¿Un motor?",
         "question_en": "An engine?"},
    ],
}


@pytest.fixture
def segments(tmp_path, monkeypatch):
    """Supports spec 006 AC-1.5: r1 has 7 chunks of 40 s: the second is about "huevos" and
    "motor", the last only about "motor". r2 has one chunk about neither."""
    monkeypatch.setattr(retrieval_eval, "EVALUATION_DIR", tmp_path)
    (tmp_path / "segments").mkdir()
    texts = {"r1": ["nada", "dos huevos y un motor", "nada", "nada", "nada", "nada", "un motor"],
             "r2": ["nothing"]}
    for recording, lines in texts.items():
        data = [{"start": 40.0 * i, "end": 40.0 * i + 40, "text": text}
                for i, text in enumerate(lines)]
        (tmp_path / "segments" / f"{recording}.es.json").write_text(
            json.dumps({"segments": data}), encoding="utf-8")


def result(rank, *, answerable=True, hit_similarity=None, top_similarity=0.9):
    """Supports spec 006 AC-1.5, AC-1.8: a QuestionResult with only what a test needs."""
    return QuestionResult("q", answerable, "es" if answerable else None,
                          [RankedChunk("r1", 0, 1, top_similarity)], rank, hit_similarity)


def test_the_setups_are_those_of_the_spec():
    """Spec 006 AC-1.5: setups 1 to 4, with e5's prefixes and English questions only for the
    translated text."""
    assert [(s.name, s.whisper_mode, s.model_name.split("/")[1], s.query_prefix,
             s.passage_prefix, s.question_field) for s in SETUPS] == [
        ("1", "es", "all-MiniLM-L6-v2", "", "", "question_es"),
        ("2", "es", "paraphrase-multilingual-MiniLM-L12-v2", "", "", "question_es"),
        ("3", "es", "multilingual-e5-small", "query: ", "passage: ", "question_es"),
        ("4", "translate", "all-MiniLM-L6-v2", "", "", "question_en")]


def test_rank_chunks_most_similar_first():
    """Spec 006 AC-1.5: the k rows with the highest dot product, best first, as plain numbers
    (json can't write NumPy's)."""
    ranked = rank_chunks(np.array([1.0, 0.0]), np.array([[0.0, 1.0], [1.0, 0.0], [0.6, 0.8]]), 2)

    assert ranked == [(1, 1.0), (2, 0.6)]
    assert [type(x) for x in ranked[0]] == [int, float]


class TestEvaluateSetup:

    def test_rank_of_a_hit_a_miss_and_an_unanswerable(self, segments):
        """Spec 006 AC-1.3 to AC-1.5: q01's chunk is found first. q02's is the same one, but the
        chunk only about "motor" comes before it: the rank and similarity are those of the hit,
        not of the best chunk. q03's range is in no chunk, a miss. q04 is unanswerable: only its
        nearest chunks."""
        q01, q02, q03, q04 = evaluate_setup(Setup("1", "es", "fake"), FakeEmbedder(), ANSWER_KEY)

        assert (q01.rank, q01.language) == (1, "es")
        assert (q01.top[0].recording, q01.top[0].start_ms, q01.top[0].end_ms) == ("r1", 40_000, 80_000)
        assert q01.hit_similarity == q01.top[0].similarity == pytest.approx(0.707, abs=0.001)
        assert (q02.rank, q02.top[0].start_ms) == (2, 240_000)
        assert q02.hit_similarity == q02.top[1].similarity == pytest.approx(0.707, abs=0.001)
        assert (q03.answerable, q03.rank, q03.hit_similarity) == (True, None, None)
        assert (q04.answerable, q04.rank, q04.hit_similarity, q04.language) == (False, None, None, None)
        assert [len(r.top) for r in (q01, q02, q03, q04)] == [5, 5, 5, 5]

    def test_prefixes_and_question_language(self, segments):
        """Spec 006 AC-1.5: chunks get the passage prefix, questions the query prefix, and the
        question is asked in the setup's language."""
        embedder = FakeEmbedder()

        evaluate_setup(Setup("x", "es", "fake", "query: ", "passage: ", "question_en"),
                       embedder, ANSWER_KEY)

        assert embedder.texts[:8].count("passage: nada") == 5
        assert embedder.texts[8:] == ["query: How many eggs?", "query: Which engine?",
                                      "query: And the end?", "query: An engine?"]


class TestSetup5:

    def test_best_mrr_then_hit_rate(self):
        """Spec 006 AC-1.5 (plan section 2.4): the highest MRR wins and hit rate at 5 breaks a
        tie; unanswerable questions don't count. The model keeps its prefixes."""
        unanswerable = result(None, answerable=False)
        low = (Setup("1", "es", "low"), [result(1), result(None), result(None), unanswerable])
        # Same MRR, 0.5: one hit at 1 and a miss, or two hits at 2.
        one_hit = (Setup("2", "es", "one hit"), [result(1), result(None)])
        two_hits = (Setup("3", "es", "two hits", "query: ", "passage: "),
                    [result(2), result(2), unanswerable, unanswerable])

        assert make_setup_5([low, one_hit, two_hits]) == Setup(
            "5", "auto", "two hits", "query: ", "passage: ")

    def test_asks_in_spanish_even_if_setup_4_wins(self):
        """Spec 006 AC-1.5: only the translated text is asked in English; setup 5 reads the
        original one."""
        setup_4 = Setup("4", "translate", "minilm", question_field="question_en")

        assert make_setup_5([(setup_4, [result(1)])]) == Setup("5", "auto", "minilm")


def test_threshold_is_the_lowest_first_hit():
    """Spec 006 AC-1.8: the threshold keeps every question that has a hit; misses and
    unanswerable questions don't set it."""
    results = [result(1, hit_similarity=0.8), result(3, hit_similarity=0.55),
               result(None, top_similarity=0.2),
               result(None, answerable=False, top_similarity=0.1)]

    assert suggest_threshold(results) == 0.55
