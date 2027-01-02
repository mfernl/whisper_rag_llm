"""The judge: an LLM that reads an answer and gives it a score (spec 008, plan section 5.1).

Ports and Adapters: the evaluation depends on Judge (the port) and never on RAGAS or Gemini.
The tests use a fake one (conftest.py, fake_judge).
"""
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class Metric(Enum):
    """What a score measures. The value is its name in the saved files."""
    FAITHFULNESS = "faithfulness"             # does the answer say only what the LLM read?
    ANSWER_ACC = "answer_accuracy"            # is the answer right, against the expected one?
    ANSWER_RELEVANCY = "answer_relevancy"     # does the answer talk about the question?
    CONTEXT_RECALL = "context_recall"         # did the search find all the expected answer needs?
    CONTEXT_PRECISION = "context_precision"   # are the useful fragments at the top?


@dataclass(frozen=True)
class Sample:
    """One answer, with all that a judge may need to score it."""
    question: str
    answer: str
    read: tuple[str, ...]   # what the LLM read before answering, in the same order
    expected: str


@dataclass(frozen=True)
class Score:
    """A score from 0 to 1, and what it cost to get it."""
    value: float
    calls: int
    input_tokens: int
    output_tokens: int


class Judge(Protocol):
    """Anything that can score an answer: the real judge or a test fake."""

    def score(self, metric: Metric, sample: Sample) -> Score:
        ...
