# 008 — Plan: measuring answer quality

- **Status:** Approved 2027-01-02 (P1-P4 in section 9 answered the same day, as recommended)
- **Spec:** `specs/008-evaluation/spec.md` (approved 2027-01-02). This file is the **how**; it can change without changing the spec.
- **Last updated:** 2027-01-02

> Facts about RAGAS marked **[source]** were read in the code of the `ragas` 0.4.4 package, installed in T5. What depended on the installed library or on Gemini is answered in section 5.2, "What T5 found".

---

## 1. Target structure

```
evaluation/
  quality.py         NEW  pure: what to score, the rules of R4, means, targets, the report
  judge.py           NEW  the Judge port, its errors, and the call budget (quota)
  ragas_judge.py     NEW  the adapter: the only file that imports ragas and openai
  quality_eval.py    NEW  the command: ask, check, score, report
  verdicts.json      NEW  the 49 accepted verdicts and the 5 altered answers
  agent_eval.py      + keeps what each LLM read
  questions.json, agent_questions.json   expected answers reviewed (AC-3.5)
  results/           <date>-quality-answers.json, -quality-scores.json, -quality-check.json, -quality.md
requirements-eval.txt  NEW  -r requirements-dev.txt, ragas
```

Nothing in `app/` changes, so the deployed API and its memory stay the same.

## 2. The path of one answer

```
ask    →  answers.json: question, answer, everything the LLM read, run 1 to 3     (Claude)
score  →  jobs (which metric for which answer) → Judge → scores.json              (Gemini)
report →  means per run, lowest and highest, targets, missing scores → .md        (nobody)
```

The three steps only share files (AC-2.4). `check` is `score` over the answers of `verdicts.json`, followed by the gate.

**`python -m evaluation.quality_eval <step>`:**

| Step | What it does | Calls |
|---|---|---|
| `ask` | 3 runs of the 24 questions to `/ask` and the 36 to the agent | Claude, about 300 |
| `check` | The judge on the accepted verdicts and the altered answers, then the gate | Gemini, 156 |
| `score` | The metrics on the newest answers file | Gemini, 834 |
| `report` | The tables. Can run at any time, also with scores missing | none |

`ask`, `check` and `score` print the number of calls and the cost, and go on only if the person types `yes` (AC-6.1).

## 3. What to score (`quality.py`, pure)

```python
@dataclass(frozen=True)
class Sample:                      # one answer, ready for a judge (in judge.py, with Metric)
    question: str
    answer: str                    # the statements joined with a space; "" if it didn't answer
    read: tuple[str, ...]          # what the LLM read, in order
    expected: str

@dataclass(frozen=True)
class Job:                         # one score to get
    key: str                       # "agent/q04/2/faithfulness"
    metric: Metric                 # an enum with the five names
    sample: Sample
```

- **`jobs_for(answers)`** turns the saved answers into jobs, with the table of AC-3.1 and the rules of R4. Some scores need no judge and are written at once:

  | Case | Result without a judge |
  |---|---|
  | Unanswerable question | right or wrong, by `answered` (AC-4.1) |
  | "I don't know" or an error, in an answerable question | answer accuracy 0 (AC-4.2, AC-4.5) |
  | The LLM read no fragment, in an answerable question | context recall and precision 0 (AC-4.6) |
  | The run failed before the LLM read any fragment | no context recall or precision: the search never ran (AC-4.6) |

- **Once per question (AC-3.3):** the two search metrics of `/ask` have the key `ask/q04/all/context_recall`. `jobs_for` first checks that the 3 runs read the same fragments, and raises if they didn't. A run that failed without reading anything is left out of that check.
- **`summarise(runs, scores)`**: for each metric, the mean of each run, then the mean, the lowest and the highest of the three. It also gives the missing scores, the questions whose accuracy crosses 0.75 between runs, and the answers that a person has to read (AC-5.4).
- **The targets** of AC-5.1 are a constant in this file. A target is `met`, `missed` or `unknown`; it is `unknown` while a score is missing (AC-6.3).

## 4. What the LLM read (`agent_eval.py`)

The two wrappers already see every message, so `evaluate()` only has to save them in a new field, `read`:

- **`/ask`**: the fragments of the user message, in order. `build_messages()` writes them as JSON, so they are read back with `json.loads`, and a test goes through the real `build_messages()`.
- **The agent**: one text for each fragment and each metadata result of its tool messages, without repeats (AC-4.4):
  - a fragment: `[recording of 2026-12-10, from 00:14] text`;
  - a metadata result: its JSON as the LLM got it, so no second format can lose something;
  - first of all, today's date. The LLM is told it, and without it "last Friday, 11 December" would look invented.
