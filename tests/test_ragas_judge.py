"""Spec 008 T6: the real judge, RAGAS's metrics with Gemini (plan section 5.2).

The real metrics and the real openai client, against a server on this machine that answers like
Gemini (conftest.py, fake_gemini). No key, no network, no cost and no embedding model. CI has no
RAGAS, so there this file is skipped.
"""
import json
import os
import signal
import subprocess
import sys
import traceback
from pathlib import Path

import numpy as np
import pytest

# ragas_judge.py does it too, but the next line imports RAGAS before it.
os.environ["RAGAS_DO_NOT_TRACK"] = "true"
pytest.importorskip("ragas", reason="RAGAS is not installed: it is only in requirements-eval.txt, "
                                    "for the evaluation by hand (spec 008 AC-7.4)")

from app.embeddings import EMBEDDING_MODEL
from evaluation import quality_eval
from evaluation.judge import CallBudget, JudgeError, Metric, QuotaExhausted, Sample
from evaluation.ragas_judge import RagasJudge
from tests.test_quality_eval import RUNS, FakeClock

KEY = "AIza-invented-key-0123456789"
SAMPLE = Sample(question="How many eggs does the stork lay?",
                answer="It lays three eggs. It lays them in March.",
                read=("The nest is in the tower.", "The stork lays four eggs in March."),
                expected="Four eggs, in March.")

# What Gemini replies to each metric, in the format that RAGAS asks for.
STATEMENTS = {"statements": ["It lays three eggs.", "It lays them in March."]}


def verdicts(*values):
    return {"statements": [{"statement": "s", "reason": "r", "verdict": v} for v in values]}


def rating(value):
    return {"rating": value}


def question(text="What does the stork lay?", noncommittal=0):
    return {"question": text, "noncommittal": noncommittal}


def attributed(*values):
    return {"classifications": [{"statement": "s", "reason": "r", "attributed": v}
                                for v in values]}


def useful(value):
    return {"reason": "r", "verdict": value}


# A set of good replies for each metric, and the score that they give.
GOOD = {
    Metric.FAITHFULNESS: ([STATEMENTS, verdicts(0, 1)], 0.5),
    Metric.ANSWER_ACC: ([rating(4), rating(2)], 0.75),
    Metric.ANSWER_RELEVANCY: ([question()], 0.6),
    Metric.CONTEXT_RECALL: ([attributed(1, 1, 0, 1)], 0.75),
    Metric.CONTEXT_PRECISION: ([useful(0), useful(1)], 0.5),
}


class TwoVectors:
    """An embedding model with one vector for SAMPLE.question and another for any other text. The
    cosine of the two is 0.6. `texts` has every text it got."""

    def __init__(self):
        self.texts = []
        self.asked, self.other = [1.0, 0.0], [0.6, 0.8]

    def encode(self, texts, **options):
        self.texts += texts
        return np.array([self.asked if SAMPLE.question in text else self.other for text in texts])


@pytest.fixture
def embedder():
    """Supports spec 008 T6: a TwoVectors."""
    return TwoVectors()


@pytest.fixture
def clock():
    """Supports spec 008 T6: a clock that moves only when somebody sleeps."""
    return FakeClock()


@pytest.fixture
def budget(clock):
    """Supports spec 008 T6: the real limits, with a fake clock, so no test waits."""
    return CallBudget(15, 500, 0, clock=clock, sleep=clock.sleep)


@pytest.fixture
def judge(fake_gemini, embedder, budget):
    """Supports spec 008 T6: the real judge, which talks to fake_gemini."""
    return RagasJudge(KEY, embedder, budget, base_url=fake_gemini.url)


def prompts(fake_gemini) -> list[str]:
    """The text of each request."""
    return [request["messages"][0]["content"] for request in fake_gemini.requests]


def asked_about(prompt: str) -> dict:
    """What a prompt of RAGAS asks about: the JSON after its instructions and its examples."""
    return json.loads(prompt.rsplit("\ninput: ", 1)[1].rsplit("\nOutput: ", 1)[0])


# --- The five metrics ---

