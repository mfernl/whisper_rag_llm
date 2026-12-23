# 005 — Tasks

- **Spec:** `specs/005-ingestion/spec.md` · **Plan:** `specs/005-ingestion/plan.md`
- **Issue:** #9 · **Branch:** `005-ingestion` (the pull request says `Closes #9`)
- **Last updated:** 2026-12-20 (T6 done; T9 moved to known gap G5, to finish the project by mid-January)

> Rules (constitution sections 3 and 4): one commit per task, test first (red → green) where the task changes behaviour, every test has a docstring `Spec 005 AC-x.y: ...`, and each task names the criteria (AC) and gaps (G) it closes.
> Tests run from the repo root with Docker on: `python -m pytest -v`. Every push to `005-ingestion` runs in CI once the pull request is open (from T1 on).
> Every migration: autogenerate, then edit by hand; then `alembic upgrade head`, `alembic check` and the downgrade test (spec 002 AC-2.2, AC-2.3).

**Format of each task:** Closes · Depends on · Steps · Done when · Commit.

`spec.md` and `plan.md` are already committed (`b37af52`, `f71eda9`).

---

## Block A: warm-up and the embedding model

### T1. `IWord.lastDetectedBy` without a default
- **Closes:** AC-5.1, AC-5.2 (5 of the 6 skipped tests) · **Depends on:** nothing.
- **Steps:**
  - Test first: `/addIWordsCsv` with an admin token stores the words with `lastDetectedBy` NULL (red today: the foreign key to user `"0"` fails).
  - `app/models.py:42`: `nullable=True`, no `default` (plan section 2.1). No migration: `alembic check` must stay clean.
  - Rewrite the 5 IWord tests skipped with "spec 005" in `tests/test_fastapi.py` (lines 426-502) with an admin token in the `Authorization` header; remove their `skip`.
  - Push the branch and open the pull request to `main` as a **draft** (`Closes #9`); the description is finished in T13.
- **Done when:** the new test and the 5 rewritten tests pass; `alembic check` reports no changes; only 1 test is still skipped with "spec 005" (the session test, T6); CI green.
- **Commit:** `fix(models): no fake default for IWord.lastDetectedBy`
- **Done 2026-12-16.** Full suite locally: 129 passed, 1 skipped (the session test, T6), 5 deselected; `alembic check` on the dev database: no new upgrade operations. The 5 IWords tests use `transcribing_client` (it resets `IWORDS_CACHE`) and helpers `send_csv`, `csv_words`, `stored_words`; the delete tests add `add.csv` first. Also: the `lastDetectedBy` workarounds in three fixtures removed (`test_auth.py`, `test_app_startup.py`, the detection benchmark). Change outside the spec: `/addIWordsCsv` and `/deleteIWordsCsv` return the file name in `add`/`delete` instead of `"csv_file"` (the delete-all answer keeps `"all"`). Draft PR #10 opened (`Closes #9`, linked), CI green.

### T2. MiniLM: pin, load once, fake in tests, cache in CI
- **Closes:** AC-6.3, AC-3.6 · **Depends on:** T1 (CI running on the PR).
- **Steps:**
  - `pip install sentence-transformers==6.3.0` in `.venv`; check that `pip show torch` still says `2.15.0+cpu`. Pin `sentence-transformers` and `transformers` (the version pip resolved) in `requirements.txt`.
  - Constitution section 1: replace the embeddings TODO with both pins; version v4.2.0 (MINOR), with a line in its history.
  - `app/config.py`: `get_embeddings_cache_dir()`, optional `EMBEDDINGS_CACHE_DIR` with a default next to Whisper's (plan section 5.2). Tests first, as for `WHISPER_CACHE_DIR` (spec 004 T3).
  - `app/embeddings.py`: `Embedder` protocol, `load_embedding_model()`, `embed_texts()` (plan section 5.2).
  - `lifespan`: `app.state.embedder = load_embedding_model()`, after Whisper.
  - `conftest.py`: `fake_embedder` fixture (deterministic 384-length vectors, call counter, can be told to raise); `transcribing_client` also patches `main.load_embedding_model`.
  - Test with the real model: loads once, `encode` of two texts gives shape `(2, 384)` and unit length.
  - Workflow: `EMBEDDINGS_CACHE_DIR: /home/runner/.cache/embeddings` and an `actions/cache` step with key `minilm-l6-v2-v1` (plan P1). `compose.yaml`: a volume for the same folder, like `whisper-cache`.
  - Cheat sheet: `EMBEDDINGS_CACHE_DIR`.
