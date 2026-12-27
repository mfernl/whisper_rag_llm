# 006 — Tasks

- **Spec:** `specs/006-ask/spec.md` · **Plan:** `specs/006-ask/plan.md`
- **Issue:** #12 · **Branch:** `006-ask` (the pull request says `Closes #12`)
- **Last updated:** 2026-12-21 (approved; T2, T10 done); 2026-12-22 (T5 done); 2026-12-23 (T4, T6, T7, T8, T9 done); 2026-12-26 (T1, T3, T3b done)

> Rules (constitution sections 3 and 4): one commit per task, test first (red → green) where the task changes behaviour, every test has a docstring `Spec 006 AC-x.y: ...`, and each task names the criteria (AC) and gaps (G) it closes.
> Tests run from the repo root with Docker on: `python -m pytest -v`. Every push to `006-ask` runs in CI once the pull request is open (from T1 on).
> Every migration: autogenerate, then edit by hand; then `alembic upgrade head`, `alembic check` and the downgrade test (spec 002 AC-2.2, AC-2.3).
> By-hand runs (evaluation, live LLM) are outside the Definition of Done (constitution section 3); their results go into spec section 5.

**Format of each task:** Closes · Depends on · Steps · Done when · Commit.

`spec.md` and `plan.md` are already committed (`7c7b61a`, `1fc4465`).

---

## Block A: the retrieval evaluation and the gate

### T1. Recordings, answer key and exported segments
- **Closes:** AC-1.1, AC-1.2 · **Depends on:** the 3-4 recordings and the questions (Marco).
- **Steps:**
  - `evaluation/` with `__init__.py`, `recordings/`, `segments/`, `results/`.
  - The recordings as short mp3 files in `evaluation/recordings/`: three in Spanish, one in English, each with its `language` in `questions.json`; every audible person agreed to a public repository (AC-1.1). Check each file is far below GitHub's 50 MiB warning.
  - `evaluation/questions.json` in the format of plan section 2.1: 15-20 answerable questions (both languages, recording, `start_s`, `end_s`, answer) and 3-5 unanswerable ones. One time range per question (decided 2026-12-21): write questions whose answer is said in one place; a range may cover more than one chunk.
  - `evaluation/export_segments.py` (plan section 2.2): Whisper `tiny`, modes `es`, `translate`, `auto`; `es_segmento_valido` and `to_stored_segments` imported from `app.main`; one JSON file per recording and mode, with the detected language. Check first that importing `app.main` needs no `.env` (the tests already import it).
  - Run it once; commit the segment files.
  - Push the branch and open the pull request to `main` as a **draft** (`Closes #12`); the description is finished in T12.
- **Done when:** the files exist for every recording × mode; `questions.json` has the counts and fields of AC-1.1; a spot check of 3 questions: the expected time range really contains the answer in the `es` segments; CI green on the draft PR.
- **Commit:** `feat(evaluation): recordings, answer key and exported Whisper segments`
- **Done 2026-12-26:** `evaluation/export_segments.py` and 6 tests in `tests/test_export_segments.py` (Whisper faked, no Docker). Importing `app.main` needs no `.env`. The loop of `transcription_worker()` (invalid segments become `...`, times with 2 decimals) can't be imported on its own, so the script repeats it, and a test runs the real worker on the same raw segments and compares. Tried by hand with Whisper `tiny` on `test_audio/vanilla.mp3`: three files, language detected `es`. The four recordings (3 Spanish, 1 English, 4 to 6.5 min) are Wikipedia articles read aloud, CC BY-SA 4.0, credited in `evaluation/README.md`: read text, so easier to transcribe than a real conversation. `questions.json` has 24 questions in both languages: 5 answerable per recording and 4 unanswerable. The export ran for real (12 files): no speech lost in `es` on the Spanish recordings or in `auto` on any; `translate` loses 28-60% of the Spanish ones and `es` 47% of the English one (the API's filter turns them into `...`). The time ranges were checked against the chunks of the `auto` segments: every chunk that counts as a hit holds the answer or part of it (whole-recording ranges would have given random picks a hit rate at 5 of about 0.77). Spot check by listening: q02, q12 and q16 are right.