- Each text keeps its kind (fragment, metadata or date), because "read no fragment" (AC-4.6) must not be fooled by the date, which is always there.

**Three runs:** one throwaway database, and the `ask_log` rows are deleted between runs. The fixed "now" makes the three runs the same day, and 180 questions are over the limit of 100 (AC-2.3). The alternative, a new database for each run, would embed the recordings three times for the same result.

## 5. The judge

### 5.1 The port (`judge.py`)

```python
@dataclass(frozen=True)
class Score:
    value: float
    calls: int
    input_tokens: int
    output_tokens: int

class Judge(Protocol):
    about: dict                    # who judges: model id, RAGAS version, settings of each metric
    def score(self, metric: Metric, sample: Sample) -> Score: ...
        # raises JudgeError (this score failed) or QuotaExhausted (stop for today)
```

`about` goes into the scores file as it is (AC-6.4), so the file always names the judge that really gave the scores.

The rest of the code knows only this. `quality_eval.py` imports `ragas_judge.py` only when a step needs the real judge, and the tests use a `FakeJudge` with fixed values. So CI needs neither RAGAS nor a key (AC-7.4).

### 5.2 The adapter (`ragas_judge.py`)

Two small classes give RAGAS what it needs:

- **`GeminiLLM(InstructorBaseRagasLLM)`**: our own LLM class. RAGAS's metrics accept any subclass of it and only call `agenerate(prompt, response_model)` **[source]**. It sends one request with the `openai` client to Google's OpenAI-compatible address and returns the parsed object.
- **`AppEmbedding(BaseRagasEmbedding)`**: calls the app's `embed_query()`, so e5 gets its `query: ` prefix (both texts are questions).

**Why not RAGAS's own `llm_factory` (P1).** It works in fewer lines, but it hides four things this spec needs:

| Need | With `llm_factory` | With our class |
|---|---|---|
| Count calls and tokens (AC-6.4) | Only the parsed object comes back **[source]** | The reply has the usage |
| Respect the quota (AC-6.2) | `instructor` may retry by itself, out of our sight | One `agenerate` is one request (`max_retries=0`) |
| See errors (AC-6.3) | `AnswerAccuracy` turns any error into "not a number", or uses only one of its two ratings **[source]** | The class keeps the error, and the adapter raises it after the metric ends |
| Usage statistics (AC-7.2) | Each call is reported, unless it is switched off **[source]** | Not reported. It is switched off anyway |

**A reply is refused** (`JudgeError`) if it was cut by the token limit, can't be parsed, has a rating other than 0, 2 or 4, a verdict other than 0 or 1, or an empty question. Each of those would otherwise become a wrong score without a warning.

**A wrong key stops the script** (`SystemExit` with a message, for a 400, 401 or 403). No other score can work, so nothing is marked as failed.

**Settings:** `AnswerAccuracy(max_retries=1)` and `AnswerRelevancy(strictness=1)`; the output limit goes up from RAGAS's 1024 tokens to 4096, because a thinking model needs room. `RAGAS_DO_NOT_TRACK=true` is set before the import. The prompts stay in English (Q7).

**What T5 found (2027-01-02).** The five real metrics ran through a small version of `GeminiLLM`, first against a server on this machine and then with 10 calls to Gemini, all with invented texts.

