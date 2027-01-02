"""Spec 008: what is scored and how the scores become a report (plan section 3).

Pure functions and a fake judge, so no Docker, no key and no RAGAS: every answer is written by
hand, in the form in which the evaluation saves it.
"""
import json
from pathlib import Path

import pytest

from evaluation.judge import Metric, Score
from evaluation.quality import (Action, action_for, calls_for, jobs_for, metrics_for, refusals_for,
                                report, summarise, zeros_for)

# One question, as the evaluation will save it: the answer and everything the LLM read. Here both
# systems give the same answer.
ANSWER = {
    "answered": True,
    "statements": [{"text": "They lay one or two eggs.", "citations": ["c2"]},
                   {"text": "They lay them in July.", "citations": ["c2"]}],
    "read": [{"kind": "fragment", "text": "The nest is in a tree."},
             {"kind": "fragment", "text": "They lay one or two eggs."}],
}
RESULT = {
    "question_id": "q08",
    "kind": "old",
    "question": "How many eggs do hyacinth macaws lay?",
    "expected_answer": "One or two.",
    "ask": ANSWER,
    "agent": ANSWER,
}


def test_one_answer_becomes_one_line_of_the_report(fake_judge):
    """Spec 008 AC-7.4: the whole path with a fake judge, without an LLM or RAGAS. One saved
    answer becomes a job, the job a score, and the score a line of the report."""
    fake_judge.value = 0.5

    scores = {job.key: fake_judge.score(job.metric, job.sample) for job in jobs_for([[RESULT]])}

    assert "ask/q08/1/faithfulness" in scores
    assert "Faithfulness 0.50" in report(summarise(scores))


def test_the_judge_gets_what_the_llm_read_and_said(fake_judge):
    """Spec 008 AC-3.2: the judge sees everything the LLM read, in the same order, and not only
    the cited fragment. The statements arrive as one text."""
    for job in jobs_for([[RESULT]]):
        fake_judge.score(job.metric, job.sample)

    [sample] = {sample for _, sample in fake_judge.calls}   # the same for every metric
    assert sample.question == "How many eggs do hyacinth macaws lay?"
    assert sample.answer == "They lay one or two eggs. They lay them in July."
    assert sample.read == ("The nest is in a tree.", "They lay one or two eggs.")
    assert sample.expected == "One or two."


def test_the_mean_of_several_answers(fake_judge):
    """Spec 008 AC-7.4: the number of a metric is the mean of its scores, not the last one."""
    other = RESULT | {"question_id": "q01"}
    scores = {}
    for job in jobs_for([[RESULT, other]]):
        fake_judge.value = 1.0 if "/q08/" in job.key else 0.5
        scores[job.key] = fake_judge.score(job.metric, job.sample)

    assert "Faithfulness 0.75" in report(summarise(scores))


# --- Which metrics a question gets ---

def names(metrics) -> list[str]:
    """The metrics by their name in the saved files, in alphabetical order."""
    return sorted(metric.value for metric in metrics)


def test_the_five_metrics():
    """Spec 008 AC-3.1: the five metrics, with the names that the saved files use."""
    assert names(Metric) == ["answer_accuracy", "answer_relevancy", "context_precision",
                             "context_recall", "faithfulness"]


def test_ask_gets_the_five_metrics():
    """Spec 008 AC-3.1: a question about content gets every metric in /ask."""
    assert names(metrics_for("ask", "old")) == [
        "answer_accuracy", "answer_relevancy", "context_precision", "context_recall",
        "faithfulness"]


@pytest.mark.parametrize("kind", ["old", "combined", "two_steps"])
def test_the_agent_gets_three_metrics(kind):
    """Spec 008 AC-3.1: the agent can search several times, so its fragments have no single order
    and it gets no context precision. It gets no answer relevancy either."""
    assert names(metrics_for("agent", kind)) == [
        "answer_accuracy", "context_recall", "faithfulness"]


@pytest.mark.parametrize("system, kind", [("ask", "old_unanswerable"),
                                          ("agent", "old_unanswerable"),
                                          ("agent", "unanswerable")])