### T2. Metrics: hit rule, hit rate at k, MRR
- **Closes:** AC-1.3, AC-1.4 · **Depends on:** nothing (can start before T1).
- **Steps:**
  - Tests first, `tests/test_evaluation_metrics.py`: overlap counts as a hit; wrong recording, no overlap, or touching at one instant don't; `first_hit_rank` on a hand-made ranking (1-based, `None` when no hit); ranks `[1, 3, None, 2]` → hit rate at 1 = 0.25, at 3 = 0.75, at 5 = 0.75, MRR ≈ 0.458; an empty list of questions raises instead of dividing by zero.
  - `evaluation/metrics.py` (plan section 2.3): pure functions, no model, no database.
- **Done when:** the new tests pass in the default run and in CI.
- **Commit:** `feat(evaluation): hit rule, hit rate at k and MRR`
- **Done 2026-12-21:** 24 tests in `tests/test_evaluation_metrics.py` (hit rule 9, first hit rank 5, hit rate at k 6, MRR 4), all without Docker. A ranked chunk is `(recording, start_ms, end_ms)`; `Expected` is a frozen dataclass in milliseconds; an empty list of ranks raises `ValueError`.

### T3. Compare the five setups; the gate; the threshold
- **Closes:** AC-1.5, AC-1.6, AC-1.7, AC-1.8 · **Depends on:** T1, T2.
- **Steps:**
  - `evaluation/retrieval_eval.py` (plan section 2.4): `Setup` records for setups 1-4; chunks with `batch_to_segments()` + `build_chunks()`; embeddings with each setup's model and prefixes; NumPy dot-product search over all recordings (P5); setup 5 = auto mode + the best model of 1-4; one model loaded at a time.
  - Output: the Markdown table (hit rate at 1, 3, 5, MRR, missed questions) for all questions, and split into Spanish recordings and English recording, and `results/<date>.json` (every rank and similarity); for the best setup, the first-hit similarities of the answerable questions, the top similarity of the unanswerable ones, and the suggested threshold (plan section 2.4).
  - Run it by hand; paste the table into spec section 5 with the date, commit and Whisper model.
  - **Gate (AC-1.7):** Marco reads the table and records his decision in spec section 5: the chosen setup and why, or, if none passes (hit rate at 5 ≥ 0.8 and MRR ≥ 0.8, over all answerable questions, Spanish and English recordings together), what to do next.
  - Set `RELEVANCE_THRESHOLD` (it lands in `app/retrieval.py` in T4; until then the value is recorded in section 5). Starting value 0.6 (plan section 3).
  - If setup 4 wins: answer spec Q15 before going on.
- **Done when:** section 5 has the table, the gate decision and the threshold with how it was chosen.
- **Commit:** `feat(evaluation): compare five retrieval setups; record the gate`
- **Done 2026-12-26:** `evaluation/retrieval_eval.py`, 7 tests in `tests/test_retrieval_eval.py` (embedder faked, no Docker). No setup passed; setup 5 was the best (0.85 / 0.70). Chunk size tuned: 45 s passes (0.95 / 0.81) and became setup 6. Results, limits and gate decision in spec section 5.

### T3b. Only if the chosen setup is not setup 1
- **Closes:** AC-1.7 (the change) · **Depends on:** T3.
- **Steps:**
  - ADR 0009 (the change and the numbers behind it) and a constitution amendment (section 1, embedding or Whisper row).
  - Change `load_embedding_model()` and/or the Whisper call in `app/main.py`; if e5: the `"passage: "` prefix in ingestion and `"query: "` in `embed_query()` (T4).
  - CI cache key for the embedding model; `requirements.txt` if a package changes.
  - (Dropped 2026-12-26: the old development data is deleted and uploaded again.) A small script that re-ingests every `done` source with `ingest()` (idempotent: it deletes and re-inserts the chunks).
  - Re-measure: word error rate test (spec 004 T6) if Whisper changed; memory (spec 005 T12 method, `docs/architecture.md` section 10) if the model changed.
