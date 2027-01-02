# 008 — Tasks

- **Status:** Approved 2027-01-02, with the plan's P1-P4
- **Spec:** `specs/008-evaluation/spec.md` · **Plan:** `specs/008-evaluation/plan.md`
- **Issue:** #16 · **Branch:** `008-evaluation` (the pull request says `Closes #16`)
- **Last updated:** 2027-01-02

> Rules (constitution sections 3 and 4): one commit per task, test first (red → green) where the task changes behaviour, every test has a docstring `Spec 008 AC-x.y: ...`, and each task names the criteria (AC) it closes.
> Tests run from the repo root with Docker on: `python -m pytest -v`. The existing tests must pass **unchanged** after every task.
> Runs with a real LLM are made by hand, after saying the number of calls and the cost and getting a yes. Their results go into spec section 5.
> Nothing in `app/` changes and there is no migration.

**The order goes from the bottom up.** T1 is the whole path in very small: one answer, a fake judge, one number. Each later task puts a real piece in a place that already exists. RAGAS arrives in T5, when it is clear what it has to return and who uses it.

**Format of each task:** Teaches · Who uses it · Closes · Files · Steps (tests first) · Done when · Commit. "(part)" means another task closes the rest; "Coverage" at the end shows where.

**The cut.** IF time is short, THEN score only faithfulness and the two search metrics, for `/ask` (240 calls, spec R6). It is one setting in `score`, not a change of code. The check of the judge is not cut.

---

## Block A: the whole path, with a fake judge

### T1. The smallest version: one answer, one score, one line
- **Teaches:** what an LLM judge is, seen from outside: texts go in, a number from 0 to 1 comes out.
- **Who uses it:** everything else. `Sample` is what T6 sends to RAGAS, `Score` is what T3 adds up.
- **Closes:** AC-7.4 (part).
- **Files:** `evaluation/judge.py`, `evaluation/quality.py`, `tests/test_quality.py`.
- **Steps:**
  - Test first: one saved answer and a `FakeJudge` that gives 0.5 produce a report with the line "Faithfulness 0.50".
  - `Metric`, `Sample`, `Score`, `Judge` and `FakeJudge` (the last one in `conftest.py`).
  - The simplest `jobs_for()` and `summarise()` that pass: one metric, no special cases.
- **Done when:** the test passes without Docker, without a key and without RAGAS.
- **Commit:** `feat(evaluation): judge port and the smallest quality report`
- **Done 2027-01-02:** 3 tests in `tests/test_quality.py`, without Docker, a key or RAGAS; full suite 705 passed, 15 deselected. Three wrong versions (the last score instead of the mean, a fragment lost, only the first statement) each fail a test. `Metric` has only faithfulness for now: T2 adds the other four. `Sample` is in `judge.py`, not in `quality.py`, because the port uses it and a file can't import the one that imports it.

### T2. Which answer gets which score
- **Teaches:** why the special cases decide if a mean is honest. A system that says "I don't know" more often must not get a better number.
- **Who uses it:** T4 sends the jobs to the judge; T9 uses them for the real run.
- **Closes:** AC-3.1, AC-3.2, AC-3.3, AC-4.1, AC-4.2, AC-4.3, AC-4.5, AC-4.6; AC-4.4 (part).
- **Files:** `evaluation/quality.py`, `tests/test_quality.py`.
- **Steps:**
  - Tests first, one for each row of the table in AC-3.1 and each rule of R4. Also: the number of calls for the real question files is 120 + 300 + 390 + 24, as in the spec.
  - The test that matters most: two sets of answers that differ only in one wrong answer against one "I don't know" get the same answer accuracy.
  - Different fragments between runs of `/ask` raise an error.
- **Done when:** the tests pass.
- **Commit:** `feat(evaluation): which metric each answer gets`
- **Done 2027-01-02:** 73 tests in `tests/test_quality.py`, without Docker, a key or RAGAS; full suite 775 passed, 15 deselected. 21 wrong versions of the code each fail a test. `jobs_for()` gives what the judge has to score, `zeros_for()` the scores that are 0 without a call, and `refusals_for()` the unanswerable questions, right or wrong; a failed run there is not right. `calls_for()` gives the calls of a job, 834 for the real questions: T4 needs it for the confirmation and the quota. The 3 tests of T1 changed, because one answer now gives several jobs. **Decision:** a run that failed before it read any fragment has no search score, because no search was measured (exception in AC-4.6), and T3 has to list the failed runs. `summarise()` still mixes `/ask` and the agent in one mean: T3 separates them.