- **Done when:** the new tests pass; `docker compose up --build` starts and loads MiniLM; a second CI run restores the MiniLM cache (no download in the log).
- **Commit:** `feat(embeddings): load all-MiniLM-L6-v2 once at startup`
- **Done 2026-12-17.** Full suite locally: 135 passed, 1 skipped (T6), 5 deselected. `FakeEmbedder` gives deterministic unit vectors (`shake_256`), records `calls`, can `fail`; `encode([])` returns `np.array([])` like the real model. `Embedder` protocol with `texts` positional-only and the options keyword-only: checked with mypy, both `SentenceTransformer` and `FakeEmbedder` match only that way ([PEP 544](https://peps.python.org/pep-0544/)). Found by the red check: all-MiniLM-L6-v2 has its own `Normalize` layer, so its vectors have length 1 even without `normalize_embeddings=True`; an extra test checks the flag on the fake's recorded call. `docker compose up --build`: MiniLM downloaded into the `embeddings-cache` volume, startup complete, no OOM, but the API now sits at the 512 MiB limit right after startup (`memory.current` 511 MiB): the 2G limit of T12 is needed before transcribing in compose.

## Block B: batch path, end to end

### T3. Store batch transcriptions
- **Closes:** AC-1.1, AC-1.2, AC-1.3, AC-1.4, AC-6.1 (first migration) · **Depends on:** T1.
- **Steps:**
  - Tests first: `/upload` stores one row with owner, `received_at` (UTC), `audio_duration_ms`, numeric segments, status `pending`, and returns `batch_id`; failed transcription stores nothing; stored segments equal the response's, compared as numbers (plan P3); `context` no longer exists.
  - `app/models.py`: `BatchTranscription` as in plan section 2.1 (`JSONB`, new columns, `username` not null).
  - Migration "store batch transcriptions" (plan section 2.2): no guard (empty table), the `ingestion_status` CHECK added by hand, and a `downgrade()`.
  - `to_stored_segments(out)`: `"2.40"` → `2.4` (plan section 3.3).
  - `/upload`: `received_at` at the start; after transcribing, store the row and commit. Response as today plus `batch_id`.
- **Done when:** new tests pass; migration checks as in the rules above; `alembic upgrade head` on the dev database.
- **Commit:** `feat(upload): store each batch transcription`
- **Done 2026-12-17.** Full suite locally: 144 passed, 1 skipped (T6), 5 deselected. Migration `21954f26eb32` on the dev database: `alembic upgrade head`, then `alembic check` reports no new operations. The CHECK is `check_ingestion_status` (`op.create_check_constraint`, autogenerate doesn't detect it). `downgrade()` re-adds `context` NOT NULL without a default on purpose: with stored batches it fails and rolls back instead of losing segments silently. `/upload` is split into `to_stored_segments`, `store_batch_transcription` (keyword-only parameters) and `iword_detection`; `received_at` is aware UTC, the transcription timer stays naive (never stored). Two spec 003 fixtures in `tests/test_auth.py` changed: `transcribes_hola` returns segments with `start`/`end`; `committed_rows` also deletes the user's batches (otherwise the user can't be deleted and the leftover rows break later tests).

### T4. `build_chunks()`
- **Closes:** AC-3.1 (chunking rules), AC-3.3 (batch times), AC-3.4 · **Depends on:** nothing (pure code).
- **Steps:**
  - `app/ingestion.py`: `TimedSegment`, `Chunk`, `build_chunks()`, and the batch adapter (seconds → int ms) (plan section 5.1).
  - Unit tests first, one per case: no segments; only `"..."` or empty segments; one segment; boundary at or after 30 s; one segment of overlap; a single segment longer than 30 s (no endless repeat); a short last chunk; ms rounding.
- **Done when:** the unit tests pass without Docker (`python -m pytest tests\test_ingestion.py `).
- **Commit:** `feat(ingestion): split segments into 30-second chunks`
- **Done 2026-12-18.** 13 unit tests in `tests/test_ingestion.py`, no Docker (the `-k build_chunks` filter first written here selected none: the classes are `TestBuildChunks...`). Full suite locally: 157 passed, 1 skipped (T6), 5 deselected. The batch adapter is `batch_to_segments()`; its input is the stored form (float seconds, `to_stored_segments`), not Whisper's strings, and it rounds (`2.01 * 1000` is `2009.999...`). Two rules decided (plan section 5.1): a chunk after the first holds the overlap plus at least one new segment, and only a new segment can end it (a long overlap segment never makes a chunk alone; no chunk of only the overlap at the end); whitespace-only text counts as empty. Extra test beyond the list: a source ending in invalid segments right after a boundary gives no overlap-only chunk and no `"..."` in the text.

### T5. Ingest batch transcriptions
- **Closes:** AC-3.1, AC-3.5 (status; retry comes in T9) · **Depends on:** T2, T3, T4.
- **Steps:**
  - Tests first (with `fake_embedder`): after `/upload`, one `trcpt_embedding` row per chunk with text, times, `batch_id` and vector, status `done`; embedder raising → status `failed`, transcription kept, response still 200; ingesting twice leaves no duplicate chunks.
  - `ingest_batch(db, embedder, batch)` (plan section 5.3): delete old chunks, insert, status and `ingestion_attempts` in one transaction; on error roll back, `failed`, attempts + 1.
  - `/upload`: after storing, `await asyncio.to_thread(...)` with its own `SessionLocal()` (plan section 5.3).
- **Done when:** new tests pass; one `/upload` of `vanilla.wav` against the dev database creates chunks (checked with `psql`).
- **Commit:** `feat(ingestion): embed batch transcriptions after storing them`
- **Done 2026-12-19.** Full suite locally: 166 passed, 1 skipped (T6), 5 deselected. `ingest_batch(db, embedder, batch_id)` takes the id, not the row, so the thread loads the row with its own session; `/upload` calls it through `asyncio.to_thread(ingest_batch_in_own_session, ...)`, which opens `SessionLocal()`. If the database itself fails during the recovery, the error is raised (only embedding failures become `failed`). Decided: a batch with no valid segment does not call the embedder (still `done`, old chunks still deleted). Test fixtures in `conftest.py`: `ingestion_on_test_db` patches `main.SessionLocal` with a `sessionmaker` on `db_session`'s connection (`create_savepoint`), so the thread sees the uncommitted batch and the rollback still cleans up; `app_embedder` puts the fake on `app.state` (`raising=False`); `ingesting_client` = `api_client` + both. Patching `main.get_db` does nothing: `Depends(get_db)` keeps the function object from import time (use `dependency_overrides`). `transcribing_client` also uses `ingestion_on_test_db`; the T3 `/upload` tests and `test_upload_detection_uses_request_session` moved to `ingesting_client`; `committed_rows` deletes the batches' chunks first. Dev database (compose, `docker compose up -d --build`): two `/upload`s of `vanilla.wav` gave status `done`, 1 attempt, one chunk each (0-22000 ms, 384 dimensions); no OOM. The T3 batch from 2026-12-17 stays `pending` until the retry (T9).

## Block C: real-time sessions

### T6. Real-time sessions in the database
- **Closes:** AC-2.1, AC-2.2, AC-2.3 (without ingestion, T8), AC-2.4, AC-2.5, AC-2.8, AC-2.9, AC-5.2 (6 of 6), AC-6.1 (second migration) · **Depends on:** T3.
- **Steps:**
  - Tests first (`tests/test_sessions.py`): create stores the row; each `/broadcast` stores one `realtime_transcription` row; close returns the texts in received order and sets `closed_at`; 404 / 403 from the database; `/broadcast` and `/cerrarRTsession` on a closed session → 409, nothing stored; restart (new `TestClient` with `with`) keeps the session usable.
  - Models: `RealTimeSession` changed, `RealTimeTranscription` new (plan section 2.1). Migration "real-time sessions in the database" (plan section 2.2: no guard) and a `downgrade()`.
  - `app/sessions.py`: `get_owned_session()`, `close_session()` (idempotent, plan section 4.3). Endpoints as in plan section 4.2 (lock, transcribe without the lock, lock again before storing).
  - Delete `sesiones` and `check_session_owner`; `transcribing_client` no longer empties `main.sesiones`.
  - Rewrite the last test skipped with "spec 005" (`tests/test_fastapi.py:122`) with the token in the header.
- **Done when:** new tests pass; no test is skipped with "spec 005"; migration checks; `grep sesiones app` finds nothing.
- **Commit:** `feat(sessions): keep real-time sessions in the database`
- **Done 2026-12-20** (`8187742`): 10 tests in `tests/test_sessions.py`; full suite 177 passed, 0 skipped, 5 deselected. Notes:
  - Migration `9b48b92d96bf`, autogenerated against the dev database and applied there; the CHECK constraint `check_rt_ingestion_status` added by hand in both directions. It replaces a hand-written first version (`11f14ee0690e`, never applied). The downgrade drops `realtime_transcription` with its rows (no guard, decided 2026-12-20).
  - `get_owned_session(..., lock=True)` does the owner check and the `SELECT ... FOR UPDATE` in one query, with `populate_existing()` so the object gets the row read under the lock.
  - `test_broadcast_after_close_rejected` (spec 004) now expects 409, not 404: a closed session stays in the database.
  - `full_transcription` joins segment texts with spaces (before: no separator, so sentences ran together).
  - The expiry code in `/broadcast` is removed with the dict; T7 brings expiry back from the database.
  - `sqlalchemy_json` is no longer imported anywhere; remove it from `requirements.txt` in T13.
  - English (2026-12-20): the error messages of the session endpoints, `/broadcast` and `/upload` (tests updated), and the variable, comment and function names in `/broadcast`, `/upload` and `iword_detection()`. Endpoint paths and response keys stay as they are (spec 005 section 2, out of scope). `user_headers` moved to `conftest.py`, shared by `test_fastapi.py` and `test_sessions.py`.
  - 2026-12-20 (in T7): `test_no_sessions_in_memory` (AC-2.9) deleted. AC-2.9 was checked once with `grep sesiones app`; a criterion about removed code gets no permanent test (constitution v4.3.0).

### T7. Expiry and the sweeper
- **Closes:** AC-2.6, AC-2.7, the `timedelta(RTSESSION_EXP)` bug · **Depends on:** T6.
- **Steps:**
  - Tests first, with a fixed `now`: `session_deadline()` from the last request, or from creation with none; `close_expired_sessions()` closes only sessions past the deadline, with `closed_at` = deadline; a request to an expired open session closes it and gets 409; the sweeper's first pass runs at startup; a failing pass doesn't stop the loop.
  - `app/sessions.py`: `session_deadline()`, `close_expired_sessions()`, `sweep_forever()` (plan sections 4.1, 4.3), `timedelta(seconds=RTSESSION_EXP)`.
  - `lifespan`: start the task, keep it on `app.state.sweeper`; after `yield`, cancel and await it.
- **Done when:** new tests pass; with `RTSESSION_EXP` lowered by hand in `app/main.py` (not committed), a session left idle is closed by the sweeper (seen in the database), then the value is restored.
- **Commit:** `feat(sessions): close expired sessions in a background task`
- **Done 2026-12-20:** 6 new tests in `tests/test_sessions.py` (and the AC-2.9 test deleted, see T6); full suite 183 passed, 0 skipped, 5 deselected. Notes:
  - `app/sessions.py`: `RTSESSION_EXP` (moved from `main.py`) and `SWEEP_INTERVAL_SECS`; `session_deadline()`, `close_if_expired()`, `require_active()` (commits the close before its 409, otherwise `get_db`'s rollback would undo it), `close_expired_sessions(db, now)` (returns the closed ids for T8; locks each candidate and reads its deadline again before closing; one commit per session), `sweep_forever(sweep, interval_secs)` (the pass is injected, so a test can make it fail).
  - `main.py`: `sweep_once()` opens its own `SessionLocal()` (worker thread); `lifespan` keeps the task on `app.state.sweeper`, cancels and awaits it at shutdown. `/broadcast` checks expiry at `received_at`; the second check (after Whisper) only checks "closed", because storing the request moves the deadline.
  - `/cerrarRTsession` on an expired session answers 409 after closing it at its deadline, as spec AC-2.7 says. Plan section 4.2 said it would return the texts; the plan now follows the spec.
  - `transcribing_client` and `restartable_app` replace `sweep_once` with a no-op: the sweeper thread would share `db_session`'s connection with the requests.
  - `alembic/env.py`: `fileConfig(..., disable_existing_loggers=False)`. When `pg_engine` migrates inside the pytest process, `fileConfig` disabled every logger that already existed, so the sweeper's error log never showed (found by the log test).
  - Checked on the dev database: no value lowered; an `rt_session` row inserted with `created_at` 2 hours ago was closed by the sweeper's first pass at API startup, `closed_at` = `created_at` + 1 h. Row deleted afterwards.

### T8. Ingest sessions at close
- **Closes:** AC-3.2, AC-3.3 (session times), AC-2.3 (ingestion part) · **Depends on:** T5, T7.
- **Steps:**
  - Tests first: the session adapter adds each request's offset (`received_at − created_at`, ms) to its segments; a closed session with several requests gives chunks spanning requests, with the `session_id`; closing by the sweeper also ingests; status `done` / `failed` as for batches.
  - `ingest_session()`; called after `/cerrarRTsession` (in a thread) and by `close_expired_sessions()`.
  - One end-to-end test with the real `tiny` model: a session of several requests from a fixture, closed, chunks stored.
- **Done when:** new tests pass.
- **Commit:** `feat(ingestion): embed real-time sessions when they close`
- **Done 2026-12-20:** 10 new tests (`test_ingestion.py`: 3 for the adapter, 4 for `ingest_session()`; `test_sessions.py`: 3), plus ingestion checks in the expired-close tests and in `test_realtime_session_flow` (real `tiny` model, so Whisper runs once for spec 004 and 005); full suite 193 passed, 0 skipped, 5 deselected. Notes:
  - `session_to_segments(created_at, [(received_at, segments), ...])` reuses `batch_to_segments()` and shifts each request by its offset, rounded to whole ms.
  - `ingest_session()` repeated the steps of `ingest_batch()`. Merged afterwards (2026-12-20, Marco's decision) into `ingest(db, embedder, source)` with `BatchSource` / `SessionSource` (Strategy, plan section 7); `main.py` has one `ingest_in_own_session()`. Same 193 tests pass.
  - Ingestion runs wherever a session closes: after the commit in `/cerrarRTsession`; between the close and the 409 when a request finds an expired session (`/broadcast` through `asyncio.to_thread`, `/cerrarRTsession` directly); and in `sweep_once(embedder)` for each session the pass closed. Each time with its own `SessionLocal()` (plan section 5.3).
  - `/cerrarRTsession` is a plain `def`, which FastAPI runs in a worker thread, so it calls the ingestion directly; plan section 5.3 said "through `asyncio.to_thread`", which only `/broadcast` (async) needs.
  - `require_active()` (T7) removed: the ingestion has to run between the close and the 409, and it needs the embedder, which `sessions.py` doesn't know. The endpoints call `close_if_expired()` and `require_open()` themselves.
  - The embedder is read from `app.state` only where ingestion runs, so 403/404/409 answers don't need it. Tests whose session gets closed use `ingesting_client` (fake embedder, `SessionLocal` on the test database). `chunk_rows()` takes `session_id=` too.

### T9. Retry failed ingestion (not done: moved to spec gap G5, 2026-12-20)
- **Why not:** decided 2026-12-20 to finish the project by mid-January 2027. A failed ingestion keeps its transcription and its `failed` status, so a retry can be added later without a migration. The steps below stay as the starting point.
- **Closes:** AC-3.5 (retry) · **Depends on:** T8.
- **Steps:**
  - Tests first, with a fixed `now`: `failed` sources are retried until `ingestion_attempts` = 4 (plan P2), then left alone; a batch `pending` for more than 10 minutes and a closed `pending` session are retried; a successful retry sets `done` and leaves no duplicate chunks.
  - `retry_ingestion(db, embedder, now)` (plan section 5.3); the sweeper calls it each pass.
- **Done when:** new tests pass.
- **Commit:** `feat(ingestion): retry failed ingestion from the sweeper`

## Block D: limits

### T10. Size limits
- **Closes:** AC-4.1, AC-4.3, G3 · **Depends on:** T3, T6.
- **Steps:**
  - Tests first: `/upload` over 25 MB (30 MB since 2026-12-20) and `/broadcast` over 2 MB (10^6 bytes, plan P4) → 413, nothing stored, no decoding; a normal upload has `UploadFile.size` set; the OpenAPI descriptions mention the limits.
  - `app/limits.py`: constants and the check (plan section 3.1); `description=` on both endpoints.
  - Spec: G3 rewritten as "bytes are received and spooled to disk before the check" (plan section 3.1).
- **Done when:** new tests pass.
- **Commit:** `feat(limits): reject uploads over the size limit`
- **Done 2026-12-20:** 8 new tests in `tests/test_limits.py`; full suite 201 passed, 0 skipped, 5 deselected. Notes:
  - `app/limits.py`: `MAX_UPLOAD_BYTES`, `MAX_BROADCAST_BYTES`, `check_size(upload, limit)` (413 if over the limit or the size is unknown; exactly the limit is allowed). Called right after the `.wav` check, before `read()`. In `/broadcast` it comes after the owner check and before the expiry check, so an oversized request changes no session state.
  - `description=` on `/upload` and `/broadcast` (AC-4.3): it replaces the docstring in `/openapi.json`; the docstrings stay as notes for developers.
  - 2026-12-20, after T10: `/upload` limit raised to 30 MB (spec Q2); its memory is tested in T12.
  - Two spec 004 tests sent the whole `vanilla.wav` (over 2 MB) to `/broadcast` and got 413: they now send one real chunk, `CHUNK_WAV` (524 KB), as a client does.
  - Spec gap G3 rewritten: the bytes are still received and spooled to disk before the check.

### T11. Daily audio quota
- **Closes:** AC-4.2 · **Depends on:** T10.
- **Steps:**
  - Tests first, with a fixed `now`: a user at 59 min sending 2 min → 429, nothing stored, Whisper not called; batch and real-time minutes add up; yesterday's minutes don't count (UTC day); another user's minutes don't count.
  - `audio_used_today()` and the check in both endpoints, after decoding and before transcribing (plan section 3.2).
  - Spec: known gap for the two-requests race (plan section 3.2).
- **Done when:** new tests pass.
- **Commit:** `feat(limits): daily audio quota per user`
- **Done 2026-12-20:** 11 new tests in `tests/test_limits.py`; full suite 212 passed, 0 skipped, 5 deselected. Notes:
  - `app/limits.py`: `MINUTE_MS`, `DAILY_AUDIO_LIMIT_MS` (60 min); `start_of_utc_day(now)` (converts to UTC first); `audio_used_today(db, username, now) -> int` (two `SUM ... COALESCE 0` queries, real-time joined through `rt_session.username`); `check_quota(db, username, new_audio_ms, now)` raises 429, exactly the limit is allowed.
  - Called in `/upload` and `/broadcast` right after decoding, before the temp file and Whisper, with the request's `received_at` as `now`. In `/broadcast` the session lock is already released; a 429 leaves the session open.
  - AC-4.3: both OpenAPI descriptions now also state the quota (60 minutes, 429).
  - The endpoint tests seed 50 ms below the limit and send 100 ms: 2 minutes of WAV would be over the 2 MB `/broadcast` limit and test the 413 instead.
  - Spec gap G6 added: the two-requests race (plan section 3.2).

## Block E: memory and close

### T12. Memory with both models
- **Closes:** AC-7.1, AC-7.2 · **Depends on:** T8.
- **Steps:**
  - `compose.yaml`: `memory: 2G` and `memswap_limit: 2G` (spec Q11).
  - Measure as in spec 004 T13 (swap off, `memory.peak` and `anon` from the cgroup, `docker inspect` for `OOMKilled`): idle with both models loaded, then `/upload` of `vanilla.wav` with ingestion.
  - Added 2026-12-20: also `/upload` of a WAV just under the 30 MB limit (spec Q2), e.g. 16 kHz mono 16-bit, about 15 minutes. Record the peak memory, the time taken and whether it fits the 2 GiB target. The decoding keeps several copies of the audio at once, and the temp file counts against memory on Cloud Run (constitution section 2). If it doesn't fit, lower the limit and update AC-4.1.
  - `docs/architecture.md` section 10: the numbers against the 2 GiB target.
- **Done when:** the measurement is recorded; no OOM kill.
- **Commit:** `chore(compose): 2 GiB without swap; measure memory with MiniLM`
- **Step 1 brought forward (2026-12-17):** after T2 the API sat at the 512 MiB limit right after startup, so `compose.yaml` got `memory: 2G` and `memswap_limit: 2G` then (checked: `memory.max` 2 GiB, `memory.swap.max` 0). Right after startup: `anon` 611 MiB, `file` 1022 MiB. The measurement is still to do here.
- **Done 2026-12-20:** measured and recorded in `docs/architecture.md` section 10. It fits, so the 30 MB limit and AC-4.1 stay. Notes:
  - Idle with both models: `anon` 577 MiB. `vanilla.wav` with ingestion: peak 695 MiB, 7.3 s. A 30 MB WAV (15.6 min, 16 kHz mono 16-bit): peaks 1083 to 1379 MiB over six runs, 74 to 82 s each, 33 chunks; about 951 MiB between requests, stable (no leak). No OOM kill, swap 0.
  - A fourth big upload by the same user got 429 (T11's quota, in the real app).
  - For spec 010: add about 60 MB of in-memory files on Cloud Run (still under 2 GiB); set a low request concurrency and check the request timeout with 1 vCPU.
  - The commit has no code change: `compose.yaml` already had the limits (step 1 above), so the commit is `docs:` instead of `chore(compose):`.

### T13. Close the spec
- **Closes:** AC-6.2, all · **Depends on:** T1-T12.
- **Steps:**
  - `specs/001-data-model/spec.md` and `docs/architecture.md` sections 2 and 3: the new tables, sessions in the database, ingestion.
  - Spec 005: traceability table ("Passes today?" with dates and evidence), known gaps updated, status Done.
  - `CLAUDE.md` current state; cheat sheet (sweeper check, `psql` queries for chunks).
  - Full suite locally and in CI; pull request description finished and marked ready.
- **Done when:** CI green; every row in the traceability table says Yes.
- **Commit:** `docs: close spec 005`
- **Done 2026-12-20** (locally; CI runs when the branch is pushed). Notes:
  - `specs/001-data-model/spec.md`: entities after spec 005 (dates and ingestion status, new entity 3.5 for real-time requests, `context` removed, embedding times in ms), AC-1.2 amended, Q2 answered.
  - `docs/architecture.md` sections 1, 2 and 3 describe the current pipelines (limits and quota, sessions in the database with the sweeper, ingestion); the agent section no longer mentions context labels.
  - Spec 005: status Done, every traceability row Yes with date and evidence. AC-2.9 checked again (`grep sesiones app`: nothing).
  - `sqlalchemy_json` removed from `requirements.txt` (no import left). `test_upload_over_25_mb_rejected` renamed `test_upload_over_30_mb_rejected` (the limit changed after T10).
  - Full suite 212 passed, 0 skipped, 5 deselected. Cheat sheet: chunk queries, memory commands, pip checks.
