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
from math import floor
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

# The targets, on the mean of the runs (AC-5.1). They don't change after the first full run.
TARGETS = {
    ("ask", Metric.ANSWER_ACC): 0.70, ("agent", Metric.ANSWER_ACC): 0.75,
    ("ask", Metric.FAITHFULNESS): 0.85, ("agent", Metric.FAITHFULNESS): 0.85,
    ("ask", Metric.CONTEXT_RECALL): 0.75, ("agent", Metric.CONTEXT_RECALL): 0.75,
    ("ask", Metric.CONTEXT_PRECISION): 0.70,
}
REFUSALS_TARGET = 29 / 30   # of all the unanswerable questions, both systems and every run
RIGHT_FROM = 0.75           # an answer accuracy of this or more counts as "right" (AC-1.2)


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


def _text(answer: dict) -> str:
    """The statements of an answer as one text, without their citations."""
    return " ".join(statement["text"] for statement in answer["statements"])


def _sample(result: dict, answer: dict) -> Sample:
    """An answer as a judge gets it."""
    return Sample(question=result["question"], answer=_text(answer),
                  read=tuple(read["text"] for read in answer["read"]),
                  expected=result["expected_answer"])


# --- The summary: what the scores say ---

class Status(Enum):
    """A result against its target."""
    MET = "met"
    MISSED = "missed"
    UNKNOWN = "unknown"       # a score is missing, so nobody can say it yet (AC-6.3)
    NO_TARGET = "no target"


def _status(value: float | None, target: float | None, missing: int) -> Status:
    if target is None:
        return Status.NO_TARGET
    if missing or value is None:
        return Status.UNKNOWN
    # With a tiny margin: a mean that is exactly the target can come out as 0.6999999999999998.
    return Status.MET if value + 1e-9 >= target else Status.MISSED


@dataclass(frozen=True)
class MetricResult:
    """One metric of one system."""
    system: str
    metric: Metric
    by_run: tuple[float, ...]   # the mean of each run; only one for the search of /ask
    scored: tuple[int, ...]     # in each run, the questions with something to score
    questions: int              # the questions that have this metric
    missing: int                # the scores that the judge still has to give

    @property
    def mean(self) -> float | None:
        """The mean of the runs, or None if there is no score at all."""
        return fmean(self.by_run) if self.by_run else None

    @property
    def status(self) -> Status:
        return _status(self.mean, TARGETS.get((self.system, self.metric)), self.missing)


@dataclass(frozen=True)
class Reading:
    """An answer that a person has to read, to find the cause (AC-5.4). A score is None if it is
    missing or if there is nothing to score."""
    system: str
    question_id: str
    run: int
    question: str
    expected: str | None        # None: the question is unanswerable
    answer: str                 # empty: "I don't know"
    accuracy: float | None
    faithfulness: float | None


@dataclass(frozen=True)
class Summary:
    """All that the report says."""
    runs: int
    questions: dict[str, int]              # how many questions each system got
    metrics: list[MetricResult]
    refusals: dict[str, bool]              # the result of refusals_for()
    changed: dict[str, dict[int, bool]]    # by system/question: if it was right in each run
    failed: dict[str, str]                 # by system/question/run: the error
    to_read: list[Reading]

    @property
    def missing(self) -> int:
        return sum(result.missing for result in self.metrics)

    @property
    def refusals_status(self) -> Status:
        share = fmean(self.refusals.values()) if self.refusals else None
        return _status(share, REFUSALS_TARGET, missing=0)


