"""Spec 008: the quota of the judge, and the command that scores the saved answers (plan sections 2
and 5.3).

A fake judge and a fake clock, so no Docker, no key, no RAGAS and no real waiting. The tests of the
command go through main(), as a person does, with a small invented answers file.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from evaluation import quality_eval
from evaluation.judge import CallBudget, JudgeError, QuotaExhausted, RateLimited, quota_day

NOON = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)   # 04:00 in California, still 2 January


class FakeClock:
    """A clock that moves only when somebody sleeps. `sleeps` has the seconds of each wait."""

    def __init__(self, now: datetime = NOON):
        self.now = now
        self.sleeps = []

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock():
    """Supports spec 008 T4: a FakeClock that starts at NOON."""
    return FakeClock()


def budget_of(clock, per_minute=15, per_day=500, calls_today=0) -> CallBudget:
    return CallBudget(per_minute, per_day, calls_today, clock=clock, sleep=clock.sleep)


# --- The budget: the minute ---

def test_two_requests_are_four_seconds_apart(clock):
    """Spec 008 AC-6.2: 15 a minute is one every 4 seconds. The first one doesn't wait."""
    budget = budget_of(clock, per_minute=15)
    sent = []
    for _ in range(3):
        budget.request(lambda: sent.append(clock.now))

    assert [(moment - NOON).total_seconds() for moment in sent] == [0, 4, 8]


def test_the_time_of_a_slow_reply_is_part_of_the_wait(clock):
    """Spec 008 AC-6.2: the limit is between the starts of two requests. After a reply that took 3
    of the 4 seconds, only 1 is left to wait."""
    budget = budget_of(clock, per_minute=15)

    def slow_reply():
        clock.now += timedelta(seconds=3)

    budget.request(slow_reply)
    budget.request(slow_reply)

    assert clock.sleeps == [1]


def test_a_very_slow_reply_needs_no_wait(clock):
    """Spec 008 AC-6.2: if more than 4 seconds have passed, the next request goes at once."""
    budget = budget_of(clock, per_minute=15)
    budget.request(lambda: None)
    clock.now += timedelta(seconds=10)
    budget.request(lambda: None)

    assert clock.sleeps == []


def test_a_request_gives_back_its_reply(clock):
    """Spec 008 AC-6.2: the budget only counts and waits. The reply passes through it unchanged."""
    assert budget_of(clock).request(lambda: "the reply") == "the reply"


# --- The budget: the day ---

@pytest.mark.parametrize("utc, day", [
    ("2027-01-02T07:59:59+00:00", "2027-01-01"),   # 23:59:59 in California
    ("2027-01-02T08:00:00+00:00", "2027-01-02"),   # midnight there, 09:00 in Madrid
    ("2027-07-02T07:00:00+00:00", "2027-07-02"),   # in summer, midnight is an hour earlier in UTC
])
def test_the_day_of_the_quota_is_the_day_in_california(utc, day):
    """Spec 008 AC-6.2: Google starts the daily count at midnight Pacific time."""
    assert quota_day(datetime.fromisoformat(utc)) == day


def test_the_calls_of_an_earlier_start_count(clock):
    """Spec 008 AC-6.2: 498 of 500 were made before, so there is room for 2 more and not for 3."""
    budget = budget_of(clock, per_day=500, calls_today=498)

    budget.require(2)
    with pytest.raises(QuotaExhausted):
        budget.require(3)
    assert budget.left_today == 2


def test_a_count_over_the_limit_leaves_nothing(clock):
    """Spec 008 AC-6.2: if the limit is lowered after the calls were made, 0 are left, and not a
    negative number."""
    assert budget_of(clock, per_day=500, calls_today=600).left_today == 0


def test_no_request_is_sent_over_the_limit_of_the_day(clock):
    """Spec 008 AC-6.2: the budget refuses the request itself, and nothing goes to the service."""
    budget = budget_of(clock, per_day=2)
    sent = []
    budget.request(lambda: sent.append(1))
    budget.request(lambda: sent.append(2))

    with pytest.raises(QuotaExhausted):
        budget.request(lambda: sent.append(3))
    assert sent == [1, 2]