@pytest.mark.parametrize("metric", Metric, ids=lambda metric: metric.value)
def test_each_metric_gives_its_score_and_its_cost(judge, fake_gemini, metric):
    """Spec 008 AC-6.4: the value, the calls and the tokens of each metric. The calls are those that
    the script announces before it starts."""
    replies, value = GOOD[metric]
    for reply in replies:
        fake_gemini.reply(reply)

    score = judge.score(metric, SAMPLE)

    assert score.value == pytest.approx(value)
    assert score.calls == len(fake_gemini.requests) == len(replies)
    assert score.input_tokens == 700 * len(replies)
    assert score.output_tokens == 40 * len(replies)
    job = quality_eval.Job("", metric, SAMPLE)
    assert score.calls == quality_eval.calls_for(job)


@pytest.mark.parametrize("metric, expected", [
    (Metric.FAITHFULNESS, [
        {"question": SAMPLE.question, "answer": SAMPLE.answer},
        {"context": "\n".join(SAMPLE.read), "statements": STATEMENTS["statements"]}]),
    (Metric.ANSWER_ACC, [
        {"query": SAMPLE.question, "user_answer": SAMPLE.answer,
         "reference_answer": SAMPLE.expected},
        # The second time, RAGAS changes the two answers around.
        {"query": SAMPLE.question, "user_answer": SAMPLE.expected,
         "reference_answer": SAMPLE.answer}]),
    (Metric.ANSWER_RELEVANCY, [{"response": SAMPLE.answer}]),
    (Metric.CONTEXT_RECALL, [
        {"question": SAMPLE.question, "context": "\n".join(SAMPLE.read),
         "answer": SAMPLE.expected}]),
    (Metric.CONTEXT_PRECISION, [
        {"question": SAMPLE.question, "context": fragment, "answer": SAMPLE.expected}
        for fragment in SAMPLE.read]),
], ids=lambda value: value.value if isinstance(value, Metric) else "")
def test_the_texts_that_gemini_gets(judge, fake_gemini, metric, expected):
    """Spec 008 AC-3.2: each text of the sample goes to its place. Faithfulness gets all that the
    LLM read, and context precision gets the fragments one by one, in their order."""
    for reply in GOOD[metric][0]:
        fake_gemini.reply(reply)

    judge.score(metric, SAMPLE)

    assert [asked_about(prompt) for prompt in prompts(fake_gemini)] == expected


def test_the_settings_of_a_request(judge, fake_gemini):
    """Spec 008 AC-6.4: the model and the output limit of the plan, the schema of the metric, and no
    temperature, because this model ignores it."""
    fake_gemini.reply(useful(1))
    judge.score(Metric.CONTEXT_PRECISION, Sample("q", "a", ("one fragment",), "e"))

    request = fake_gemini.requests[0]
    assert request["model"] == "gemini-3.5-flash-lite"
    assert request["max_tokens"] == 4096
    assert request["response_format"]["type"] == "json_schema"
    assert "temperature" not in request


def test_answer_relevancy_uses_the_model_of_the_app(judge, fake_gemini, embedder):
    """Spec 008 AC-3.4: one generated question (strictness 1), and both questions go through the
    app's embed_query(), which adds the prefix that e5 needs."""
    fake_gemini.reply(question("What does the stork lay?"))
    judge.score(Metric.ANSWER_RELEVANCY, SAMPLE)

    assert embedder.texts == ["query: How many eggs does the stork lay?",
                              "query: What does the stork lay?"]


def test_an_evasive_answer_has_no_relevancy(judge, fake_gemini):
    """Spec 008 AC-3.4: if Gemini says that the answer avoids the question, the score is 0."""
    fake_gemini.reply(question(noncommittal=1))
    assert judge.score(Metric.ANSWER_RELEVANCY, SAMPLE).value == 0


def test_a_cosine_over_1_is_1(judge, fake_gemini, embedder):
    """Spec 008 AC-6.3: two equal questions can give 1.0000000000000002, because of the rounding,
    and `score` would refuse it."""
    embedder.asked = embedder.other = [0.3, 0.5]
    vector = np.array([[0.3, 0.5]])
    norm = np.linalg.norm(vector, axis=1)
    assert np.dot(vector, vector.T)[0][0] / (norm * norm)[0] > 1   # the case is real
    fake_gemini.reply(question())

    assert judge.score(Metric.ANSWER_RELEVANCY, SAMPLE).value == 1