def summarise(runs: list[list[dict]], scores: dict[str, Score | None]) -> Summary:
    """What the saved answers and the judge's scores say. A score that is None or isn't there is
    missing. The zeros are added here, so `scores` has only what the judge gave."""
    values = {key: score.value for key, score in zeros_for(runs).items()}
    for job in jobs_for(runs):
        score = scores.get(job.key)
        values[job.key] = None if score is None else score.value

    questions = defaultdict(set)
    failed = {}
    for system, run, result, answer in _answers(runs):
        questions[system].add(result["question_id"])
        if answer["answered"] is None:
            failed[f"{system}/{result['question_id']}/{run}"] = answer["error"]

    refusals = refusals_for(runs)
    return Summary(runs=len(runs),
                   questions={system: len(questions[system]) for system in SYSTEM_METRICS},
                   metrics=_metric_results(runs, values), refusals=refusals,
                   changed=_changed(values, refusals), failed=failed,
                   to_read=_to_read(runs, values, refusals))


def _metric_results(runs: list[list[dict]], values: dict[str, float | None]) -> list[MetricResult]:
    """The mean of each run, for each metric of each system. A key that isn't in `values` was
    skipped: it has nothing to score."""
    by_run = defaultdict(lambda: defaultdict(list))
    questions = defaultdict(set)
    for key, metric, _, _ in _cases(runs):
        system, question_id, run, _ = key.split("/")
        questions[system, metric].add(question_id)
        found = by_run[system, metric][run]   # also when it is skipped: a run can have none
        if key in values:
            found.append(values[key])

    results = []
    for metric in Metric:
        for system in SYSTEM_METRICS:
            if (system, metric) not in by_run:
                continue
            groups = by_run[system, metric].values()
            known = [[value for value in group if value is not None] for group in groups]
            results.append(MetricResult(
                system=system, metric=metric,
                by_run=tuple(fmean(group) for group in known if group),
                scored=tuple(len(group) for group in groups),
                questions=len(questions[system, metric]),
                missing=sum(group.count(None) for group in groups)))
    return results


def _changed(values: dict[str, float | None],
             refusals: dict[str, bool]) -> dict[str, dict[int, bool]]:
    """The questions that were right in one run and not in another (AC-2.5), in order."""
    right = defaultdict(dict)
    for key, value in values.items():
        system, question_id, run, metric = key.split("/")
        if metric == Metric.ANSWER_ACC.value and value is not None:
            right[f"{system}/{question_id}"][int(run)] = value >= RIGHT_FROM
    for key, refused in refusals.items():
        question, run = key.rsplit("/", 1)
        right[question][int(run)] = refused
    return {question: dict(sorted(by_run.items())) for question, by_run in sorted(right.items())
            if len(set(by_run.values())) == 2}


def _to_read(runs: list[list[dict]], values: dict[str, float | None],
             refusals: dict[str, bool]) -> list[Reading]:
    """The answers with a low score, and the answers to questions that have none. A failed run is
    not here: it has nothing to read."""
    found = []
    for system, run, result, answer in _answers(runs):
        key = f"{system}/{result['question_id']}/{run}"
        accuracy = values.get(f"{key}/{Metric.ANSWER_ACC.value}")
        faithfulness = values.get(f"{key}/{Metric.FAITHFULNESS.value}")
        low = ((accuracy is not None and accuracy < RIGHT_FROM)
               or (faithfulness is not None and faithfulness < 1)
               or refusals.get(key) is False)
        if low and answer["answered"] is not None:
            found.append(Reading(system, result["question_id"], run, result["question"],
                                 result["expected_answer"], _text(answer), accuracy, faithfulness))
    return found


# --- The report, as Markdown ---

SYSTEM_NAMES = {"ask": "`/ask`", "agent": "Agent"}
NO_ANSWER = "I don't know"


def _number(value: float | None) -> str:
    """Two decimals, rounded down: 0.696 must not look like a target of 0.70 that was met."""
    return "-" if value is None else f"{floor(round(value * 100, 6)) / 100:.2f}"


def _span(numbers: tuple, text=str) -> str:
    """ "17 to 19", or only "19" if they are all the same."""
    if not numbers:
        return "-"
    lowest, highest = text(min(numbers)), text(max(numbers))
    return lowest if lowest == highest else f"{lowest} to {highest}"


