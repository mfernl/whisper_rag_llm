"""What is scored, and how the scores become a report (spec 008, plan section 3).

Pure functions: no LLM, no network, no files. The path of an answer:

    saved answers -> jobs_for() -> [a judge scores each job] -> summarise() -> report()
                  -> zeros_for(): the scores that are 0 without a judge
                  -> refusals_for(): the unanswerable questions, right or wrong
"""
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum
from statistics import fmean

from evaluation.judge import Metric, Sample, Score

# The metrics of a normal question about content, for each system (AC-3.1).
SYSTEM_METRICS = {
    "ask": (Metric.ANSWER_ACC, Metric.ANSWER_RELEVANCY, Metric.CONTEXT_PRECISION,
            Metric.CONTEXT_RECALL, Metric.FAITHFULNESS),
    "agent": (Metric.ANSWER_ACC, Metric.CONTEXT_RECALL, Metric.FAITHFULNESS),
}
# These two score what the search found. The others score what the LLM answered.
SEARCH_METRICS = (Metric.CONTEXT_PRECISION, Metric.CONTEXT_RECALL)
# The calls that each metric makes to the judge (spec section 3.3). Context precision is not here:
# it makes one for each fragment.
CALLS = {Metric.FAITHFULNESS: 2, Metric.ANSWER_ACC: 2, Metric.ANSWER_RELEVANCY: 1,
         Metric.CONTEXT_RECALL: 1}


@dataclass(frozen=True)
class Job:
    """One score to get. `key` is its name in the saved scores: system/question/run/metric."""
    key: str
    metric: Metric
    sample: Sample


def calls_for(job: Job) -> int:
    """How many calls to the judge a job needs."""
    if job.metric is Metric.CONTEXT_PRECISION:
        return len(job.sample.read)
    return CALLS[job.metric]


def is_unanswerable(kind: str) -> bool:
    """Both kinds, unanswerable and old_unanswerable: no recording has the answer."""
    return "unanswerable" in kind


def metrics_for(system: str, kind: str) -> tuple[Metric, ...]:
    """The metrics that a question gets (AC-3.1). `system` is "ask" or "agent"; `kind` is the kind
    of the question, as in the saved answers: old, combined, two_steps, metadata, unanswerable or
    old_unanswerable. It looks only at the question, not at what was answered."""
    if is_unanswerable(kind):   # checked by code, in refusals_for() (AC-4.1)
        return ()
    if kind == "metadata":      # no fragments to compare the answer with (AC-4.3)
        return (Metric.ANSWER_ACC,)
    return SYSTEM_METRICS[system]


class Action(Enum):
    """What to do with one metric of one answer."""
    JUDGE = "judge"   # ask the judge
    ZERO = "zero"     # the score is 0, without a call
    SKIP = "skip"     # no score: there is nothing to measure


def action_for(metric: Metric, answer: dict) -> Action:
    """What to do with a metric that metrics_for() gave to this question. `answer` is a saved
    answer of /ask or the agent: `answered` is True, False ("I don't know") or None (the run
    failed), and `read` has what the LLM read, each item with its kind (fragment, metadata or
    date)."""
    if metric in SEARCH_METRICS:
        # The agent always reads the date, so a `read` that isn't empty proves nothing.
        if any(item["kind"] == "fragment" for item in answer["read"]):
            return Action.JUDGE   # also without an answer: the search did its work
        # No fragment: the search found nothing, or the run failed before it searched (AC-4.6).
        return Action.SKIP if answer["answered"] is None else Action.ZERO
    if answer["answered"]:
        return Action.JUDGE
    # "I don't know" and a failed run are not right answers, but they have no sentence that could
    # be invented or off the subject (AC-4.2, AC-4.5).
    return Action.ZERO if metric is Metric.ANSWER_ACC else Action.SKIP


def _answers(runs: list[list[dict]]) -> Iterator[tuple[str, int, dict, dict]]:
    """Every saved answer, as (system, run, result, answer). Each run is the list of its results:
    one result is one question, with the answer of each system in result["ask"] and
    result["agent"]. The first run is number 1."""
    for run, results in enumerate(runs, start=1):
        for result in results:
            for system in SYSTEM_METRICS:
                if result[system] is not None:   # the new questions are never asked to /ask
                    yield system, run, result, result[system]


def _search_result(results: list[dict]) -> dict:
    """The result that stands for the search of /ask in every run. `results` has the same question
    once for each run. The search is exact, so all the runs must have read the same (AC-3.3)."""
    # A run that failed and read nothing says nothing about the search.
    searched = [result for result in results
                if result["ask"]["answered"] is not None or result["ask"]["read"]]
    if not searched:
        return results[0]   # every run failed, so action_for() will skip it
    for other in searched[1:]:
        if other["ask"]["read"] != searched[0]["ask"]["read"]:
            raise ValueError(f"{other['question_id']}: /ask read different fragments in two runs, "
                             "so one score can't stand for all of them")
    return searched[0]


def _search_cases(runs: list[list[dict]]) -> list[tuple[str, Metric, dict, dict]]:
    """The search metrics of /ask, as the cases of _cases(), but once for each question. In the
    key, the number of the run is the word "all": ask/q04/all/context_recall."""
    by_question = defaultdict(list)
    for system, _, result, _ in _answers(runs):
        if system == "ask":
            by_question[result["question_id"]].append(result)

    cases = []
    for question_id, results in by_question.items():
        result = _search_result(results)
        for metric in metrics_for("ask", result["kind"]):
            if metric in SEARCH_METRICS:
                cases.append((f"ask/{question_id}/all/{metric.value}", metric, result,
                              result["ask"]))
    return cases


def _cases(runs: list[list[dict]]) -> list[tuple[str, Metric, dict, dict]]:
    """Every metric of every answer, as (key, metric, result, answer). The key is
    system/question/run/metric."""
    cases = _search_cases(runs)
    for system, run, result, answer in _answers(runs):
        for metric in metrics_for(system, result["kind"]):
            if system == "ask" and metric in SEARCH_METRICS:
                continue   # already there, once for all the runs
            cases.append((f"{system}/{result['question_id']}/{run}/{metric.value}", metric, result,
                          answer))
    return cases


def jobs_for(runs: list[list[dict]]) -> list[Job]:
    """The scores that the judge has to give."""
    return [Job(key, metric, _sample(result, answer))
            for key, metric, result, answer in _cases(runs)
            if action_for(metric, answer) is Action.JUDGE]


def zeros_for(runs: list[list[dict]]) -> dict[str, Score]:
    """The scores that are 0 without asking the judge, by key."""
    return {key: Score(value=0.0, calls=0, input_tokens=0, output_tokens=0)
            for key, metric, _, answer in _cases(runs)
            if action_for(metric, answer) is Action.ZERO}


def refusals_for(runs: list[list[dict]]) -> dict[str, bool]:
    """Each answer to an unanswerable question, by system/question/run: True if the system said
    "I don't know" (AC-4.1). A failed run said nothing, so it isn't right either. It is not a
    Score, so it can't get into the mean of a metric."""
    return {f"{system}/{result['question_id']}/{run}": answer["answered"] is False
            for system, run, result, answer in _answers(runs) if is_unanswerable(result["kind"])}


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