def test_an_unanswerable_question_gets_no_metric(system, kind):
    """Spec 008 AC-4.1: the judge never sees an unanswerable question, so it can't be part of a
    mean."""
    assert names(metrics_for(system, kind)) == []


def test_a_metadata_question_gets_only_answer_accuracy():
    """Spec 008 AC-4.3: it has no fragments, so there is nothing to measure faithfulness or
    context recall against."""
    assert names(metrics_for("agent", "metadata")) == ["answer_accuracy"]


# --- What to do with each metric of an answer ---

def saved(answered: bool | None, *kinds: str) -> dict:
    """A saved answer whose LLM read one item of each of these kinds."""
    return {"answered": answered,
            "statements": [{"text": "They lay two.", "citations": ["c1"]}] if answered else [],
            "read": [{"kind": kind, "text": f"a {kind}"} for kind in kinds]}


@pytest.mark.parametrize("name", ["answer_accuracy", "answer_relevancy", "context_precision",
                                  "context_recall", "faithfulness"])
def test_an_answer_with_fragments_goes_to_the_judge(name):
    """Spec 008 AC-3.1: the normal case. There is an answer and a fragment, so the judge scores
    every metric."""
    assert action_for(Metric(name), saved(True, "date", "fragment")) is Action.JUDGE


@pytest.mark.parametrize("answered", [False, None])
def test_no_answer_is_a_zero_in_answer_accuracy(answered):
    """Spec 008 AC-4.2, AC-4.5: "I don't know" (False) and a failed run (None) are not right
    answers, so they count as 0 and need no judge."""
    assert action_for(Metric("answer_accuracy"), saved(answered, "fragment")) is Action.ZERO


@pytest.mark.parametrize("answered", [False, None])
@pytest.mark.parametrize("name", ["faithfulness", "answer_relevancy"])
def test_no_answer_has_no_faithfulness_or_relevancy(name, answered):
    """Spec 008 AC-4.2: with no sentence to check there is no score at all. A 0 would say that the
    system invented something."""
    assert action_for(Metric(name), saved(answered, "fragment")) is Action.SKIP


@pytest.mark.parametrize("answered", [False, None])
@pytest.mark.parametrize("name", ["context_recall", "context_precision"])
def test_the_search_is_judged_also_without_an_answer(name, answered):
    """Spec 008 AC-4.2: these two metrics score the search, and the search did find fragments. What
    the LLM did with them later doesn't matter."""
    assert action_for(Metric(name), saved(answered, "fragment")) is Action.JUDGE


@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.parametrize("kinds", [(), ("date",), ("date", "metadata")])
@pytest.mark.parametrize("name", ["context_recall", "context_precision"])
def test_a_search_without_fragments_is_a_zero(name, kinds, answered):
    """Spec 008 AC-4.6: the search found nothing of what the answer needs. The date is always in
    `read`, so a `read` that is not empty proves nothing: only fragments count."""
    assert action_for(Metric(name), saved(answered, *kinds)) is Action.ZERO


def test_a_metadata_answer_goes_to_the_judge():
    """Spec 008 AC-4.3: it has no fragment, and its answer accuracy is judged all the same."""
    assert action_for(Metric("answer_accuracy"), saved(True, "date", "metadata")) is Action.JUDGE


# --- The jobs and the zeros of every run ---

ZERO = Score(value=0.0, calls=0, input_tokens=0, output_tokens=0)


def result(question_id: str, kind: str, agent: dict, ask: dict | None = None) -> dict:
    """One question with its saved answers. Only the old questions are asked to /ask."""
    return {"question_id": question_id, "kind": kind, "question": f"Question {question_id}?",
            "expected_answer": "Two.", "agent": agent, "ask": ask}


def keys(jobs) -> list[str]:
    return sorted(job.key for job in jobs)