# --- Errors: never a number ---

BROKEN = {
    "cut": dict(content='{"rating": 4', finish_reason="length"),
    "cut, but it can be read": dict(content={"rating": 4}, finish_reason="length"),
    "not JSON": dict(content="I would say four."),
    "another JSON": dict(content={"stars": 4}),
    "a rating of 3": dict(content={"rating": 3}),
    "a rating of 5": dict(content={"rating": 5}),
    "blocked": dict(content={"rating": 4}, finish_reason="content_filter"),
    "503": dict(content="The model is overloaded.", status=503),
    "500": dict(content="Internal error.", status=500),
}


@pytest.mark.parametrize("broken", BROKEN.values(), ids=BROKEN)
@pytest.mark.parametrize("position", [1, 2])
def test_one_broken_rating_is_not_hidden(judge, fake_gemini, broken, position):
    """Spec 008 AC-6.3: with one good rating of 4 and the other one broken, RAGAS alone says 1.0. It
    must be a failed score. After the broken one, nothing more is sent."""
    for number in (1, 2):
        fake_gemini.reply(**(broken if number == position else dict(content=rating(4))))

    with pytest.raises(JudgeError):
        judge.score(Metric.ANSWER_ACC, SAMPLE)

    assert len(fake_gemini.requests) == position


@pytest.mark.parametrize("metric, replies", [
    (Metric.FAITHFULNESS, [STATEMENTS, verdicts(1, 2)]),
    (Metric.FAITHFULNESS, [STATEMENTS, verdicts(-1, 1)]),
    (Metric.FAITHFULNESS, [STATEMENTS, verdicts()]),
    (Metric.FAITHFULNESS, [{"statements": []}]),
    (Metric.ANSWER_RELEVANCY, [question("")]),
    (Metric.ANSWER_RELEVANCY, [question("  ")]),
    (Metric.ANSWER_RELEVANCY, [question(noncommittal=2)]),
    (Metric.CONTEXT_RECALL, [attributed(1, 2)]),
    (Metric.CONTEXT_RECALL, [attributed()]),
    (Metric.CONTEXT_PRECISION, [useful(3), useful(1)]),
], ids=["a verdict of 2", "a verdict of -1", "no verdicts", "no statements", "no question",
        "a blank question", "noncommittal 2", "attributed 2", "nothing classified",
        "a verdict of 3"])
def test_a_reply_outside_the_rules_is_a_failed_score(judge, fake_gemini, metric, replies):
    """Spec 008 AC-6.3: the schemas accept any whole number and any empty text, and RAGAS makes a
    score of some of them. Here each one is a failed score."""
    for reply in replies:
        fake_gemini.reply(reply)
    with pytest.raises(JudgeError):
        judge.score(metric, SAMPLE)


@pytest.mark.parametrize("values", [(1,), (1, 1, 0)], ids=["one is missing", "one too many"])
def test_every_statement_needs_its_verdict(judge, fake_gemini, values):
    """Spec 008 AC-6.3: Gemini found 2 statements in the answer. RAGAS divides by the verdicts that
    came back, so with only one of them, a 1, it says 1.0. The message has the two numbers."""
    fake_gemini.reply(STATEMENTS)
    fake_gemini.reply(verdicts(*values))
    with pytest.raises(JudgeError, match=f"2 statements.*{len(values)} verdict"):
        judge.score(Metric.FAITHFULNESS, SAMPLE)


def test_the_real_replies_of_gemini_are_accepted(judge, fake_gemini):
    """Spec 008 AC-6.3: the rules don't refuse a good reply. These two are real ones, from T5."""
    fake_gemini.reply({"statements": ["La cigüeña del parque pone tres huevos.",
                                      "La cigüeña del parque pone los huevos en marzo."]})
    fake_gemini.reply({"statements": [
        {"statement": "La cigüeña del parque pone tres huevos.",
         "reason": "El contexto indica que la cigüeña pone cuatro huevos, no tres.", "verdict": 0},
        {"statement": "La cigüeña del parque pone los huevos en marzo.",
         "reason": "El contexto menciona explícitamente que la cigüeña pone cuatro huevos en "
                   "marzo.", "verdict": 1}]})
    assert judge.score(Metric.FAITHFULNESS, SAMPLE).value == 0.5