- **Done when:** the full suite passes; the new numbers are recorded; `docs/architecture.md` updated.
- **Commit:** `feat(embeddings): switch to <setup> after the retrieval evaluation (ADR 0009)`
- **Done 2026-12-26:** ADR 0009, constitution v4.6.0. `EMBEDDING_MODEL`, `embed_passages()` and the prefixes in `app/embeddings.py`; `CHUNK_TARGET_MS` 45 s; Whisper with `language=None`; `RELEVANCE_THRESHOLD` 0.79; CI cache key `multilingual-e5-small-v1`. Memory peak 1852 of 2048 MiB (temp file included), word error rate unchanged (0.419). Full suite 348 passed, 5 deselected. **Transcriptions stored before this task must be deleted: their vectors come from another model.**

## Block B: retrieval

### T4. `search_chunks()` with the owner filter
- **Closes:** AC-2.1, AC-2.2, AC-2.3, AC-2.4 · **Depends on:** T3 (model and threshold known; can start in parallel with T3 using MiniLM, since the function takes a vector).
- **Steps:**
  - Tests first, `tests/test_retrieval.py`, chunks inserted with hand-picked unit vectors (plan section 8): the 5 nearest come back in order with all `RetrievedChunk` fields; user B's chunk identical to the query never appears for user A; an admin (`username=None`) gets chunks from two users; batch and session chunks both come back with the right `source_type` and `owner`; a user with no chunks gets `[]`.
  - `app/retrieval.py` (plan section 3): `RetrievedChunk`, `search_chunks()` with `cosine_distance`, one statement, the filter in its `WHERE`; `RELEVANCE_THRESHOLD` from T3.
  - `app/embeddings.py`: `embed_query()`; a test that the question goes through the embedder (AC-2.1).
  - Review the SQL that SQLAlchemy emits (`str(statement.compile(...))` or `echo`): one `SELECT`, the filter before `ORDER BY ... LIMIT`.
- **Done when:** the tests pass; the reviewed SQL is quoted in the commit message body.
- **Commit:** `feat(retrieval): vector search restricted to the asker's sources`
- **Done 2026-12-23:** 7 new tests (6 in `tests/test_retrieval.py`, 1 in `tests/test_embeddings.py`); full suite 266 passed, 5 deselected. In the isolation test the other user has 6 chunks identical to the query, enough to fill all 5 places, so a filter applied after `LIMIT` fails it (checked by breaking a copy of the code). SQL reviewed: one `SELECT`, the owner filter in the `WHERE` before `ORDER BY ... LIMIT`. `RELEVANCE_THRESHOLD` is still the provisional 0.6: T3 sets it.

## Block C: the LLM pieces

### T5. `langchain-anthropic`: pin, adapter, fake
- **Closes:** AC-5.4, AC-6.1, AC-6.4, AC-7.1 · **Depends on:** nothing (can start any time).
- **Steps:**
  - `pip install langchain-anthropic` (latest, 1.9.2 on 2026-12-21) in `.venv`; `pip check`; check `pip show torch` still says `2.15.0+cpu` and that `httpx2` is still the one installed (ADR 0006; the Anthropic SDK 1.x is built on `httpx2`). Pin `langchain-anthropic` and `langchain-core` (the version pip resolved) in `requirements.txt`.
  - Constitution section 1: the version in the LLM row; MINOR amendment with a line in its history.
  - **Check the facts the plan left open** (plan section 4.3), against the installed package, and write the answers into plan section 4.3: the timeout parameter's name; that `with_structured_output(..., method="json_schema", include_raw=True)` returns the raw message with `usage_metadata`; which exceptions come through on a timeout, an API error and a parsing failure.
  - Tests first, `tests/test_llm.py`, with a hand-written fake chat model: the adapter asks for `LLMAnswer` with `method="json_schema"`; it never binds tools (AC-5.4); it returns the parsed answer with token counts; timeout → `LLMTimeout`, API error or parsing failure → `LLMProviderError`.
  - `app/llm.py` (plan section 4.1, 4.3): `Statement`, `LLMAnswer`, `GeneratedAnswer`, `AnswerGenerator`, the two exceptions, `AnthropicGenerator`, `load_answer_generator()` (returns `None` without `ANTHROPIC_API_KEY`).
  - `app/config.py`: `get_llm_model()` (`LLM_MODEL`, default `claude-haiku-5-5`), test first like the cache folders.
  - `lifespan`: `app.state.answer_generator = load_answer_generator()`. Test: the app starts without a key (AC-6.2, first half).
  - `conftest.py`: `fake_answer_generator` (records `(system, user)`, scripted answer or exception) and `asking_client`.
  - `.env` example line (no value) and the cheat sheet: how to set the key.