### T3. Three runs, the range and the targets
- **Teaches:** how to report a number that changes by chance, and why a missing value is not a zero and not a detail.
- **Who uses it:** the person who reads the report, and the README in spec 010.
- **Closes:** AC-2.5, AC-5.1 (part: the comparison), AC-5.4 (part: the list), AC-6.3 (part: the report), AC-7.7 (part: the table).
- **Files:** `evaluation/quality.py`, `tests/test_quality.py`.
- **Steps:**
  - Tests first: mean, lowest and highest of 3 runs; a question that crosses 0.75 between runs is listed; with one missing score the target is `unknown`, never `met`; the number of questions answered is always next to faithfulness; every failed run is listed with its question and its error (AC-4.5).
  - The Markdown report: the table for the README, then the answers that a person has to read (AC-5.4).
- **Done when:** the tests pass and the report of invented scores reads well.
- **Commit:** `feat(evaluation): runs, range and targets in the report`
- **Done 2027-01-02:** 98 tests in `tests/test_quality.py`, still without Docker, a key or RAGAS; full suite 800 passed, 15 deselected. 27 wrong versions of the code each fail a test. `summarise(runs, scores)` now needs the answers too, because only they say which scores should exist; the scores that are 0 are added there, so `scores` holds only what the judge gave, and `None` or no key is a missing one. `/ask` and the agent are apart. The mean is that of the runs, so each run counts the same. Numbers are shown rounded down, so 0.696 can't look like a target of 0.70 that was met. The search of `/ask` has no range, because it is judged once. Failed runs have their own list and are not among the answers to read. The README lines about the judge and about where the errors come from wait for T8 and T9.

### T4. The command: confirm, save, wait, continue
- **Teaches:** how to work with a service that has quotas: count, wait, stop cleanly, and start again without repeating work.
- **Who uses it:** the real judge of T6 asks the budget before each request.
- **Closes:** AC-2.4, AC-6.1, AC-6.2, AC-6.3, AC-6.4 (part).
- **Files:** `evaluation/judge.py` (`CallBudget`), `evaluation/quality_eval.py`, `tests/test_quality_eval.py`.
- **Steps:**
  - Tests first, with a fake clock: the time between two calls; the new day in California; a job that doesn't fit in what is left of the day doesn't start; the second 429 stops.
  - Tests first, with the fake judge: without `yes` there is no call; the quota ends in the middle and the next start makes only the scores that are left; a failed score is tried again.
  - `score` and `report`. The file is written to a temporary name and renamed.
- **Done when:** the tests pass, and a run with the fake judge over a small answers file can be stopped with Ctrl+C and continued.
- **Commit:** `feat(evaluation): resumable scoring inside a daily quota`
- **Done 2027-01-02:** 51 tests in `tests/test_quality_eval.py`, without Docker, a key or RAGAS; full suite 851 passed, 15 deselected. 59 wrong versions of the code each fail a test. A run with a slow fake judge in a real console got a Ctrl+C after 12 of 38 scores; the second start made the other 26, and the 62 calls are exactly those of the 38 scores. The judge sends each request through `CallBudget.request()`, which waits, counts and does the second try after a 429 (`RateLimited`, a third error that only the budget sees). The port has a new field, `about`: the judge says who it is, and T6 adds there the RAGAS version and the settings (AC-6.4). `score` refuses to mix two judges in one file. A failed score is saved with its error. Until T6, `score` stops with a message, because `load_judge()` has no real judge to load. For T7: the answers file is `<date>-quality-answers.json` (then `-answers-2`), with the runs in `runs`. For T8: `check` and `score` share the daily quota, but each file counts only its own requests.

---

## Block B: the real pieces

### T5. Constitution v4.9.0, ADR 0008 note, RAGAS installed
- **Teaches:** how to read a library before trusting it.
- **Who uses it:** T6.
- **Closes:** AC-1.1, AC-7.5, AC-7.6; AC-7.3 (part: `.env.example`).
- **Needs first:** the `gemini-3.5-flash-lite` limits from the AI Studio dashboard, and `GEMINI_API_KEY` in `.env`.
- **Files:** `specs/constitution.md`, `docs/decisions/0008-llm-provider.md`, `requirements-eval.txt`, `.env.example`, `specs/008-evaluation/plan.md` and `spec.md`, the cheat sheet.
- **Steps:**
  - Constitution v4.9.0 (MINOR): the judge row (model and RAGAS version) and the sentence of section 5 about the evaluation. ADR 0008: a dated note with the model and its reason, and e5 instead of MiniLM.
  - Limits in spec section 5, with their date. IF the daily limit is under 300, THEN stop: Marco decides (AC-1.1).
  - `pip install -r requirements-eval.txt`; `pip check`; `pip freeze` before and after: 29 new packages, only `jiter` moved, torch is still the CPU build.
  - Answer the **[check in T5]** points of plan section 5.2. First against a server on this machine; then about **10 calls to Gemini** with invented texts.
