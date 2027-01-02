"""What is scored, and how the scores become a report (spec 008, plan section 3).

Pure functions: no LLM, no network, no files. The path of an answer:

    saved answers -> jobs_for() -> [a judge scores each job] -> summarise() -> report()
"""
from collections import defaultdict
from dataclasses import dataclass
from statistics import fmean

from evaluation.judge import Metric, Sample, Score


@dataclass(frozen=True)
class Job:
    """One score to get. `key` is its name in the saved scores: system/question/run/metric."""
    key: str
    metric: Metric
    sample: Sample


def jobs_for(runs: list[list[dict]]) -> list[Job]:
    """The scores that the saved answers need. Each run is the list of its answers."""
    return [Job(f"ask/{result['question_id']}/{run}/{Metric.FAITHFULNESS.value}",
                Metric.FAITHFULNESS, _sample(result, result["ask"]))
            for run, results in enumerate(runs, start=1) for result in results]


def _sample(result: dict, answer: dict) -> Sample:
    """An answer as a judge gets it: the statements as one text, without their citations."""
    return Sample(question=result["question"],
                  answer=" ".join(statement["text"] for statement in answer["statements"]),
                  read=tuple(read["text"] for read in answer["read"]),
                  expected=result["expected_answer"])


def summarise(scores: dict[str, Score]) -> dict[Metric, float]:
    """The mean of each metric, from the scores by key."""
    values = defaultdict(list)
    for key, score in scores.items():
        values[Metric(key.rsplit("/", 1)[1])].append(score.value)
    return {metric: fmean(found) for metric, found in values.items()}


def report(summary: dict[Metric, float]) -> str:
    """The means as text, one line for each metric."""
    return "\n".join(f"{metric.value.capitalize()} {mean:.2f}" for metric, mean in summary.items())
