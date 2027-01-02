"""Spec 008: what is scored and how the scores become a report (plan section 3).

Pure functions and a fake judge, so no Docker, no key and no RAGAS: every answer is written by
hand, in the form in which the evaluation saves it.
"""
from evaluation.quality import jobs_for, report, summarise

# One run with one question, as `ask` will save it: the answer and everything the LLM read.
ANSWER = {
    "question_id": "q08",
    "question": "How many eggs do hyacinth macaws lay?",
    "expected_answer": "One or two.",
    "ask": {
        "answered": True,
        "statements": [{"text": "They lay one or two eggs.", "citations": ["c2"]},
                       {"text": "They lay them in July.", "citations": ["c2"]}],
        "read": [{"kind": "fragment", "text": "The nest is in a tree."},
                 {"kind": "fragment", "text": "They lay one or two eggs."}],
    },
}


def test_one_answer_becomes_one_line_of_the_report(fake_judge):
    """Spec 008 AC-7.4: the whole path with a fake judge, without an LLM or RAGAS. One saved
    answer becomes a job, the job a score, and the score a line of the report."""
    fake_judge.value = 0.5

    scores = {job.key: fake_judge.score(job.metric, job.sample) for job in jobs_for([[ANSWER]])}

    assert list(scores) == ["ask/q08/1/faithfulness"]
    assert "Faithfulness 0.50" in report(summarise(scores))


def test_the_judge_gets_what_the_llm_read_and_said(fake_judge):
    """Spec 008 AC-3.2: the judge sees everything the LLM read, in the same order, and not only
    the cited fragment. The statements arrive as one text."""
    for job in jobs_for([[ANSWER]]):
        fake_judge.score(job.metric, job.sample)

    [(_, sample)] = fake_judge.calls
    assert sample.question == "How many eggs do hyacinth macaws lay?"
    assert sample.answer == "They lay one or two eggs. They lay them in July."
    assert sample.read == ("The nest is in a tree.", "They lay one or two eggs.")
    assert sample.expected == "One or two."


def test_the_mean_of_several_answers(fake_judge):
    """Spec 008 AC-7.4: the number of a metric is the mean of its scores, not the last one."""
    other = ANSWER | {"question_id": "q01"}
    scores = {}
    for job, value in zip(jobs_for([[ANSWER, other]]), (1.0, 0.5), strict=True):
        fake_judge.value = value
        scores[job.key] = fake_judge.score(job.metric, job.sample)

    assert "Faithfulness 0.75" in report(summarise(scores))