def _table(summary: Summary) -> list[str]:
    """The table of the README (Q11)."""
    lines = ["| Metric | System | Mean | Lowest to highest run | Target | Result "
             "| Questions scored |", "|---|---|---|---|---|---|---|"]
    for result in summary.metrics:
        name = result.metric.value.replace("_", " ").capitalize()
        target = TARGETS.get((result.system, result.metric))
        once = result.system == "ask" and result.metric in SEARCH_METRICS
        status = result.status.value + (f", {result.missing} missing" if result.missing else "")
        lines.append(
            f"| {name} | {SYSTEM_NAMES[result.system]} | {_number(result.mean)} "
            f"| {'the same search' if once else _span(result.by_run, _number)} "
            f"| {'-' if target is None else f'{target:.2f}'} | {status} "
            f"| {_span(result.scored)} of {result.questions} |")
    if summary.refusals:
        right, total = sum(summary.refusals.values()), len(summary.refusals)
        lines.append(f"| Unanswerable, and it said so | both | {right} of {total} | - | 29 of 30 "
                     f"| {summary.refusals_status.value} | - |")
    return lines


def _reading_lines(readings: list[Reading]) -> list[str]:
    """The answers to read, those of the same question together."""
    by_question = defaultdict(list)
    for reading in readings:
        by_question[reading.question_id].append(reading)
    lines = []
    for question_id, group in by_question.items():
        expected = group[0].expected or f"{NO_ANSWER} (unanswerable)"
        lines += [f"### {question_id}. {group[0].question}", "", f"**Expected:** {expected}", ""]
        for reading in group:
            scores = "" if reading.expected is None else (
                f" (accuracy {_number(reading.accuracy)}, "
                f"faithfulness {_number(reading.faithfulness)})")
            lines.append(f"- **{SYSTEM_NAMES[reading.system]}, run {reading.run}**{scores}: "
                         f"{reading.answer or NO_ANSWER}")
        lines.append("")
    return lines


def _name(key: str) -> str:
    """ "ask/q04" or "ask/q04/2" for a reader: "`/ask` q04, run 2"."""
    system, question_id, *run = key.split("/")
    return f"{SYSTEM_NAMES[system]} {question_id}" + (f", run {run[0]}" if run else "")


def report(summary: Summary) -> str:
    """The summary as Markdown: first the table for the README, then what a person has to read."""
    asked = ", ".join(f"{count} to {SYSTEM_NAMES[system] if system == 'ask' else 'the agent'}"
                      for system, count in summary.questions.items())
    lines = ["# Answer quality (spec 008)", ""]
    if summary.missing:
        lines += [f"**Not finished. Missing scores: {summary.missing}.** The means leave them out, "
                  "so they can still change.", ""]
    lines += [*_table(summary), "",
              f"- Questions: {asked}, in {summary.runs} runs. Numbers are rounded down.",
              "- Faithfulness and answer relevancy score only the questions that got an answer. "
              "In answer accuracy, \"I don't know\" and a failed run count as 0.",
              "- The system was tuned on these questions, so the results are a bit optimistic.",
              "", "## Right in one run and not in another", ""]
    lines += [f"- {_name(question)}: " + ", ".join(
        f"run {run} {'right' if right else 'not right'}" for run, right in by_run.items())
        for question, by_run in summary.changed.items()] or ["None."]
    lines += ["", "## Failed runs", ""]
    lines += [f"- {_name(key)}: {error}" for key, error in summary.failed.items()] or ["None."]
    lines += ["", "## Answers to read", "",
              f"Accuracy under {RIGHT_FROM}, faithfulness under 1, or an answer to an unanswerable "
              "question. The cause of each one goes in spec section 5: the transcript, the search, "
              "the LLM or the judge.", ""]
    lines += _reading_lines(summary.to_read) or ["None.", ""]
    return "\n".join(lines)