- **Done when:** the full suite passes with the new packages, and the plan has no open fact left.
- **Commits:** `docs(constitution): v4.9.0, the RAGAS judge`, then `build(deps): requirements-eval.txt with ragas`.
- **Done 2027-01-02:** limits of 15 requests a minute, 250,000 tokens a minute and 500 requests a day, the same as the code had since T4. 29 new packages, only `jiter` moved (0.21.0 to 0.18.0), `pip check` clean, torch still 2.15.0 for the CPU. `openai` 3.77.0 is pinned too, because the adapter of T6 imports it and RAGAS only asks for a minimum. Full suite with the new packages: 851 passed, 15 deselected. The five real metrics ran against a server on this machine and then with 10 calls to Gemini (0 USD): plan section 5.2, "What T5 found". All the schemas are accepted, the temperature is ignored (spec G4 corrected), and RAGAS does give 1.0 when one of the two ratings is missing. In the invented answer with one wrong number, faithfulness was 0.50 and answer accuracy 0.50, as it should be. Not measured: a real 429, and thinking tokens above the `minimal` level.

### T6. The real judge
- **Teaches:** the Adapter pattern, and what each metric really asks the LLM.
- **Who uses it:** `quality_eval.py`, in the place of `FakeJudge`. Nothing else changes.
- **Closes:** AC-3.4, AC-6.4, AC-7.2, AC-7.3, AC-7.4.
- **Files:** `evaluation/ragas_judge.py`, `tests/test_ragas_judge.py`, `conftest.py` (`FakeGemini`).
- **Steps:**
  - Tests first, with the real RAGAS metrics against `FakeGemini`: each of the five gives the expected number and the expected count of calls; the texts sent are those of the `Sample`.
  - Tests of the errors: one of the two accuracy ratings fails; a cut reply; a rating of 3; a 429. Each one ends in `JudgeError` or `QuotaExhausted`, never in a number.
  - Tests: the statistics are off before the import; the key is in no message and no file.
  - By hand: the five metrics on one real answer, about **11 calls**. Read the judge's reasons.
- **Done when:** the tests pass with RAGAS and are skipped without it, and the five real numbers make sense to a reader.
- **Commit:** `feat(evaluation): RAGAS judge with Gemini`
- **Done 2027-01-02:** 68 tests in `tests/test_ragas_judge.py` and 6 more in `tests/test_quality_eval.py`; full suite 925 passed, 15 deselected. With RAGAS and `openai` blocked, the judge's file is skipped with its reason and the other tests of the evaluation pass. 76 wrong versions of the code each fail a test. Every reply is checked, and the first error stops the score. **Added to the plan:** a statement without a verdict is a failed score; a 400 stops the script, because that is Google's answer to a wrong key; Ctrl+C stops at once. By hand, the five metrics on the `/ask` answer to q04 (faithfulness 1.00, answer accuracy 0.75, answer relevancy 0.99, context recall 1.00, context precision 1.00), with 16 calls instead of 11: 3 got a 503, one reply was lost by a mistake in the script of the sample, and one tested a wrong key. The replies are in `evaluation/results/2027-01-02-judge-sample.md`. The judge was too kind there: a person marked the same mistake as wrong. **To decide before T8:** if the budget should send a request again after a 503.

### T7. Ask three times and keep what the LLM read
- **Teaches:** why an evaluation has to save its inputs and not only its results.
- **Who uses it:** `jobs_for()` of T2 reads this file.
- **Closes:** AC-2.1, AC-2.2, AC-2.3, AC-4.4, AC-7.1.
- **Files:** `evaluation/agent_eval.py`, `evaluation/quality_eval.py` (`ask`), `tests/test_agent_eval.py`, `tests/test_quality_eval.py`.
- **Steps:**
  - Tests first, with fake LLMs and the test database: `read` has every fragment of `/ask` in order, through the real `build_messages()`; for the agent, today's date, each fragment once, and the metadata results; a question without any search has only the date.
  - Test: 3 runs of more than 100 questions in total give no 429.
  - The existing `agent_eval` command works as before.
- **Done when:** the tests pass. No real run yet: that is T9.
- **Commit:** `feat(evaluation): three runs that keep what the LLM read`

---

## Block C: the judge is judged, then the system