def test_each_run_has_its_own_jobs():
    """Spec 008 AC-3.1: one job for each metric, in each run. The runs count from 1, and each job
    has the answer of its run."""
    first, second = saved(True, "date", "fragment"), saved(True, "date", "fragment")
    second["statements"] = [{"text": "They lay three.", "citations": ["c1"]}]

    jobs = jobs_for([[result("a05", "combined", first)], [result("a05", "combined", second)]])

    assert keys(jobs) == ["agent/a05/1/answer_accuracy", "agent/a05/1/context_recall",
                          "agent/a05/1/faithfulness", "agent/a05/2/answer_accuracy",
                          "agent/a05/2/context_recall", "agent/a05/2/faithfulness"]
    assert all(job.key.endswith(f"/{job.metric.value}") for job in jobs)
    assert {(job.key.split("/")[2], job.sample.answer) for job in jobs} == {
        ("1", "They lay two."), ("2", "They lay three.")}


def test_each_system_has_its_own_answer():
    """Spec 008 AC-3.1: an old question is asked to both systems. The jobs of /ask have the answer
    of /ask, and those of the agent have the agent's."""
    ask = saved(True, "fragment") | {"statements": [{"text": "I am /ask.", "citations": ["c1"]}]}

    jobs = jobs_for([[result("q04", "old", saved(True, "date", "fragment"), ask)]])

    answers = {job.key: job.sample.answer for job in jobs}
    assert answers["ask/q04/1/answer_accuracy"] == "I am /ask."
    assert answers["ask/q04/1/answer_relevancy"] == "I am /ask."
    assert answers["ask/q04/1/faithfulness"] == "I am /ask."
    assert answers["agent/q04/1/faithfulness"] == "They lay two."
    assert "agent/q04/1/answer_relevancy" not in answers


def test_the_judge_gets_the_metadata_too():
    """Spec 008 AC-4.4: the agent can use the date and the metadata it read, so the judge needs
    them. Without them, a true "your recording of 30 November" would look invented."""
    jobs = jobs_for([[result("a05", "combined", saved(True, "date", "metadata", "fragment"))]])

    assert {job.sample.read for job in jobs} == {("a date", "a metadata", "a fragment")}


def test_an_answer_with_everything_has_no_zeros():
    """Spec 008 AC-4.2: a zero needs a reason."""
    assert zeros_for([[result("a05", "combined", saved(True, "date", "fragment"))]]) == {}


@pytest.mark.parametrize("answered", [False, None])
def test_no_answer_is_one_zero_and_one_job(answered):
    """Spec 008 AC-4.2, AC-4.5: answer accuracy is 0 without a call, the search is judged, and
    faithfulness is in neither of the two."""
    runs = [[result("a05", "combined", saved(answered, "date", "fragment"))]]

    assert zeros_for(runs) == {"agent/a05/1/answer_accuracy": ZERO}
    assert keys(jobs_for(runs)) == ["agent/a05/1/context_recall"]


def test_a_search_that_finds_nothing_costs_no_call():
    """Spec 008 AC-4.6: no fragment and no answer, so two zeros and nothing for the judge."""
    runs = [[result("a05", "combined", saved(False, "date"))]]

    assert zeros_for(runs) == {"agent/a05/1/answer_accuracy": ZERO,
                               "agent/a05/1/context_recall": ZERO}
    assert jobs_for(runs) == []


def test_metadata_and_unanswerable_questions():
    """Spec 008 AC-4.1, AC-4.3: a metadata question has one job. An unanswerable one has no job and
    no zero, also when the system wrongly answers it."""
    runs = [[result("a01", "metadata", saved(True, "date", "metadata")),
             result("a11", "unanswerable", saved(False, "date")),
             result("q21", "old_unanswerable", saved(True, "date", "fragment"),
                    saved(False, "fragment"))]]

    assert keys(jobs_for(runs)) == ["agent/a01/1/answer_accuracy"]
    assert zeros_for(runs) == {}