def test_a_new_day_in_california_starts_a_new_count():
    """Spec 008 AC-6.2: the script was running at midnight. The full count of the old day stays as
    it was, and the new day starts from 0."""
    clock = FakeClock(datetime(2027, 1, 3, 7, 59, 58, tzinfo=timezone.utc))
    budget = budget_of(clock, per_day=500, calls_today=499)
    budget.request(lambda: None)
    assert budget.left_today == 0

    clock.now += timedelta(seconds=2)
    budget.request(lambda: None)

    assert budget.by_day == {"2027-01-02": 500, "2027-01-03": 1}
    assert budget.left_today == 499


def test_the_wait_can_end_in_a_new_day():
    """Spec 008 AC-6.2: a request belongs to the day in which it is sent, after the wait, and not
    to the day in which the wait started."""
    clock = FakeClock(datetime(2027, 1, 3, 7, 59, 58, tzinfo=timezone.utc))
    budget = budget_of(clock, per_minute=15)
    budget.request(lambda: None)
    budget.request(lambda: None)   # waits 4 seconds, until 08:00:02

    assert budget.by_day == {"2027-01-02": 1, "2027-01-03": 1}


@pytest.mark.parametrize("now, again", [
    ("2027-01-02T12:00:00+00:00", "2027-01-03T08:00:00+00:00"),
    ("2027-01-02T07:00:00+00:00", "2027-01-02T08:00:00+00:00"),
    ("2027-03-14T09:00:00+00:00", "2027-03-15T07:00:00+00:00"),   # a day of 23 hours there
])
def test_when_the_quota_starts_again(now, again):
    """Spec 008 AC-6.2: the next midnight in California, also on the day the clocks change."""
    budget = budget_of(FakeClock(datetime.fromisoformat(now)))
    assert budget.starts_again() == datetime.fromisoformat(again)


# --- The budget: a request that fails ---

def refuse():
    """A reply 429 from the service."""
    raise RateLimited("429")


def test_a_failed_request_counts(clock):
    """Spec 008 AC-6.2: Google counts it, so we do too. Its error passes through."""
    budget = budget_of(clock)

    def cut_reply():
        raise JudgeError("a cut reply")

    with pytest.raises(JudgeError, match="a cut reply"):
        budget.request(cut_reply)
    assert budget.by_day == {"2027-01-02": 1}


def test_after_one_429_it_waits_and_tries_again(clock):
    """Spec 008 AC-6.2: the first 429 can be the limit of the minute, so 60 seconds are enough.
    Both requests count."""
    budget = budget_of(clock)
    replies = [refuse, lambda: "the reply"]

    assert budget.request(lambda: replies.pop(0)()) == "the reply"
    assert clock.sleeps == [60]
    assert budget.by_day == {"2027-01-02": 2}


def test_the_second_429_stops(clock):
    """Spec 008 AC-6.2: after a minute of waiting it can only be the limit of the day. There is no
    third try."""
    budget = budget_of(clock)
    sent = []

    def refused():
        sent.append(clock.now)
        refuse()

    with pytest.raises(QuotaExhausted, match="429"):
        budget.request(refused)
    assert len(sent) == 2
    assert clock.sleeps == [60]


def test_the_second_try_also_needs_room_in_the_day(clock):
    """Spec 008 AC-6.2: the 429 came in the last request of the day, so there is no second one."""
    budget = budget_of(clock, per_day=1)

    with pytest.raises(QuotaExhausted):
        budget.request(refuse)
    assert budget.by_day == {"2027-01-02": 1}


# --- The command ---

# One question, as `ask` will save it. It gives 8 scores: 5 for /ask, which need 2, 1, 2, 1 and 2
# calls, and 3 for the agent, which need 2, 1 and 2. In total, 13 calls.
ANSWER = {
    "error": None,
    "answered": True,
    "statements": [{"text": "They lay one or two eggs.", "citations": ["c2"]}],
    "read": [{"kind": "fragment", "text": "The nest is in a tree."},
             {"kind": "fragment", "text": "They lay one or two eggs."}],
}
RUNS = [[{"question_id": "q08", "kind": "old", "question": "How many eggs do they lay?",
          "expected_answer": "One or two.", "ask": ANSWER, "agent": ANSWER}]]
KEYS = ["ask/q08/all/context_precision", "ask/q08/all/context_recall", "ask/q08/1/answer_accuracy",
        "ask/q08/1/answer_relevancy", "ask/q08/1/faithfulness", "agent/q08/1/answer_accuracy",
        "agent/q08/1/context_recall", "agent/q08/1/faithfulness"]