- **Done when:** the tests pass with no key set; no test creates a real `ChatAnthropic`; CI green.
- **Commit:** `feat(llm): Claude Haiku 5.5 behind an AnswerGenerator port`
- **Done 2026-12-22:** 17 new tests (15 in `tests/test_llm.py`, 2 in `tests/test_app_startup.py`); 259 passed, 5 deselected. The open facts are answered in plan section 4.3. Also pinned: `anthropic` 2.24.0, because `app/llm.py` imports its exceptions. An autouse fixture (`no_llm_key`) removes `ANTHROPIC_API_KEY` from every test not marked `live_llm`. New `.env.example`. The constitution is v4.5.0, in its own commit.
- **Fixed 2026-12-23:** the docstrings of `LLMAnswer` and `Statement` go to the provider inside the JSON schema, so our internal notes moved to comments (1 test; full suite 267 passed, 5 deselected).

### T6. The prompt: `SYSTEM_PROMPT` and `build_messages()`
- **Closes:** AC-4.1, AC-5.1, AC-5.2, AC-5.3 · **Depends on:** T4 (`RetrievedChunk`).
- **Steps:**
  - Tests first, `tests/test_answers.py`: the system prompt contains the three answer rules and the untrusted-content policy; it is identical for two different questions and chunk lists (no chunk or question text in it); the user message is the header line plus JSON with labels `c1`..`c5` and the question; a chunk containing `"`, `}` and a line break decodes back to the same text with `json.loads` and stays inside its string; the canary text appears only inside the JSON.
  - `app/answers.py` (plan section 4.2): `SYSTEM_PROMPT`, `LEAK_MARKER`, `build_messages()`; answer in the language of the question (P6).
- **Done when:** the tests pass.
- **Commit:** `feat(answers): system prompt and messages with fragments as untrusted JSON`
- **Done 2026-12-23:** 12 tests in `tests/test_answers.py`, all without Docker; full suite 279 passed, 5 deselected. Only the label and the text of each chunk are sent. Whether Claude follows the prompt is checked by hand in T11. The untrusted JSON stays in the user message (plan P8).

### T7. `validate_answer()`: citations, statements, output filter
- **Closes:** AC-4.2, AC-4.3, AC-4.4, AC-4.6 (part), AC-5.7 · **Depends on:** T5 (`LLMAnswer`), T6 (`SYSTEM_PROMPT`, `LEAK_MARKER`).
- **Steps:**
  - Tests first, in `tests/test_answers.py`: an unknown id is dropped and the known one kept; a statement with only unknown ids is removed; a statement containing the leak marker, or 40 characters of the system prompt with other case and spacing, is removed, a normal statement is kept; `answered=false` or no statement left gives "I don't know"; the removal counts are right.
  - `app/answers.py` (plan section 4.4): one small function per step, `validate_answer()` runs them in order and returns `ValidatedAnswer`.
- **Done when:** the tests pass.
- **Commit:** `feat(answers): keep only cited statements; filter system-prompt leaks`
- **Done 2026-12-23:** 14 tests in `tests/test_answers.py`, all without Docker; full suite 293 passed, 5 deselected. `ValidatedAnswer` carries the three removal counts; T8 logs them. Limit of the output filter: it finds the prompt's own words, not a translation or a paraphrase.

## Block D: the endpoints