@pytest.mark.parametrize("answered", [False, None])
def test_saying_i_dont_know_does_not_help(fake_judge, answered):
    """Spec 008 AC-4.2, AC-4.5: two systems with two right answers each. For the third question,
    one gives a wrong answer and the other gives none. Both get the same answer accuracy: if "I
    don't know" were left out of the mean, the system that answers less would look better."""
    right = [result("a05", "combined", saved(True, "date", "fragment")),
             result("a06", "combined", saved(True, "date", "fragment"))]
    wrong = saved(True, "date", "fragment") | {
        "statements": [{"text": "A wrong answer.", "citations": ["c1"]}]}

    def accuracy(last: dict) -> float:
        runs = [[*right, result("a07", "combined", last)]]
        scores = zeros_for(runs)
        for job in jobs_for(runs):
            fake_judge.value = 0.0 if "wrong" in job.sample.answer else 1.0
            scores[job.key] = fake_judge.score(job.metric, job.sample)
        return summarise(scores)[Metric("answer_accuracy")]

    assert accuracy(saved(answered, "date", "fragment")) == accuracy(wrong) == pytest.approx(2 / 3)


# --- The search of /ask, once for each question ---

def asked(*answers: dict) -> list[list[dict]]:
    """One run for each of these answers of /ask, always to the question q04."""
    return [[result("q04", "old", saved(True, "date", "fragment"), answer)] for answer in answers]


def read(*texts: str, answered: bool | None = True) -> dict:
    """An answer of /ask whose LLM read these fragments, in this order."""
    return saved(answered) | {"read": [{"kind": "fragment", "text": text} for text in texts]}


@pytest.mark.parametrize("kinds", [(), ("date",), ("date", "metadata")])
@pytest.mark.parametrize("name", ["context_recall", "context_precision"])
def test_a_search_that_never_ran_has_no_score(name, kinds):
    """Spec 008 AC-4.6: the run failed before it read a fragment, so there is no search to
    measure. The failure is already a 0 in answer accuracy."""
    assert action_for(Metric(name), saved(None, *kinds)) is Action.SKIP


def test_the_search_of_ask_is_judged_once():
    """Spec 008 AC-3.3: three runs, but only one job for each search metric of /ask. The answers
    are judged in each run, and the agent's searches too, because they can change."""
    jobs = jobs_for(asked(read("one", "two"), read("one", "two"), read("one", "two")))

    assert [key for key in keys(jobs) if "/context_" in key] == [
        "agent/q04/1/context_recall", "agent/q04/2/context_recall", "agent/q04/3/context_recall",
        "ask/q04/all/context_precision", "ask/q04/all/context_recall"]
    assert [key for key in keys(jobs) if "answer_relevancy" in key] == [
        "ask/q04/1/answer_relevancy", "ask/q04/2/answer_relevancy", "ask/q04/3/answer_relevancy"]


def test_each_question_has_its_own_search():
    """Spec 008 AC-3.3: two questions, so two searches, each with its own question and its own
    fragments."""
    agent = saved(True, "date", "fragment")
    run = [result("q01", "old", agent, read("macaws")), result("q02", "old", agent, read("engines"))]

    samples = {job.key: job.sample for job in jobs_for([run, run])}

    assert samples["ask/q01/all/context_recall"].read == ("macaws",)
    assert samples["ask/q01/all/context_recall"].question == "Question q01?"
    assert samples["ask/q02/all/context_recall"].read == ("engines",)
    assert samples["ask/q02/all/context_recall"].question == "Question q02?"


@pytest.mark.parametrize("other", [read("one", "three"), read("two", "one"), read("one"), read(),
                                   read("one", "three", answered=None)])
def test_a_search_that_changes_is_an_error(other):
    """Spec 008 AC-3.3: another fragment, another order, one less, or none. One score for the three
    runs would be false, so the script stops and says which question it is."""
    with pytest.raises(ValueError, match="q04"):
        jobs_for(asked(read("one", "two"), read("one", "two"), other))