class Command:
    """The command as a person uses it, in a folder of its own. `start()` is one start of the
    script: nothing stays in memory between two of them, only the files."""

    def __init__(self, folder: Path, judge, clock: FakeClock, monkeypatch, capsys):
        self.folder, self.judge, self.clock = folder, judge, clock
        self._capsys = capsys
        self.typed = "yes"
        self.questions = []   # the confirmations it asked for
        monkeypatch.setattr(quality_eval, "RESULTS_DIR", folder)
        monkeypatch.setattr(quality_eval, "utc_now", clock)
        monkeypatch.setattr(quality_eval, "sleep", clock.sleep)
        monkeypatch.setattr(quality_eval, "load_judge", self._load_judge)
        monkeypatch.setattr("builtins.input", self._input)
        self.save_answers("2027-01-02-quality-answers.json")

    def save_answers(self, name: str, runs=RUNS) -> None:
        (self.folder / name).write_text(json.dumps({"runs": runs}), encoding="utf-8")

    def _load_judge(self, budget):
        self.judge.budget = budget
        return self.judge

    def _input(self, text: str) -> str:
        self.questions.append(text)
        return self.typed

    def start(self, step: str = "score") -> str:
        """Run a step. It returns what was printed, and `judge.calls` starts again from empty."""
        self.judge.calls.clear()
        quality_eval.main([step])
        return self._capsys.readouterr().out

    @property
    def scores_path(self) -> Path:
        return self.folder / "2027-01-02-quality-scores.json"

    @property
    def saved(self) -> dict:
        """The scores file."""
        return json.loads(self.scores_path.read_text(encoding="utf-8"))

    @property
    def done(self) -> list[str]:
        """The keys that have a value in the scores file."""
        return [key for key, score in self.saved["scores"].items() if "value" in score]


@pytest.fixture
def run(tmp_path, fake_judge, clock, monkeypatch, capsys):
    """Supports spec 008 T4: a Command with one saved question."""
    return Command(tmp_path, fake_judge, clock, monkeypatch, capsys)


# --- score: the confirmation ---

@pytest.mark.parametrize("typed", ["", "no", "y", "yes please"])
def test_without_yes_there_is_no_call(run, typed):
    """Spec 008 AC-6.1: only `yes` starts it. Nothing is judged and no file is written."""
    run.typed = typed
    run.start()

    assert run.judge.calls == []
    assert not run.scores_path.exists()


def test_it_says_the_calls_and_the_cost_before_asking(run):
    """Spec 008 AC-6.1: the calls to the judge (13 calls for 8 scores), those to Claude, and the
    cost. It asks once, and not before each score."""
    run.typed = "no"
    printed = run.start()

    assert "8 scores" in printed
    assert "13 calls to fake-judge" in printed
    assert "0 calls to Claude" in printed
    assert "0.00 USD" in printed
    assert len(run.questions) == 1


def test_yes_scores_everything(run):
    """Spec 008 AC-6.1: with `yes`, the 8 scores are made and saved."""
    run.start()

    assert len(run.judge.calls) == 8
    assert run.done == KEYS