def test_a_reply_without_text_is_a_failed_score(judge, fake_gemini):
    """Spec 008 AC-6.3: a reply that has no message, or a message with nothing in it."""
    fake_gemini.reply("x")
    fake_gemini._replies[0][1]["choices"] = []
    with pytest.raises(JudgeError):
        judge.score(Metric.ANSWER_ACC, SAMPLE)

    fake_gemini.reply("x")
    fake_gemini._replies[0][1]["choices"][0]["message"]["content"] = None
    with pytest.raises(JudgeError):
        judge.score(Metric.ANSWER_ACC, SAMPLE)


def test_a_slow_reply_is_a_failed_score(fake_gemini, embedder, budget):
    """Spec 008 AC-6.3: after the timeout the client stops waiting, and doesn't try again."""
    judge = RagasJudge(KEY, embedder, budget, base_url=fake_gemini.url, timeout=0.2)
    fake_gemini.reply(rating(4), delay=0.6)
    fake_gemini.reply(rating(4))

    with pytest.raises(JudgeError, match="Timeout"):
        judge.score(Metric.ANSWER_ACC, SAMPLE)
    assert len(fake_gemini.requests) == 1


def test_no_connection_is_a_failed_score(fake_gemini, embedder, budget):
    """Spec 008 AC-6.3: the same if nobody answers at that address."""
    judge = RagasJudge(KEY, embedder, budget, base_url=fake_gemini.url, timeout=5)
    fake_gemini.stop()
    with pytest.raises(JudgeError, match="Connection"):
        judge.score(Metric.CONTEXT_RECALL, SAMPLE)


def test_the_message_says_what_happened(judge, fake_gemini):
    """Spec 008 AC-6.3: the reason goes into the scores file, in one line and not a long one."""
    fake_gemini.reply({"rating": 3})
    with pytest.raises(JudgeError, match="rating.*3"):
        judge.score(Metric.ANSWER_ACC, SAMPLE)

    for reply in (dict(content="no JSON"), dict(content="long " * 200, status=503)):
        fake_gemini.reply(**reply)
        with pytest.raises(JudgeError) as error:
            judge.score(Metric.ANSWER_ACC, SAMPLE)
        assert "\n" not in str(error.value)
        assert len(str(error.value)) <= 300


def test_after_a_failed_score_the_next_one_starts_clean(judge, fake_gemini):
    """Spec 008 AC-6.3: the error and the cost of one score don't pass to the next one."""
    fake_gemini.reply(rating(4))
    fake_gemini.reply(rating(3))
    with pytest.raises(JudgeError):
        judge.score(Metric.ANSWER_ACC, SAMPLE)

    for reply in (rating(4), rating(4)):
        fake_gemini.reply(reply)
    score = judge.score(Metric.ANSWER_ACC, SAMPLE)
    assert (score.value, score.calls, score.input_tokens) == (1, 2, 1400)


def test_two_scores_of_the_same_metric(judge, fake_gemini):
    """Spec 008 AC-6.3: the statements of one answer are not counted with those of the next one."""
    for reply in (STATEMENTS, verdicts(0, 1), {"statements": ["It lays four eggs."]}, verdicts(1)):
        fake_gemini.reply(reply)
    assert [judge.score(Metric.FAITHFULNESS, SAMPLE).value for _ in range(2)] == [0.5, 1]


# --- The quota ---

def test_one_429_waits_a_minute_and_goes_on(judge, fake_gemini, clock):
    """Spec 008 AC-6.2: the budget sends the request again, and the cost has both."""
    fake_gemini.reply("quota", status=429)
    for reply in GOOD[Metric.ANSWER_ACC][0]:
        fake_gemini.reply(reply)

    score = judge.score(Metric.ANSWER_ACC, SAMPLE)

    assert (score.value, score.calls) == (0.75, 3)
    assert clock.sleeps[0] == 60