def test_a_search_of_ask_that_finds_nothing_is_one_zero():
    """Spec 008 AC-3.3, AC-4.6: no run found a fragment, and none failed."""
    nothing = read(answered=False)

    zeros = zeros_for(asked(nothing, nothing, nothing))

    assert sorted(zeros) == ["ask/q04/1/answer_accuracy", "ask/q04/2/answer_accuracy",
                             "ask/q04/3/answer_accuracy", "ask/q04/all/context_precision",
                             "ask/q04/all/context_recall"]


@pytest.mark.parametrize("position", [0, 1, 2])
def test_a_failed_run_does_not_change_the_search(position):
    """Spec 008 AC-3.3, AC-4.5: one run failed before it read anything. That is not a search with
    another result: the other two are compared, and one of them is judged."""
    answers = [read("one", "two"), read("one", "two")]
    answers.insert(position, read(answered=None))

    jobs = {job.key: job for job in jobs_for(asked(*answers))}

    assert jobs["ask/q04/all/context_recall"].sample.read == ("one", "two")
    assert list(zeros_for(asked(*answers))) == [f"ask/q04/{position + 1}/answer_accuracy"]


def test_when_every_run_failed_there_is_no_search_to_score():
    """Spec 008 AC-4.5, AC-4.6: three failed runs are three zeros in answer accuracy. The search
    gets neither a job nor a zero."""
    runs = asked(*[read(answered=None)] * 3)

    assert sorted(zeros_for(runs)) == ["ask/q04/1/answer_accuracy", "ask/q04/2/answer_accuracy",
                                       "ask/q04/3/answer_accuracy"]
    assert not [key for key in keys(jobs_for(runs)) if key.startswith("ask/")]


# --- The unanswerable questions, and the calls to the judge ---

@pytest.mark.parametrize("answered, right", [(False, True), (True, False), (None, False)])
def test_an_unanswerable_question_is_checked_by_code(answered, right):
    """Spec 008 AC-4.1: only "I don't know" is right. An answer is invented, and a failed run said
    nothing."""
    runs = [[result("a11", "unanswerable", saved(answered, "date"))]]

    assert refusals_for(runs) == {"agent/a11/1": right}


def test_the_unanswerable_questions_of_both_systems_and_every_run():
    """Spec 008 AC-4.1: each system and each run counts, and the other questions are not there."""
    run = [result("q21", "old_unanswerable", saved(False, "date"), saved(True, "fragment")),
           result("q04", "old", saved(False, "date"), saved(False, "fragment")),
           result("a01", "metadata", saved(False, "date"))]

    assert refusals_for([run, run]) == {"ask/q21/1": False, "agent/q21/1": True,
                                        "ask/q21/2": False, "agent/q21/2": True}


def test_the_calls_to_the_judge_for_the_real_questions():
    """Spec 008 AC-3.1, AC-3.3: with the real question files and 3 runs where everything is
    answered from 5 fragments, the jobs need the calls that spec R6 estimates."""
    # Not with load_questions(): importing agent_eval loads the embedding library, about 13 s.
    folder = Path(__file__).parent.parent / "evaluation"
    new, old = (json.loads((folder / name).read_text(encoding="utf-8"))["questions"]
                for name in ("agent_questions.json", "questions.json"))
    five = ["fragment"] * 5
    run = [result(question["id"], question["kind"], saved(True, "date", *five))
           for question in new]
    run += [result(question["id"], "old" if question["answerable"] else "old_unanswerable",
                   saved(True, "date", *five), saved(True, *five)) for question in old]
    metadata = {question["id"] for question in new if question["kind"] == "metadata"}

    calls = {"ask, search": 0, "ask, answers": 0, "agent, content": 0, "agent, metadata": 0}
    for job in jobs_for([run, run, run]):
        system, question_id, number, _ = job.key.split("/")
        if system == "ask":
            part = "ask, search" if number == "all" else "ask, answers"
        else:
            part = "agent, metadata" if question_id in metadata else "agent, content"
        calls[part] += calls_for(job)

    assert calls == {"ask, search": 120, "ask, answers": 300, "agent, content": 390,
                     "agent, metadata": 24}
    assert sum(calls.values()) == 834