def test_judging_calls_no_claude(tmp_path):
    """Spec 008 AC-2.4: asking and judging are separate. In a new Python where Claude's library and
    the app can't be imported, `score` and `report` work the same."""
    (tmp_path / "2027-01-02-quality-answers.json").write_text(json.dumps({"runs": RUNS}),
                                                              encoding="utf-8")
    script = """
import sys
for name in ("anthropic", "langchain_anthropic", "app", "evaluation.agent_eval"):
    sys.modules[name] = None   # importing it is now an error
from pathlib import Path
from evaluation import quality_eval
from evaluation.judge import Score

class OneJudge:
    about = {"model": "one"}
    def score(self, metric, sample):
        return Score(value=1.0, calls=1, input_tokens=1, output_tokens=1)

quality_eval.RESULTS_DIR = Path(sys.argv[1])
quality_eval.load_judge = lambda budget: OneJudge()
quality_eval.main(["score"])
quality_eval.main(["report"])
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], input="yes\n",
                            capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "2027-01-02-quality.md").exists()


# --- score: stop and continue ---

def test_the_quota_ends_and_the_next_day_makes_only_the_rest(run, monkeypatch):
    """Spec 008 AC-6.2: with 6 calls a day, the first day makes 4 scores (2 + 1 + 2 + 1 calls). The
    next day goes on with the fifth one, and no score is asked for twice."""
    monkeypatch.setattr(quality_eval, "PER_DAY", 6)
    run.start()
    assert run.done == KEYS[:4]

    run.clock.now += timedelta(days=1)
    run.start()

    assert run.done == KEYS[:7]   # 2 + 2 + 1 calls; the last score needs 2 and only 1 is left
    assert len(run.judge.calls) == 3
    assert run.saved["requests"] == {"2027-01-02": 6, "2027-01-03": 5}


def test_a_score_that_does_not_fit_in_the_day_does_not_start(run, monkeypatch):
    """Spec 008 AC-6.2: with 4 calls a day, after 2 + 1 only one is left, and the third score needs
    2. Half a score is worth nothing, so that call is not spent."""
    monkeypatch.setattr(quality_eval, "PER_DAY", 4)
    run.start()

    assert len(run.judge.calls) == 2
    assert run.saved["requests"] == {"2027-01-02": 3}


def test_a_new_start_on_the_same_day_goes_on_counting(run, monkeypatch):
    """Spec 008 AC-6.2: closing the script gives no new quota. The count is in the file."""
    monkeypatch.setattr(quality_eval, "PER_DAY", 6)
    run.start()
    run.start()

    assert run.judge.calls == []
    assert run.saved["requests"] == {"2027-01-02": 6}


def test_after_midnight_in_madrid_it_is_still_the_same_quota(run, monkeypatch):
    """Spec 008 AC-6.2: at 05:00 UTC of 3 January it is still 2 January in California, so the
    second start goes on with the count of that day."""
    monkeypatch.setattr(quality_eval, "PER_DAY", 6)
    run.start()
    run.clock.now = datetime(2027, 1, 3, 5, tzinfo=timezone.utc)
    run.start()

    assert run.judge.calls == []
    assert run.saved["requests"] == {"2027-01-02": 6}


def test_the_message_when_the_quota_ends(run, monkeypatch):
    """Spec 008 AC-6.2: how many scores are left, and when the quota starts again, in the time of
    the person's computer (09:00 in Madrid)."""
    monkeypatch.setattr(quality_eval, "PER_DAY", 6)
    printed = run.start()

    again = datetime(2027, 1, 3, 8, tzinfo=timezone.utc).astimezone()
    assert "4 scores are left" in printed
    assert f"{again:%Y-%m-%d at %H:%M}" in printed


def test_google_says_that_the_quota_ended(run):
    """Spec 008 AC-6.2: our count can be wrong, for example after a test by hand. Then the judge
    raises QuotaExhausted: the script stops there, and that score is not marked as failed."""
    run.judge.errors = {3: QuotaExhausted("429 twice")}
    printed = run.start()

    assert len(run.judge.calls) == 3
    assert list(run.saved["scores"]) == KEYS[:2]
    assert "429 twice" in printed
    assert "6 scores are left" in printed


def test_ctrl_c_loses_nothing(run):
    """Spec 008 AC-6.2: Ctrl+C in the middle of the third score. The first two are saved, and also
    the requests of the third one, because Google counted them. The next start goes on."""
    run.judge.errors = {3: KeyboardInterrupt()}
    printed = run.start()
    assert run.done == KEYS[:2]
    assert run.saved["requests"] == {"2027-01-02": 2 + 1 + 2}
    assert "6 scores are left" in printed

    run.judge.errors = {}
    run.start()
    assert len(run.judge.calls) == 6
    assert run.done == KEYS


def test_an_unknown_error_is_shown_and_loses_nothing(run):
    """Spec 008 AC-6.2: an error that nobody expected is a bug, so it isn't hidden as a missing
    score. What was paid before is saved."""
    run.judge.errors = {3: ZeroDivisionError("a bug")}
    with pytest.raises(ZeroDivisionError):
        run.start()

    assert list(run.saved["scores"]) == KEYS[:2]
    assert run.saved["requests"] == {"2027-01-02": 5}


def test_each_score_is_saved_before_the_next_one(run):
    """Spec 008 AC-6.2: if the computer is switched off there is no time to save, so the file must
    always be up to date."""
    in_file = []
    score = run.judge.score

    def look_and_score(metric, sample):
        in_file.append(len(run.done) if run.scores_path.exists() else 0)
        return score(metric, sample)

    run.judge.score = look_and_score
    run.start()

    assert in_file == [0, 1, 2, 3, 4, 5, 6, 7]