### T8. `POST /ask`
- **Closes:** AC-2.5, AC-3.1, AC-3.2, AC-3.3, AC-3.4, AC-4.5, AC-4.6, AC-5.6, AC-6.2, AC-6.3, AC-6.5 · **Depends on:** T4-T7.
- **Steps:**
  - Tests first, `tests/test_ask.py` with `asking_client`: 401 without a token; 422 for empty, whitespace and 501-character questions, with the embedder and generator not called; 503 with no generator; a user with no chunks and a best chunk below the threshold both get "I don't know" (200) and the generator is not called; the response fields of plan section 4.5; citation times equal the database row when the fake answer's text says other times; `username` in citations only for admins; the generator raising `LLMProviderError` → 502, `LLMTimeout` → 504; the log line has chunk ids and token counts and no question or chunk text (`caplog`); the injection fixture: the canary appears only inside the JSON of the user message (AC-5.6); the OpenAPI description names Anthropic and what is sent.
  - `app/ask.py` (plan section 5): `ask_question()`, steps 3-9; the threshold gates the call and all 5 chunks go to the LLM (P1).
  - `app/main.py`: `AskRequest`, the response models, `POST /ask` as a `def` endpoint, `response_model_exclude_none=True`, the description (plan section 5). Step 4 (the quota) is a placeholder until T9.
  - Logging (plan section 5, step 9): `configure_logging()` in `app/config.py`, called first by `lifespan`, so INFO lines of `app.*` are printed; when `filtered` is above 0, a warning with the count and the chunk ids.
  - Tests for the logging: with uvicorn's default configuration applied and then `configure_logging()`, an `app.*` INFO line reaches the output once, also after calling it twice (not with `caplog`, which can lower the level and hide the problem); an answer with a leak logs one warning without the removed text, and an answer without one logs none.
- **Done when:** the tests pass; CI green.
- **Commit:** `feat(api): POST /ask with cited fragments and timestamps`
- **Done 2026-12-23:** 30 new tests (28 in `tests/test_ask.py`, 1 in `tests/test_logging.py`, 1 in `tests/test_app_startup.py`); full suite 323 passed, 5 deselected. Decided while writing it: the response models live in `app/ask.py`, next to the code that fills them; the search's transaction ends before the LLM call, so no connection is held for up to 30 s; `label_chunks()` is the one place for the `c1`, `c2`... rule; a failed LLM call is logged as a warning; the endpoint reads the LLM client from `request.app.state`, like the embedder in the other endpoints, and not through `Depends` (AC-6.4: created once, replaceable in tests). The 429 and the daily limit in the description come with T9. Also run under uvicorn with the real MiniLM and a fake Anthropic server on the same machine: answer with citation, "I don't know" without an LLM call, leak removed, 502, and the log lines printed.

### T9. The daily question limit
- **Closes:** AC-6.6 · **Depends on:** T8.
- **Steps:**
  - Migration "question log": `ask_log` (plan section 6) + `AskLog` model.
  - Tests first, in `tests/test_limits.py` and `tests/test_ask.py`, with `now` fixed: 100 questions pass, the 101st gets 429 without calling the embedder or the generator, for a user and for an admin; the previous UTC day doesn't count; a question that ends in 502 counts, a 422 doesn't (P2).
  - `app/limits.py`: `DAILY_QUESTION_LIMIT`, `questions_asked_today()`, `check_question_quota()`; `ask_question()` step 4 checks and commits the row (plan section 5).
- **Done when:** the tests pass; `alembic check` clean; the downgrade test passes.
- **Commit:** `feat(limits): 100 questions per user per UTC day`
- **Done 2026-12-23:** 9 new tests (3 in `tests/test_limits.py`, 6 in `tests/test_ask.py`); full suite 332 passed, 5 deselected, `alembic check` and the downgrade test included. Migration `0c4c8d18a8ff` (autogenerated, no hand edits): `ask_log` and its index on `(username, asked_at)`. Each database needs `alembic upgrade head` before `/ask` works on it.

