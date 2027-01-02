"""Spec 008: score the saved answers with a judge, and write the report (plan section 2).

    python -m evaluation.quality_eval score      (from the repo root)
    python -m evaluation.quality_eval report

- score: asks the judge for every score that is still missing of the newest saved answers. First it
  says how many calls that is, and it goes on only after a `yes`. It can be stopped at any time,
  with Ctrl+C or because the quota of the day ended: the same command goes on where it was.
- report: the tables, from what is saved. It makes no call, and works with scores missing.

The steps share only files, in results/:
- <date>-quality-answers.json: what the system answered, and what the LLM read;
- <date>-quality-scores.json: what the judge said;
- <date>-quality.md: the report.
Nothing here calls Claude: the answers are already saved (AC-2.4).
"""
import argparse
import json
import os
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from time import sleep

from dotenv import get_key

from evaluation.judge import CallBudget, Judge, JudgeError, QuotaExhausted, Score, quota_day
from evaluation.quality import Job, calls_for, jobs_for, report, summarise

RESULTS_DIR = Path(__file__).parent / "results"
ENV_FILE = Path(__file__).parent.parent / ".env"
# The free limits of gemini-3.5-flash-lite, read in the AI Studio dashboard on 2027-01-02 (spec
# section 5).
PER_MINUTE, PER_DAY = 15, 500


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def gemini_key() -> str:
    """The key of the judge, from .env (AC-7.3). Only that variable: the others describe the
    development database, and nothing here may touch it."""
    key = (get_key(ENV_FILE, "GEMINI_API_KEY") or "").strip()
    if not key:
        raise SystemExit("There is no GEMINI_API_KEY in .env, so there is no judge. It is a free "
                         "key of Google AI Studio: see .env.example.")
    return key


def load_judge(budget: CallBudget) -> Judge:
    """The real judge, which sends every request through `budget`. The imports are here and not at
    the top: they take 12 to 20 seconds, and `report` and the tests need no judge."""
    key = gemini_key()
    print("Loading the judge (about 20 seconds)...", flush=True)
    from app.embeddings import load_embedding_model
    from evaluation.ragas_judge import RagasJudge
    return RagasJudge(key, load_embedding_model(), budget)


# --- The files ---

def newest_answers() -> Path:
    """The answers file with the latest date, and of that day the last one: -answers.json,
    -answers-2.json... -answers-10.json. A longer name is a later one."""
    found = sorted(RESULTS_DIR.glob("*-quality-answers*.json"),
                   key=lambda path: (path.name[:10], len(path.name), path.name))
    if not found:
        raise SystemExit(f"There are no saved answers: {RESULTS_DIR} has no "
                         "<date>-quality-answers.json.")
    return found[-1]


def load_runs(answers_path: Path) -> list[list[dict]]:
    """The saved answers, in the form that quality.py needs: one list of results for each run."""
    return json.loads(answers_path.read_text(encoding="utf-8"))["runs"]


class ScoresFile:
    """The scores of one answers file. What is in the file survives a stop; `save()` writes it.

    `entries` has one entry for each score that was tried: its value and its cost, or the error
    that made it fail. `requests` has the requests sent on each day of the quota, also those of the
    scores that failed.
    """

    def __init__(self, answers_path: Path):
        self.path = answers_path.with_name(answers_path.name.replace("-answers", "-scores"))
        self._answers = answers_path.name
        saved = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.judge: dict | None = saved.get("judge")
        self.date: str | None = saved.get("date")
        self.requests: dict[str, int] = saved.get("requests", {})
        self.entries: dict[str, dict] = saved.get("scores", {})

    def scores(self) -> dict[str, Score]:
        """The scores that have a value. One that failed is as missing as one never tried."""
        return {key: Score(**entry) for key, entry in self.entries.items() if "error" not in entry}

    def save(self) -> None:
        """Write all to a temporary file, and then give it the real name. Renaming is one single
        step for the system, so a crash leaves the old file or the new one, never half of one."""
        scores = self.scores().values()
        content = {
            "answers": self._answers,
            "judge": self.judge,
            "date": self.date,
            "requests": self.requests,
            "calls": sum(self.requests.values()),
            "input_tokens": sum(score.input_tokens for score in scores),
            "output_tokens": sum(score.output_tokens for score in scores),
            "scores": self.entries,
        }
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8", newline="\n")
        os.replace(temporary, self.path)


# --- score ---