def test_a_crash_while_saving_keeps_the_old_file(run, monkeypatch):
    """Spec 008 AC-6.2: the computer stops when half of the file is written. The scores file is
    still the one from before, complete, because the new one is written with another name."""
    run.judge.errors = {3: KeyboardInterrupt()}
    run.start()
    before = run.saved

    def half(path, text, **kwargs):
        with open(path, "w", encoding="utf-8") as file:
            file.write(text[:len(text) // 2])
        raise OSError("the disk is full")

    run.judge.errors = {}
    monkeypatch.setattr(Path, "write_text", half)
    with pytest.raises(OSError):
        run.start()

    assert run.saved == before


def test_nothing_left_asks_nothing(run):
    """Spec 008 AC-6.2: when every score is saved, a new start asks for no confirmation."""
    run.start()
    run.questions.clear()
    printed = run.start()

    assert run.questions == []
    assert run.judge.calls == []
    assert "Nothing to score" in printed


def test_a_zero_is_a_score(run):
    """Spec 008 AC-6.2: 0 is a value, not a missing one, so it is not asked for again."""
    run.judge.value = 0.0
    run.start()
    run.start()

    assert run.judge.calls == []


# --- score: a score that fails ---

def test_a_failed_score_is_missing_and_tried_again(run):
    """Spec 008 AC-6.3: the third score fails. The others go on, the file says why it is missing,
    and the next start asks only for that one."""
    run.judge.errors = {3: JudgeError("a cut reply")}
    printed = run.start()
    assert len(run.judge.calls) == 8
    assert run.saved["scores"][KEYS[2]] == {"error": "a cut reply"}
    assert "1 score is left" in printed

    run.judge.errors = {}
    run.start()
    assert len(run.judge.calls) == 1
    assert sorted(run.done) == sorted(KEYS)


@pytest.mark.parametrize("value", [float("nan"), -0.25, 1.5])
def test_a_value_that_is_not_a_score_is_missing(run, value):
    """Spec 008 AC-6.3: "not a number" is not a score, and nothing under 0 or over 1 is either.
    Saved as a value, it would spoil the mean."""
    run.judge.value = value
    run.start()

    assert run.done == []
    assert len(run.saved["scores"]) == 8


# --- score: the file ---

def test_the_fields_of_the_scores_file(run):
    """Spec 008 AC-6.4: who judged, when, and what it cost. `judge` is all that the judge says
    about itself: the real one adds there its RAGAS version and the settings of each metric."""
    run.judge.about = {"model": "fake-judge", "ragas": "0.0", "settings": {"strictness": 1}}
    run.start()
    saved = run.saved

    assert saved["answers"] == "2027-01-02-quality-answers.json"
    assert saved["judge"] == run.judge.about
    assert saved["date"] == "2027-01-02"
    assert saved["requests"] == {"2027-01-02": 13}
    assert (saved["calls"], saved["input_tokens"], saved["output_tokens"]) == (13, 800, 80)
    assert saved["scores"]["ask/q08/1/faithfulness"] == {
        "value": 1.0, "calls": 2, "input_tokens": 100, "output_tokens": 10}


def test_the_totals_include_the_earlier_days(run, monkeypatch):
    """Spec 008 AC-6.4: the calls and tokens are those of all the days, and the date is the day of
    the first score."""
    monkeypatch.setattr(quality_eval, "PER_DAY", 6)
    for _ in range(3):
        run.start()
        run.clock.now += timedelta(days=1)

    assert run.saved["date"] == "2027-01-02"
    assert (run.saved["calls"], run.saved["input_tokens"]) == (13, 800)


def test_two_judges_are_not_mixed(run):
    """Spec 008 AC-6.4: a file has one judge. To go on with another one would give a mean that
    belongs to nobody, so the script refuses, and the file doesn't change."""
    run.judge.errors = {3: KeyboardInterrupt()}
    run.start()
    before = run.saved

    run.judge.about = {"model": "another-judge"}
    with pytest.raises(SystemExit, match="fake-judge"):
        run.start()
    assert run.judge.calls == []
    assert run.saved == before


def test_the_newest_answers_are_scored(run):
    """Spec 008 AC-2.4: the date in the name decides, and then the number of the run on that day,
    where 10 comes after 2. Each answers file has its own scores file and its own report."""
    for name in ("2027-01-01-quality-answers-100.json", "2027-01-03-quality-answers.json",
                 "2027-01-03-quality-answers-2.json", "2027-01-03-quality-answers-10.json"):
        run.save_answers(name)
    run.start()
    run.start("report")

    assert [path.name for path in run.folder.glob("*-scores*")] == [
        "2027-01-03-quality-scores-10.json"]
    assert [path.name for path in run.folder.glob("*.md")] == ["2027-01-03-quality-10.md"]


@pytest.mark.parametrize("step", ["score", "report"])
def test_without_answers_it_says_so(run, step):
    """Spec 008 AC-2.4: both steps need saved answers. A message, not a traceback."""
    (run.folder / "2027-01-02-quality-answers.json").unlink()
    with pytest.raises(SystemExit, match="no saved answers"):
        run.start(step)


# --- report ---

def test_the_report_makes_no_call(run):
    """Spec 008 AC-6.3: the report reads the saved scores. It asks for no confirmation and calls
    no judge."""
    run.judge.value = 0.5
    run.start()
    run.questions.clear()
    run.start("report")

    text = (run.folder / "2027-01-02-quality.md").read_text(encoding="utf-8")
    assert "| Faithfulness | `/ask` | 0.50 |" in text
    assert "Not finished" not in text
    assert run.judge.calls == []
    assert run.questions == []


def test_the_report_with_scores_missing(run):
    """Spec 008 AC-6.3: in the middle of the scoring, with one failed and five not asked for yet.
    The report says that 6 are missing."""
    run.judge.errors = {2: JudgeError("a cut reply"), 4: KeyboardInterrupt()}
    run.start()
    printed = run.start("report")

    text = (run.folder / "2027-01-02-quality.md").read_text(encoding="utf-8")
    assert "Missing scores: 6" in text
    assert "6 scores are left" in printed


def test_the_report_before_any_score(run):
    """Spec 008 AC-6.3: with no scores file yet, all 8 are missing and the report is still made."""
    run.start("report")

    assert "Missing scores: 8" in (run.folder / "2027-01-02-quality.md").read_text(
        encoding="utf-8")
    assert not run.scores_path.exists()


# --- The real judge, seen from here ---

def test_the_script_starts_without_ragas():
    """Spec 008 AC-7.4: only load_judge() needs RAGAS, its client and the embedding model. The other
    steps and the tests work without them, and `report` doesn't wait for their slow import."""
    script = """
import sys
sys.modules.update(dict.fromkeys(["ragas", "openai", "sentence_transformers"]))  # can't be imported
import evaluation.quality_eval
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          cwd=Path(quality_eval.__file__).parent.parent, timeout=60)
    assert done.returncode == 0, done.stderr


def test_the_key_comes_only_from_the_env_file(tmp_path, monkeypatch):
    """Spec 008 AC-7.3: GEMINI_API_KEY of .env, and not one that the terminal may have. The other
    variables of .env, which describe the development database, are not loaded."""
    env = tmp_path / ".env"
    env.write_text("POSTGRES_DB=development\nGEMINI_API_KEY=' invented '\n", encoding="utf-8")
    monkeypatch.setattr(quality_eval, "ENV_FILE", env)
    monkeypatch.setenv("GEMINI_API_KEY", "from the terminal")
    monkeypatch.delenv("POSTGRES_DB", raising=False)

    assert quality_eval.gemini_key() == "invented"
    assert "POSTGRES_DB" not in os.environ


@pytest.mark.parametrize("content", [None, "", "GEMINI_API_KEY=\n", "GEMINI_API_KEY=  \n"],
                         ids=["no file", "no variable", "empty", "only spaces"])
def test_without_a_key_it_says_so(tmp_path, monkeypatch, content):
    """Spec 008 AC-7.3: the message names the variable, and comes before the slow import of RAGAS,
    so it works without RAGAS too."""
    env = tmp_path / ".env"
    if content is not None:
        env.write_text(content, encoding="utf-8")
    monkeypatch.setattr(quality_eval, "ENV_FILE", env)
    monkeypatch.setitem(sys.modules, "evaluation.ragas_judge", None)   # importing it would fail

    with pytest.raises(SystemExit, match="GEMINI_API_KEY"):
        quality_eval.load_judge(budget=None)