def test_the_second_429_is_the_end_of_the_day(judge, fake_gemini, clock):
    """Spec 008 AC-6.2: RAGAS alone hides it, asks for the second rating and waits once more. Here
    there are two requests and one wait, and the script hears that the quota ended."""
    for _ in range(4):
        fake_gemini.reply("quota", status=429)

    with pytest.raises(QuotaExhausted):
        judge.score(Metric.ANSWER_ACC, SAMPLE)

    assert len(fake_gemini.requests) == 2
    assert clock.sleeps.count(60) == 1


def test_every_request_goes_through_the_budget(fake_gemini, embedder, clock):
    """Spec 008 AC-6.2: with one request left, the second rating is not sent. The requests are 4
    seconds apart."""
    budget = CallBudget(15, 500, 499, clock=clock, sleep=clock.sleep)
    judge = RagasJudge(KEY, embedder, budget, base_url=fake_gemini.url)
    fake_gemini.reply(rating(4))

    with pytest.raises(QuotaExhausted):
        judge.score(Metric.ANSWER_ACC, SAMPLE)

    assert len(fake_gemini.requests) == 1
    assert budget.left_today == 0
    assert clock.sleeps == [4]


def test_ctrl_c_stops_at_once(fake_gemini, embedder, clock):
    """Spec 008 AC-6.2: Ctrl+C during a wait stops there. asyncio.run() would keep it for the end of
    the metric, and send the other requests first."""
    def press_ctrl_c(seconds):
        signal.raise_signal(signal.SIGINT)

    budget = CallBudget(15, 500, 0, clock=clock, sleep=press_ctrl_c)
    judge = RagasJudge(KEY, embedder, budget, base_url=fake_gemini.url)
    for _ in SAMPLE.read:
        fake_gemini.reply(useful(1))

    with pytest.raises(KeyboardInterrupt):
        judge.score(Metric.CONTEXT_PRECISION, SAMPLE)
    assert len(fake_gemini.requests) == 1   # the second one had to wait


# --- The key ---

@pytest.mark.parametrize("status", [400, 401, 403])
def test_a_refused_key_stops_the_script(judge, fake_gemini, status):
    """Spec 008 AC-7.3: no other score can work, so it isn't a failed score: the script ends, with a
    message. Google says 400, with no reason, for a key that doesn't exist (seen 2027-01-02)."""
    fake_gemini.reply("API key not valid", status=status)
    with pytest.raises(SystemExit, match=f"GEMINI_API_KEY.*{status}"):
        judge.score(Metric.ANSWER_ACC, SAMPLE)
    assert len(fake_gemini.requests) == 1


@pytest.mark.parametrize("reply", [
    dict(content=f"The key {KEY} is overloaded.", status=503),
    dict(content=f"Incorrect API key provided: {KEY}", status=401),
    dict(content=f"The key {KEY} has no quota.", status=429),
    dict(content=f"Your key is {KEY}"),
    dict(content="." * 247 + KEY, status=503),   # the message is cut in the middle of the key
], ids=["503", "401", "429", "in the reply", "cut"])
def test_the_key_is_in_no_message(judge, fake_gemini, reply):
    """Spec 008 AC-7.3: not even if the service writes it in its error. The whole traceback counts,
    because the console shows it."""
    fake_gemini.reply(**reply)
    fake_gemini.reply(**reply)
    with pytest.raises(BaseException) as error:
        judge.score(Metric.ANSWER_ACC, SAMPLE)

    shown = "".join(traceback.format_exception(error.value)) + repr(error.value)
    assert KEY not in shown
    assert KEY[:12] not in shown