def missing_jobs(runs: list[list[dict]], file: ScoresFile) -> list[Job]:
    """The scores that the judge still has to give: never tried, or failed."""
    done = file.scores()
    return [job for job in jobs_for(runs) if job.key not in done]


def _left(jobs: list[Job]) -> str:
    return "1 score is left" if len(jobs) == 1 else f"{len(jobs)} scores are left"


def confirmed(jobs: list[Job], judge: Judge, budget: CallBudget) -> bool:
    """Say what it will cost, and wait for a `yes` (AC-6.1)."""
    calls = sum(calls_for(job) for job in jobs)
    print(f"{len(jobs)} scores to get: {calls} calls to {judge.about['model']} and 0 calls to "
          "Claude.\n"
          "Estimated cost: 0.00 USD (the judge's free tier).\n"
          f"At {budget.per_minute} calls a minute, about {calls / budget.per_minute:.0f} minutes. "
          f"Today there is room for {budget.left_today} more calls.")
    return input("Type yes to go on: ").strip() == "yes"


def _entry(judge: Judge, job: Job) -> dict:
    """Ask for one score, as it goes into the file."""
    try:
        score = judge.score(job.metric, job.sample)
    except JudgeError as error:
        return {"error": str(error)}
    if not 0 <= score.value <= 1:   # also true for "not a number", which compares False with all
        return {"error": f"the judge gave {score.value}, which is not a score from 0 to 1"}
    return asdict(score)


def score_jobs(jobs: list[Job], file: ScoresFile, judge: Judge, budget: CallBudget) -> None:
    """Get the scores one by one, and save the file after each one. QuotaExhausted and Ctrl+C go
    through: the caller explains them."""
    earlier_days = dict(file.requests)
    try:
        for number, job in enumerate(jobs, start=1):
            budget.require(calls_for(job))   # half a score is worth nothing
            entry = file.entries[job.key] = _entry(judge, job)
            file.requests = {**earlier_days, **budget.by_day}
            file.save()
            print(f"[{number}/{len(jobs)}] {job.key}: "
                  f"{entry.get('value', 'FAILED, ' + entry.get('error', ''))}", flush=True)
    finally:
        # The score that was stopped in the middle has no value, but its requests were sent.
        file.requests = {**earlier_days, **budget.by_day}
        file.save()


def score_step(runs: list[list[dict]], file: ScoresFile) -> None:
    jobs = missing_jobs(runs, file)
    if not jobs:
        print(f"Nothing to score: {file.path.name} has every score.")
        return
    now = utc_now()
    budget = CallBudget(PER_MINUTE, PER_DAY, file.requests.get(quota_day(now), 0),
                        clock=utc_now, sleep=sleep)
    judge = load_judge(budget)
    if file.judge not in (None, judge.about):
        raise SystemExit(f"{file.path.name} has scores of another judge, or of the same one with "
                         f"other settings: {file.judge}. Two judges can't share a mean. To start "
                         "again with the new one, rename that file.")
    if not confirmed(jobs, judge, budget):
        print("Nothing was done.")
        return

    file.judge = judge.about
    file.date = file.date or now.astimezone().date().isoformat()   # the day it was started, here
    try:
        score_jobs(jobs, file, judge, budget)
        reason = "Finished."
    except QuotaExhausted as error:
        again = budget.starts_again().astimezone()   # in the time zone of this computer
        reason = (f"Stopped: {error}. The quota starts again on {again:%Y-%m-%d at %H:%M}, your "
                  "time.")
    except KeyboardInterrupt:
        reason = "Stopped with Ctrl+C."
    jobs = missing_jobs(runs, file)
    print(f"\n{reason} {_left(jobs)}." + (" The same command goes on from here." if jobs else ""))


# --- report ---

def report_step(runs: list[list[dict]], file: ScoresFile) -> None:
    path = file.path.with_name(file.path.name.replace("-scores", "")).with_suffix(".md")
    path.write_text(report(summarise(runs, file.scores())), encoding="utf-8", newline="\n")
    print(f"Saved {path}. {_left(missing_jobs(runs, file))}.")


STEPS = {"score": score_step, "report": report_step}


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m evaluation.quality_eval",
                                     description="Score the saved answers, and write the report.")
    parser.add_argument("step", choices=STEPS)
    step = parser.parse_args(arguments).step
    answers_path = newest_answers()
    STEPS[step](load_runs(answers_path), ScoresFile(answers_path))


if __name__ == "__main__":
    main()