### T8. Check the judge
- **Teaches:** that a judge needs its own test, and why agreement alone is not enough: a judge that always says "right" agrees with 40 of 49.
- **Who uses it:** `score` doesn't start without it.
- **Closes:** AC-1.2 to AC-1.6.
- **Files:** `evaluation/verdicts.json`, `evaluation/quality_eval.py` (`check`), `tests/test_quality_eval.py`, `specs/008-evaluation/spec.md` section 5.
- **Steps:**
  - Tests first: both parts of the gate; the judge that always says "right" fails; `score` refuses without a passed check, with a check of another model, and accepts a recorded reason.
  - `verdicts.json`: the 49 verdicts, copied from the tables of specs 006 and 007 and counted by a test (40 and 9; 16 and 3). A person writes the 5 altered answers.
  - By hand: `check`, **156 calls**, 0 USD. Read the disagreements.
- **Done when:** section 5 has the table, and the gate passes or Marco has recorded a decision.
- **Commits:** `feat(evaluation): check the judge against accepted verdicts`, then `docs(spec): results of the judge's check`.

### T9. The full run
- **Teaches:** reading an evaluation: which number points to the transcript, the search, the LLM or the judge.
- **Who uses it:** the README, and any later change of the prompt or the model.
- **Closes:** AC-3.5, AC-5.1 to AC-5.4.
- **Files:** `evaluation/questions.json`, `evaluation/agent_questions.json`, `evaluation/results/`, `specs/008-evaluation/spec.md` section 5.
- **Steps:**
  - Review the expected answers and move out the notes for a human reader (a06). Nothing about what is right changes.
  - `ask`: about **300 calls to Claude, 0.14 USD**, some 10 minutes.
  - `score`: **834 calls to Gemini, 0 USD**, over 2 quota days. The day starts at 9:00 in Madrid.
  - A person reads the answers that the report lists and writes the cause of each one.
  - Results, targets met and missed, and decisions in spec section 5.
- **Done when:** no score is missing, and every listed answer has a cause.
- **Commits:** `docs(evaluation): expected answers a program can read` (before the run), then `docs(spec): results of the quality evaluation`.

### T10. Close the spec
- **Closes:** AC-7.7.
- **Files:** `evaluation/README.md`, `docs/architecture.md` section 6, `specs/006-ask/spec.md`, `specs/007-agent/spec.md`, this folder, `CLAUDE.md`, the cheat sheet, `docs/theory/good-practices.md`.
- **Steps:**
  - How to run it in `evaluation/README.md`; the row about Google in the table of `docs/architecture.md` section 6; the gaps of specs 006 and 007 point to the results.
  - The README table of Q11, ready for spec 010.
  - Interview notes: checking an LLM judge, the "I don't know" trap in a mean, errors that a library hides.
  - Traceability all Yes; status Done; `CLAUDE.md` updated.
- **Done when:** the full suite is green locally and in CI.
- **Commit:** `docs(spec): close spec 008`

---

## Real calls, in total

| Task | Gemini (free) | Claude |
|---|---|---|
| T5, T6 | 26 | 0 |
| T8 | 156 | 0 |
| T9 | 834 | about 300, 0.14 USD |
| **Total** | **about 1016** | **about 0.14 USD** |

T5 to T8 fit in one day of quota and T9 needs two more, if the limit is 500 a day.

## Coverage

All 37 criteria of spec section 4. **Bold** = the task that closes the criterion; the others do a part of it.

| Requirement | Criterion → tasks |
|---|---|
| R1 | AC-1.1 **T5** · AC-1.2 **T8** · AC-1.3 **T8** · AC-1.4 **T8** · AC-1.5 **T8** · AC-1.6 **T8** |
| R2 | AC-2.1 **T7** · AC-2.2 **T7** · AC-2.3 **T7** · AC-2.4 **T4** · AC-2.5 **T3** |
| R3 | AC-3.1 **T2** · AC-3.2 **T2** · AC-3.3 **T2** · AC-3.4 **T6** · AC-3.5 **T9** |
| R4 | AC-4.1 **T2** · AC-4.2 **T2** · AC-4.3 **T2** · AC-4.4 T2, **T7** · AC-4.5 **T2** · AC-4.6 **T2** |
| R5 | AC-5.1 T3, **T9** · AC-5.2 **T9** · AC-5.3 **T9** · AC-5.4 T3, **T9** |
| R6 | AC-6.1 **T4** · AC-6.2 **T4** · AC-6.3 T3, **T4** · AC-6.4 T4, **T6** |
| R7 | AC-7.1 **T7** · AC-7.2 **T6** · AC-7.3 T5, **T6** · AC-7.4 T1, **T6** · AC-7.5 **T5** · AC-7.6 **T5** · AC-7.7 T3, **T10** |