def test_the_key_is_not_in_the_files_nor_on_the_screen(fake_gemini, embedder, clock, tmp_path,
                                                       monkeypatch, capsys):
    """Spec 008 AC-7.3, AC-6.4: the whole command with the real judge, one good score, and then
    errors that have the key. The scores file says who judged."""
    answers = tmp_path / "2027-01-02-quality-answers.json"
    answers.write_text(json.dumps({"runs": RUNS}), encoding="utf-8")
    monkeypatch.setattr(quality_eval, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(quality_eval, "utc_now", clock)
    monkeypatch.setattr(quality_eval, "sleep", clock.sleep)
    monkeypatch.setattr(quality_eval, "load_judge", lambda budget: RagasJudge(
        KEY, embedder, budget, base_url=fake_gemini.url))
    monkeypatch.setattr("builtins.input", lambda text: "yes")
    for reply in (useful(1), useful(0), attributed(1)):
        fake_gemini.reply(reply)
    for _ in range(4):
        fake_gemini.reply(f"{KEY} is overloaded", status=503)
    fake_gemini.reply(f"{KEY} is not valid", status=401)

    with pytest.raises(SystemExit) as stopped:
        quality_eval.main(["score"])

    screen = capsys.readouterr()
    files = [path.read_text(encoding="utf-8") for path in tmp_path.iterdir()]
    assert KEY not in screen.out + screen.err + str(stopped.value) + "".join(files)
    saved = json.loads((tmp_path / "2027-01-02-quality-scores.json").read_text(encoding="utf-8"))
    entries = saved["scores"]
    assert [entry.get("value") for entry in entries.values()] == [
        pytest.approx(1), 1, None, None, None, None]
    assert saved["calls"] == 8   # the refused request was sent too
    assert saved["judge"]["model"] == "gemini-3.5-flash-lite"


# --- Who judges, and what stays off ---

def test_about_says_who_judges(judge):
    """Spec 008 AC-6.4: the model, the RAGAS version and the settings of each metric. What comes
    back from the file is equal, or `score` would think that it is another judge."""
    import ragas

    assert judge.about == {
        "model": "gemini-3.5-flash-lite",
        "ragas": ragas.__version__,
        "max_tokens": 4096,
        "metrics": {
            "faithfulness": {},
            "answer_accuracy": {"max_retries": 1},
            "answer_relevancy": {"strictness": 1, "embeddings": EMBEDDING_MODEL},
            "context_recall": {},
            "context_precision": {},
        },
    }
    assert json.loads(json.dumps(judge.about)) == judge.about


def test_statistics_and_tracing_are_off_before_ragas_is_imported(tmp_path):
    """Spec 008 AC-7.2: in a new process where both are switched on, they are off when somebody
    imports RAGAS for the first time. The import itself is stopped there, so this is fast."""
    script = """
import os, sys
class Spy:
    def find_spec(self, name, path=None, target=None):
        if name == "ragas":
            print(os.environ["RAGAS_DO_NOT_TRACK"], os.environ["LANGSMITH_TRACING_V2"], flush=True)
            os._exit(0)
sys.meta_path.insert(0, Spy())
import evaluation.ragas_judge
"""
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(quality_eval.__file__).parent.parent,
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "RAGAS_DO_NOT_TRACK": "false", "LANGSMITH_TRACING_V2": "true",
             "LANGSMITH_TRACING": "true", "LANGCHAIN_TRACING_V2": "true"})
    assert done.stdout.split() == ["true", "false"], done.stderr


def test_ragas_and_langsmith_read_that_they_are_off(judge, monkeypatch):
    """Spec 008 AC-7.2: the two names are the ones that the installed versions look at."""
    from langsmith.utils import get_env_var, tracing_is_enabled
    from ragas._analytics import do_not_track

    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    for function in (do_not_track, get_env_var):
        function.cache_clear()   # they remember the first thing they read
    assert do_not_track() is True
    assert tracing_is_enabled() is False
    get_env_var.cache_clear()


def test_load_judge_gives_the_real_judge(budget, embedder, tmp_path, monkeypatch):
    """Spec 008 AC-3.4, AC-7.3: with the key of .env and the app's own embedding model."""
    env = tmp_path / ".env"
    env.write_text(f"POSTGRES_DB=development\nGEMINI_API_KEY={KEY}\n", encoding="utf-8")
    monkeypatch.setattr(quality_eval, "ENV_FILE", env)
    monkeypatch.setattr("app.embeddings.load_embedding_model", lambda: embedder)
    built = []
    monkeypatch.setattr("evaluation.ragas_judge.RagasJudge", lambda *args: built.append(args))

    quality_eval.load_judge(budget)

    assert built == [(KEY, embedder, budget)]