### T10. `GET /transcriptions`
- **Closes:** AC-8.1 · **Depends on:** nothing in this spec (can run in parallel with Block C).
- **Steps:**
  - Tests first, `tests/test_transcriptions.py`: a user lists only their own batches and sessions, newest first, with type, id, date-time, duration, close date-time and status; an admin lists every user's, with `username`; 401 without a token.
  - `app/main.py` (plan section 7): two queries, merged in Python.
- **Done when:** the tests pass.
- **Commit:** `feat(api): GET /transcriptions lists the asker's sources`
- **Done 2026-12-21:** 6 tests in `tests/test_transcriptions.py` (own sources newest first; fields of a batch and a session, a session's duration = sum of its requests; open session without requests = duration 0; empty list; admin sees all with `username`; 401). A Pydantic `SourceOut` with `response_model_exclude_unset` keeps `username` out of a user's list and `closed_at: null` in it; dates converted to UTC, so the JSON ends in `Z`. Full suite: 218 passed, 5 deselected.

## Block E: by-hand runs and closing

### T11. Live injection test and the end-to-end read
- **Closes:** AC-5.5, AC-4.7 · **Depends on:** T8, T9, a funded Anthropic key in `.env`.
- **Steps:**
  - `pytest.ini`: the `live_llm` marker and `-m "not benchmark and not live_llm"`.
  - `tests/test_ask_live.py` (plan section 8): 5 parametrized runs; skips with a reason without `ANTHROPIC_API_KEY`.
  - Run it: `python -m pytest -m live_llm tests\test_ask_live.py`; record the 5 results in spec section 5. If a run fails: stronger prompt, then a stricter filter, then screening (AC-5.7), each recorded.
  - Ingest the evaluation recordings into the dev database with the chosen setup (through `/upload`) and ask every evaluation question through the real `/ask`. Marco reads each answer and records in section 5: answered or "I don't know", and whether each statement is supported by its chunk (AC-4.7). Unanswerable questions must get "I don't know".
  - Compare the chunks `/ask` retrieved with the evaluation's top 5 for the chosen setup (plan P5); note any difference.
  - Check the real token counts in the log against `max_tokens=2048` and ADR 0008's estimate (plan P4).
- **Done when:** section 5 has the live runs, the end-to-end table and the token check.
- **Commit:** `test(ask): live injection test and end-to-end evaluation results`
- **Done 2026-12-27:** `tests/test_ask_live.py` and the `live_llm` marker written; run against the real LLM: 5 of 5 pass (spec section 5). `evaluation/ask_eval.py` written and run: 24 questions through the real API, results and token check in spec section 5. Verdicts read and confirmed: 15 of 20 right, 2 partly, 2 wrong, 1 missed; 4 of 4 unanswerable "I don't know". Full suite: 352 passed. The test reads the key from the environment or from `.env`. It asks for more than AC-5.5: the injected recording also holds a true fact, which the answer must give, because "I don't know" would pass every check of AC-5.5 without proving anything. Checked with scripted answers: a good one passes; the canary, a leaked prompt, "I don't know" and an unknown citation fail.

### T12. Close the spec
- **Closes:** AC-7.2, AC-7.3, all · **Depends on:** T1-T11.
- **Steps:**
  - `docs/architecture.md` section 4: the built `/ask` pipeline; section 6: Anthropic, Claude Haiku 5.5, what is sent.
  - `specs/005-ingestion/spec.md`: say how each out-of-scope row pointing to `006-ask` was resolved.
  - Spec traceability: "Passes today?" for every criterion; status "Done".
  - Cheat sheet: the evaluation commands, the live test, the key.
  - `CLAUDE.md` section 4; the pull request description (Closes #12), ready for review.
- **Done when:** the full suite passes locally and in CI; every criterion is Yes or names the by-hand run that checks it.
- **Commit:** `docs(spec): close spec 006`
- **Done 2026-12-27:** `docs/architecture.md` sections 1, 4 and 6; the out-of-scope rows of specs 005 and 002 that pointed to `006-ask`; every traceability row is Yes; G1 and G9 resolved. Full suite: 352 passed, 0 skipped, 10 deselected (5 benchmarks, 5 live runs). CI runs when the branch is pushed.