| Question | Answer | How |
|---|---|---|
| Does Google's address accept each metric's schema? | **Yes, all six** (two for faithfulness, one for each other metric), with `client.chat.completions.parse(response_format=Model)`. The address is `https://generativelanguage.googleapis.com/v1beta/openai/` | Real calls |
| How long is a reply? | 6 to 119 output tokens and 378 to 1365 input tokens; 1 to 7 seconds. 4096 is far more than enough | Real calls, short texts |
| Thinking | It can't be switched off in this model. The default level is the lowest, `minimal`, and we keep it. At that level `total_tokens` was always input + output, so no thinking tokens appeared | [Thinking](https://aistudio.google.com/docs/thinking), real calls |
| Do thinking tokens count inside `max_tokens`? | Google says so for its own API and says nothing about this address. Not measured: the call for it got a 503. It doesn't matter at `minimal` | [Thinking](https://aistudio.google.com/docs/thinking) |
| Temperature | **The model ignores it, without a warning.** We send none | [Troubleshooting](https://aistudio.google.com/docs/troubleshooting) |
| What does a 429 look like for the minute and for the day? | Google doesn't document a difference, and we didn't provoke one. The rule of section 5.3 doesn't need to tell them apart: after 60 seconds, a second 429 can only be the day | [Rate limits](https://aistudio.google.com/docs/rate-limits) |
| Usage statistics | With `RAGAS_DO_NOT_TRACK=true` set before the import, RAGAS didn't even create its user file | Checked on disk |

**What T6 has to handle, seen in those runs:**
- **One rating of 4 and the other cut, or a 3: RAGAS says 1.0.** The trap is real. A missing or invalid rating must become a `JudgeError`.
- **`AnswerAccuracy` also hides `QuotaExhausted`** and goes on with its second rating: 4 requests and two waits of a minute, and "not a number" at the end. After a first error, `GeminiLLM` must send nothing more for that score.
- **A cut reply** is `LengthFinishReasonError`, and one that can't be parsed is pydantic's `ValidationError`. Google also answers **503** sometimes (1 of 10 calls). All of them are `JudgeError`.
- **A verdict can be any whole number** in the schemas: a 3 was accepted as "yes". Only 0 and 1 are valid (and 0, 2, 4 in a rating).
- **A verdict can be missing** (found in T6, in the code of RAGAS). Faithfulness divides by the verdicts that came back and not by the statements that were sent. With 3 statements and 2 verdicts of 1, RAGAS says 1.0. Two replies with a different number of items are a `JudgeError` that says both numbers. Context recall can't have this problem: one reply has the statements and the verdicts together.
- **Answer relevancy is a cosine,** so rounding can give a little more than 1, and `quality_eval.py` refuses that. The adapter has to limit it to 1.
- **The import of RAGAS takes 12 to 20 seconds.** It stays inside `load_judge()`, so `report` doesn't pay for it.

**What T6 found (2027-01-02).** 15 calls with a real answer and one with an invented key. The replies are in `evaluation/results/2027-01-02-judge-sample.md`.

- **Google answers 400 to a key that doesn't exist,** with an empty body, and not 401. So a 400 also stops the script. The price: if Google ever refuses one single text with a 400, the script stops there too, and a person has to look.
- **503 is common, at least today:** 3 of the 15 calls, after 1 of 10 in T5. They fail in about a second. A metric of 5 calls needs the 5 of them to work, so with many 503 it would fail often and waste the calls that did work. T6 keeps the rule (a 503 is a failed score, tried again on the next start). Whether the budget should send a 503 once more is open, to decide before the 156 calls of T8.
- **`asyncio.run()` holds back Ctrl+C.** Python keeps the first one until the task gives up control, and our calls never do: the other requests of the metric would still be sent. RAGAS's own `score()` uses it, so the adapter runs `ascore()` in a plain event loop.
- **The rule about missing verdicts can be too strict.** If Gemini joins two statements each time it is asked, that score would fail on every start, and no target could be met. Only two real pairs of replies have been seen (2 and 2, in T5 and in T6), so T8 has to look at how often it happens.
- **The judge can be too kind.** For q04, which a person marked as wrong in spec 006, it gave a similar answer 0.75, which counts as "right". It also gave 1.0 to context recall and to context precision, but no fragment has the nuts of the expected answer. The check of T8 covers the first mistake; no check covers the two search metrics.

### 5.3 The call budget (`judge.py`)

`CallBudget(per_minute, per_day, calls_today, clock, sleep)`. `GeminiLLM` asks it before every request.

- **Per minute:** it waits so that two requests are at least `60 / per_minute` seconds apart. One request at a time: at 15 a minute, doing several at once gains nothing.
- **Per day:** the day starts at midnight in `America/Los_Angeles`. `scores.json` keeps the number of requests of each day, so a new start goes on counting. A job starts only if all its calls fit.
- **A 429 from Google:** wait 60 seconds and try once more. A second one is `QuotaExhausted`: the script stops, says how many scores are left and when the quota starts again.
- Failed requests count too.
- The judge sends each request through `budget.request(send)`, so the waiting, the counting and the second try are in one place. `send()` raises `RateLimited` when the reply is a 429; nobody else sees that error.
- The count comes from the scores file, so it doesn't include requests made by hand or by `check` on the same day (T8 has its own file). If the count is too low, the 429 rule stops the script all the same.

**Saving:** after every score the file is written to a temporary name and then renamed, so a crash can't leave half a file. On a new start, a key with a value is skipped and a missing one is tried again (AC-6.2, AC-6.3).

**One file, one judge:** `score` refuses to go on with a scores file whose `judge` is not the same as `about`. Half of the scores from one judge and half from another would give a mean that belongs to nobody.

**The form of the files.** The answers file has the runs in `runs`, one list of results for each run, as `quality.py` needs them (T7 writes it). In the scores file a score is `{"value", "calls", "input_tokens", "output_tokens"}`, and one that failed is `{"error"}`, with the reason.

## 6. The check of the judge

`verdicts.json` says which saved file each answer comes from and its verdict. The texts are not copied:

```json
{"ask":   {"file": "2026-12-27-answers.json", "answers": {"q04": {"right": false, "supported": false}}},
 "agent": {"file": "2026-12-31-agent-2.json", "answers": {"a05": {"right": false}}},
 "altered": [{"id": "x1", "question_id": "q08", "changed": "one or two → four or five", "answer": "..."}]}
```

- Faithfulness in the check uses the **cited** fragments, because that is what the person judged (AC-1.5). It is the only place that does.
- Only complete agreement is `true`: "partly" is `false` in both fields, with a note.
- `score` refuses to start if the newest check didn't pass or was made with another judge model. `--accept-judge "reason"` is Marco's recorded decision of AC-1.6: the reason is saved in the scores file and shown in the report.

## 7. Tests

- **Without Docker, with fakes:** `quality.py`, `CallBudget` (fake clock and `sleep`), saving and resuming, the gate, the confirmation.
- **With the test database, as `test_agent_eval.py` today:** the `read` field and the 3 runs.
- **The adapter:** the real RAGAS metrics against a small server on this machine that answers like Gemini, as `FakeAnthropic` does for the agent. The file starts with `pytest.importorskip("ragas")`, so CI shows one skip with its reason (P3).
- **The tests that matter most** are those of errors that would give a good-looking wrong number: one of the two ratings fails; a score is missing; the system answers fewer questions; the judge says "right" to everything.

## 8. Design patterns and SOLID

| Pattern | Where | Why it fits | Source |
|---|---|---|---|
| **Ports and Adapters** | `Judge` and `RagasJudge` | The rules and the means don't know RAGAS or Gemini. If the judge fails its gate, one file changes | [Cockburn, Hexagonal architecture](https://alistair.cockburn.us/hexagonal-architecture/) |
| **Adapter** | `GeminiLLM`, `AppEmbedding` | They give our client and our model the shape RAGAS expects | [Refactoring Guru, Adapter](https://refactoring.guru/design-patterns/adapter) |
| **Functional core, imperative shell** | `quality.py` is pure; `quality_eval.py` has files, network and waiting | The rules that decide the published number are tested in milliseconds | [Bernhardt](https://www.destroyallsoftware.com/screencasts/catalog/functional-core-imperative-shell) |
| **Clock injection** | `CallBudget` | Tests of "wait 4 seconds" and "a new day in California" don't wait | [Fowler, ClockWrapper](https://martinfowler.com/bliki/ClockWrapper.html) |

**Not needed:** a class for each metric (Strategy): RAGAS already has them, and which one runs where is a table. A job queue: one process and a JSON file are enough for 990 calls.

**SOLID, the ones that matter here:**
- **D (dependency inversion):** `quality_eval.py` depends on `Judge`, not on RAGAS. It is why CI can test everything else without it.
- **S (single responsibility):** what to score, how to ask the judge, and how much can be spent are three separate things.

## 9. Decisions

### Answered by Marco on 2027-01-02 (all as recommended)

- **P1. Our own LLM class or `llm_factory`?** **Our own**, about 40 lines. The reasons are in section 5.2. The price: if RAGAS changes its base class, we fix it ourselves. The version is pinned, and the base class has only two methods.
- **P2. Context recall and precision when the LLM read no fragment?** The spec didn't say it, and RAGAS raises an error. **0, without a call**: the search found nothing of what the answer needs. Leaving those questions out would reward a search that finds nothing. It is AC-4.6 in the spec.
- **P3. Tests of the adapter?** **Write them and let CI skip them**, with a reason. They run on your computer, where RAGAS is installed. The spec only asked for a check by hand, and this finds more: for example, what happens when one of the two ratings fails.
- **P4. One `.venv` or two?** **One.** Installing RAGAS moves `jiter` from 0.21.0 to 0.18.0 in your `.venv`, inside the range `anthropic` accepts. CI and the image keep 0.21.0, so the suite runs with both. A second environment would need another copy of torch.
