# 005 — Storage and ingestion of transcriptions

- **Status:** Done 2026-12-20 (T1-T8, T10-T13; T9 moved to gap G5; every check in section 5 passes). Approved 2026-12-16
- **Phase:** 5
- **Issue / branch:** #9 · `005-ingestion` (the PR closes #9)
- **Last updated:** 2026-12-27 (spec 006 closed: its out-of-scope rows and G2 say how they were resolved); 2026-12-26 (ADR 0009, spec 006 T3b: embeddings with `multilingual-e5-small` instead of `all-MiniLM-L6-v2`, chunks of 45 s instead of 30 s; AC-3.1 and Q5 updated, the text of sections 1 to 3 keeps the original values); 2026-12-20 (T13: spec closed, traceability filled in; earlier the same day: automatic retry moved to G5, daily quota gap G6)
- **Related:** `docs/decisions/0002-store-each-realtime-request.md`, `docs/decisions/0007-deploy-the-api-on-cloud-run.md` (memory target), `specs/001-data-model/spec.md` (updated by this spec), `specs/003-security-fixes/spec.md` (AC-3.5, session ownership), `specs/constitution.md` (section 1 embeddings TODO, section 2 memory, section 5 persistence, ownership and upload limits), `docs/architecture.md` sections 2 and 3

> New work, not retroactive: section 3 describes the code **as it is now** (line numbers as of `2e638a7`),
> and section 4 describes what it must do when this spec is implemented.

---

## 1. Context

Today the API only returns transcriptions: `/upload` stores nothing, and real-time sessions live in an in-memory dict that is lost on restart (`000-vision.md` section 1). The first goal of the vision is that "a user's transcriptions are stored, so they can be used after the request that created them", and Phase 6 (`/ask`) needs those transcriptions cut into chunks with an embedding each, so vector search can find them.

The tables exist since Phase 1 (`specs/001-data-model`), but no endpoint writes to them. Several decisions were already taken for this spec: the received date-time on every stored transcription (2026-11-16), one row per real-time request in a new table (ADR 0002), and the open points listed in `CLAUDE.md` section 6. Constitution section 5 also requires upload limits (format, size per request, audio per user), whose values are defined "in the feature specs": this is the first spec that stores audio-derived data, so it defines them.

**Storing and ingesting are two different moments.** Storing keeps Whisper's output as soon as it exists (one row per `/upload`, one row per `/broadcast`), so nothing is lost on a restart. Ingesting reads what is stored, cuts it into chunks of about 30 seconds and embeds each chunk. A batch file is ingested right after it is stored; a real-time session is ingested when it closes (Q3), because a `/broadcast` request carries about 3 seconds of audio, too little context for a useful embedding.

**How a chunk keeps its time.** MiniLM embeds only the chunk's text. The chunk's start and end times and its source are stored in the same `trcpt_embedding` row, next to the vector; vector search finds the row, and the row brings its times along, so `/ask` (spec 006) can cite where and when something was said.

## 2. Scope

### In scope
- **Batch storage:** `/upload` stores its transcription in `batch_transcription`, with the owner and the date-time the request was received. The unused `context` column is dropped (Q8).
- **Real-time sessions in the database (ADR 0002):** `rt_session` keeps the session; a new table `realtime_transcription` stores each `/broadcast` result as soon as it is transcribed; ownership and expiry are read from the database, so sessions survive a restart. Expired sessions are closed by a background task (Q3, Q4). Fixes the `timedelta(RTSESSION_EXP)` bug (days instead of seconds).
- **Ingestion:** stored transcriptions are cut into chunks of about 30 s with one segment of overlap (Q5) and embedded with `all-MiniLM-L6-v2` (dimension 384) into `trcpt_embedding`; batch files after storing, sessions at close (Q3). An ingestion status per source allows a retry if embedding fails (Q10).
- **Upload limits** (constitution section 5, Q2): 30 MB per `/upload` request (25 MB until 2026-12-20), 2 MB per `/broadcast` request, 60 minutes of audio per user per day.
- **The `IWord.lastDetectedBy` bug** (default `0` on a foreign key to `users.username`), and the 6 tests skipped with "spec 005".
- **Schema for the stored data:** `timestamptz` in UTC for the new date-times; `JSONB` for Whisper's segments, with `start`/`end` stored as numbers (Q6); chunk times in milliseconds (Q7).
- Pinning `sentence-transformers` in constitution section 1 (fills the TODO; MINOR amendment).
- The local memory limit mirrors ADR 0007: `compose.yaml` goes from `512M` to `2G` with no swap (Q11); memory is measured with Whisper and MiniLM loaded.

### Out of scope
| Item | Where it goes |
|---|---|
| `/ask`, vector search, retrieval isolation, the LLM | `006-ask`. **Done 2026-12-27** (its R2 to R6) |
| Citing the exact segment inside a chunk: the chunk's range (about 30 s) finds it, then the stored segments in that range give the phrase and its time (a few seconds) | `006-ask` (the data is stored by R1-R3). **Decided there not to do it** (its Q2): a citation covers the chunk's whole range, about 45 s since ADR 0009 |
| Endpoints to list or read stored transcriptions (Q9) | `006-ask`. **Listing done** (`GET /transcriptions`, its R8); reading a source's full text is not planned (its Q13) |
| Queries by session and time range, without vector search (e.g. "what was said between 10:00 and 10:15") | `007-agent`. **Decided there not to do it for now** (its Q5): it filters by day and by recording, not by a time inside the recording |
| Ingesting a session while it is open (incremental chunks) | Not planned: asking before close is a non-goal (`000-vision.md` section 5) |
| Running transcription or ingestion in a separate worker process | Not planned: spec 009 was cut on 2026-12-20 (one Cloud Run instance with 2 GiB, ADR 0007; ingestion already runs in a thread) |
| Retrying failed or stuck ingestion automatically | Not planned for now: G5 |
| Deleting transcriptions | Not planned (constitution section 5, Retention) |
| Deploying | `010-readme-cd` (ADR 0007) |
| An absolute maximum lifetime for real-time sessions: a session lasts while it is used, and the daily quota (AC-4.2) bounds it | Not planned (Q4) |
| A daily cap on uploaded bytes (only per request, AC-4.1) | Not planned (Q2) |
| Renaming the existing Spanish endpoints (`/crearRTsession`, `/cerrarRTsession`) and response keys | Not planned. The error messages of the session endpoints and the two shared with `/upload` (non-`.wav` file, audio that can't be decoded) are in English since 2026-12-20 (T6) |

## 3. Components (current state)

### 3.1 `/upload` (`app/main.py:246`)
Validates `.wav`, converts to 16 kHz mono PCM, saves a temp file in `./temp_audio`, transcribes through the worker queue, deletes the file, optionally detects important words, and returns the transcription. Nothing is stored except important-word logs. No size limit: the whole file is read into memory (`await uploaded_file.read()`).

### 3.2 Real-time sessions (`app/main.py:111-240`)
- `sesiones = {}` (`:48`) holds every open session: owner `username`, an inactivity deadline (ISO string) and the list of Whisper outputs.
- `/crearRTsession` (`:111`) creates an id `"<random>#<username>"` and the dict entry. `/cerrarRTsession` (`:145`) joins the texts, deletes the entry and returns the full text. `check_session_owner` (`:130`) gives 404 for an unknown session and 403 for another user's (spec 003 AC-3.5).
- `/broadcast` (`:158`) renews the deadline with `timedelta(RTSESSION_EXP)` (`:170`), which is **3600 days**, not seconds (`RTSESSION_EXP = 3600`, `:33`); a request after the deadline closes the session and returns its contents.
- A restart loses every open session and its transcriptions.

### 3.3 Whisper output
`generar_transcripcion` returns a list of segments `{"start": "0.00", "end": "2.40", "text": "..."}`: `start`/`end` are **strings** with two decimals, counted **from the start of the audio Whisper received** (the whole file for `/upload`, the ~3 s request for `/broadcast`). Segments judged invalid get the text `"..."` (`es_segmento_valido`).

### 3.4 Tables (`app/models.py`, spec 001)
- `rt_session`: `id`, `session_id` (unique), `username` FK, `exp_date` (`DateTime` without time zone, default `datetime.now`), `transcription` (`JSON`). ADR 0002 removes the last two.
- `batch_transcription`: `id`, `batch_id` (unique), `context` (**NOT NULL**, purpose unknown, dropped by Q8), `username` FK, `transcription` (`JSON`). No date-time.
- `trcpt_embedding`: `embedding Vector(384)`, `text`, `start_time` and `end_time` (**Integer**), `session_id` XOR `batch_id` (`check_one_source`). No index on the vector.
- `iwords.lastDetectedBy`: `ForeignKey("users.username")`, `default=0` (`:29`): inserting an `IWord` without it fails unless a user `"0"` exists. Passing `None` is not enough (SQLAlchemy then applies the default; `null()` is needed).

### 3.5 Embeddings
`sentence-transformers` is not installed; constitution section 1 has a TODO for its version. The model `all-MiniLM-L6-v2` maps text to 384 dimensions; it was trained on inputs of up to 128 word pieces, and longer input is cut at 256 by default ([model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)).

### 3.6 Memory
`compose.yaml` limits the API to `512M`. ADR 0007 sets the deployment target at 2 GiB per instance. The last measurement (Whisper only) was more than 480 MiB anonymous memory while transcribing (`docs/architecture.md` section 10).

## 4. Requirements and acceptance criteria

### R1. Batch transcriptions are stored
**As** a user, **I want** my uploaded transcriptions stored, **so that** I can use them after the request (vision goal 1).

- **AC-1.1** WHEN `/upload` transcribes a file successfully, THE API SHALL store one `batch_transcription` row with a new unique `batch_id`, the requesting user's `username`, the date-time the request was received (`timestamptz`, UTC), the audio duration, and Whisper's segments (`JSONB`, `start`/`end` as numbers), and SHALL return the `batch_id` in the response.
- **AC-1.2** IF transcription fails, THEN THE API SHALL store no `batch_transcription` row.
- **AC-1.3** WHEN the row is stored, THE stored segments SHALL have the same texts and times as the segments returned to the client.
- **AC-1.4** THE `batch_transcription.context` column SHALL no longer exist (Q8).

### R2. Real-time sessions are stored as they happen (ADR 0002)
**As** a user, **I want** my real-time session kept in the database, **so that** a restart doesn't lose it.

- **AC-2.1** WHEN a user calls `/crearRTsession`, THE API SHALL store an `rt_session` row with the `session_id`, the user's `username` and the creation date-time (UTC), and SHALL return the `session_id`.
- **AC-2.2** WHEN `/broadcast` transcribes a request, THE API SHALL store one `realtime_transcription` row linked to the session, with the date-time the request was received (UTC), the audio duration and Whisper's segments (`JSONB`), before responding. Each such request renews the session's inactivity deadline (sliding expiration, Q4).
- **AC-2.3** WHEN the owner calls `/cerrarRTsession` on an open session, THE API SHALL record the close date-time, return the full transcription built from the stored rows in the order they were received, and ingest the session (R3).
- **AC-2.4** IF `/broadcast` or `/cerrarRTsession` names a session that does not exist, THEN THE API SHALL answer 404; IF the session belongs to another user, THEN 403 (spec 003 AC-3.5, now checked against `rt_session.username`).
- **AC-2.5** IF `/broadcast` names a closed session, THEN THE API SHALL answer 409 Conflict and store nothing (Q4).
- **AC-2.6** WHILE the API is running, a background task SHALL close every open session whose last request (or creation, if it has none) is older than `RTSESSION_EXP` **seconds**, with the close date-time = that last date-time + `RTSESSION_EXP`, and ingest it; the task SHALL also run once at startup, so sessions that expired while the API was down are closed (Q3, Q4).
- **AC-2.7** IF a request touches a session that has expired but is not closed yet, THEN THE API SHALL close it as in AC-2.6 first, and then answer as for a closed session.
- **AC-2.8** WHEN the API restarts, THE open sessions and their stored requests SHALL still be usable.
- **AC-2.9** THE `sesiones` in-memory dict SHALL no longer hold transcriptions or deadlines (constitution section 5, Persistence).

### R3. Stored transcriptions are chunked and embedded
**As** a user, **I want** my transcriptions cut into searchable chunks, **so that** `/ask` (spec 006) can find the right fragment and say when it was said.

- **AC-3.1** WHEN a batch transcription is stored, THE API SHALL ingest it: split its segments into chunks of whole segments of about 45 s (a chunk ends at the first segment boundary at or after 45 s; 30 s until ADR 0009), each chunk after the first starting with the last segment of the previous one (overlap of one segment, Q5), and store one `trcpt_embedding` row per chunk with the chunk text, its start and end time, the `batch_id`, and the `multilingual-e5-small` embedding of the text (ADR 0009).
- **AC-3.2** WHEN a real-time session is closed (AC-2.3, AC-2.6), THE API SHALL ingest it the same way, over all its requests in received order, with the `session_id`.
- **AC-3.3** THE chunk's `start_time` and `end_time` SHALL be integers in **milliseconds from the start of the source** (Q7): for a batch, Whisper's times; for a session, each segment's time plus its request's offset, `received_at − rt_session.created_at`. (The real date-time of a session chunk is `created_at` plus its offset, accurate to about a second, since `received_at` includes network and processing delay.)
- **AC-3.4** Segments whose text is `"..."` (invalid, section 3.3) or empty SHALL NOT be embedded; a source with no valid segment produces no chunk.
- **AC-3.5** Each batch and each session SHALL have an ingestion status (pending, done, failed). IF embedding fails, THEN THE transcription SHALL stay stored, its status SHALL be "failed", and the endpoint SHALL still answer with the transcription (Q10). Retrying a failed ingestion is not part of this spec (G5).
- **AC-3.6** THE embedding model SHALL be loaded once at startup, like Whisper (spec 003 AC-6.2), not per request.

### R4. Upload limits (constitution section 5, Q2)
**As** the operator, **I want** limits on what each user can upload, **so that** one user can't exhaust memory or storage.

- **AC-4.1** IF a request to `/upload` is larger than **30 MB**, or a request to `/broadcast` is larger than **2 MB**, THEN THE API SHALL answer 413 and store nothing.
- **AC-4.2** IF a request would take a user over **60 minutes of audio in the current UTC calendar day** (batch and real-time together, measured from the decoded audio's duration), THEN THE API SHALL answer **429** and store nothing.
- **AC-4.3** THE limits SHALL be stated in the endpoints' descriptions (OpenAPI).
- **AC-4.4** IF the file is not `.wav`, THEN THE API SHALL answer 400 (already true, spec 004 AC-4.2).

### R5. `IWord.lastDetectedBy` has no fake default
- **AC-5.1** WHEN an admin adds important words with `/addIWordsCsv`, THE words SHALL be stored with no `lastDetectedBy` (NULL) when nobody has detected them yet.
- **AC-5.2** The 6 tests skipped with "spec 005" SHALL run (rewritten with header tokens) and pass.

### R6. Schema and documentation
- **AC-6.1** THE schema changes SHALL be made by Alembic migrations, reviewed by hand (constitution section 3), and `alembic upgrade head` SHALL work on an empty database and on the current one.
- **AC-6.2** WHEN this spec is done, `specs/001-data-model/spec.md` and `docs/architecture.md` sections 2 and 3 SHALL describe the new model (constitution section 3).
- **AC-6.3** THE `sentence-transformers` version SHALL be pinned in `requirements.txt` and constitution section 1.

### R7. Memory with both models
- **AC-7.1** `compose.yaml` SHALL limit the API to 3 GiB with no swap (`memswap_limit` equal to the memory limit), mirroring ADR 0007 (Q11). (2 GiB until 2026-12-31: spec 007 AC-7.3 found it too tight.)
- **AC-7.2** WHEN Whisper and MiniLM are loaded, THE peak memory while transcribing and ingesting `vanilla.wav` SHALL be measured without swap (method of spec 004 T13) and recorded in `docs/architecture.md` section 10, against the 2 GiB target.

## 5. Traceability
Test names are chosen in `tasks.md`; this column says what each test checks.

| Criterion | How it is checked (test or command) | Passes today? |
|---|---|---|
| AC-1.1 | Test: `/upload` of a fixture stores one row with owner, `received_at` (UTC), duration, numeric segments; the response has the `batch_id` | Yes (2026-12-20: `test_upload_stores_batch`, `test_upload_stores_numeric_segments`, `test_each_upload_gets_its_own_batch_id` in `test_fastapi.py`; `test_columns_after_upgrade` in `test_db.py`) |
| AC-1.2 | Test: transcription forced to fail, no `batch_transcription` row | Yes (2026-12-20: `test_failed_transcription_stores_no_batch`) |
| AC-1.3 | Test: stored segments equal the returned segments (texts and times) | Yes (2026-12-20: `test_stored_segments_equal_returned`) |
| AC-1.4 | Test: the column is not in the inspected `batch_transcription` table after `alembic upgrade head` | Yes (2026-12-20: `test_columns_after_upgrade`) |
| AC-2.1 | Test: `/crearRTsession` stores the row with `username` and creation date-time | Yes (2026-12-20: `test_create_stores_session`) |
| AC-2.2 | Test: each `/broadcast` stores one `realtime_transcription` row and moves the deadline forward | Yes (2026-12-20: `test_broadcast_stores_one_row_per_request`, `test_deadline_moves_with_each_request`) |
| AC-2.3 | Test: `/cerrarRTsession` sets the close date-time, returns the texts in received order, ingests the session | Yes (2026-12-20: `test_close_returns_texts_in_order_and_sets_closed_at`, `test_close_ingests_the_session`) |
| AC-2.4 | Tests: unknown session 404, other user's session 403, read from the database | Yes (2026-12-20: `test_owner_and_404_read_from_database`; spec 003's ownership tests also pass against the database) |
| AC-2.5 | Test: `/broadcast` on a closed session gives 409, no new row | Yes (2026-12-20: `test_broadcast_on_closed_session_rejected`, `test_closed_during_transcription_stores_nothing`) |
| AC-2.6 | Tests: the close step closes only sessions idle longer than `RTSESSION_EXP` seconds, with close = last + `RTSESSION_EXP`; it runs at startup | Yes (2026-12-20: `test_close_expired_sessions_closes_only_idle_ones`, `test_sweeper_first_pass_runs_at_startup` and 4 more in `test_sessions.py`) |
| AC-2.7 | Test: a request to an expired, open session closes it and gets 409 | Yes (2026-12-20: `test_broadcast_to_expired_session_closes_it`, `test_close_of_expired_session_rejected`) |
| AC-2.8 | Test: a session created, then a new app instance (restart), then `/broadcast` and `/cerrarRTsession` work | Yes (2026-12-20: `test_session_survives_restart`) |
| AC-2.9 | Checked once in T6 (`grep sesiones app` found nothing); no permanent test (constitution v4.3.0: removed code) | Yes (2026-12-17, T6: `grep sesiones app` found nothing; checked again 2026-12-20) |
| AC-3.1 | Unit tests of the chunker (boundary at or after the target size, 45 s by default, one-segment overlap) and a test of batch ingestion rows | Yes (2026-12-20: the chunker tests in `test_ingestion.py`, `test_upload_ingests_the_batch` and the embedding tests, 14 in all) |
| AC-3.2 | Test: a closed session spanning several requests produces chunks across requests, with the `session_id` | Yes (2026-12-20: `test_chunks_span_requests_with_the_session_id`, `test_close_ingests_the_session`, `test_sweep_once_ingests_the_sessions_it_closes`) |
| AC-3.3 | Unit tests: batch times in ms; session times = segment time + request offset | Yes (2026-12-20: `test_stored_segments_become_timed_segments_in_ms`, `test_each_request_is_shifted_by_its_offset` and 4 more) |
| AC-3.4 | Unit test: `"..."` and empty segments skipped; only invalid segments gives no chunk | Yes (2026-12-20: `test_only_invalid_segments_give_no_chunk` and 6 more in `test_ingestion.py`) |
| AC-3.5 | Tests: status `done` after ingestion; embedding forced to fail gives `failed`, transcription kept, endpoint still answers | Yes (2026-12-20: `test_upload_ingests_the_batch`, `test_upload_answers_200_when_embedding_fails` and 11 more; also seen in the real app in T12: `ingestion_status` done) |
| AC-3.6 | Test: the model loader is called once across several requests | Yes (2026-12-20: `test_model_is_e5_small`, `test_load_embedder_uses_env_folder`, `test_load_embedder_default_folder`) |
| AC-4.1 | Tests: `/upload` over 30 MB and `/broadcast` over 2 MB give 413, nothing stored | Yes (2026-12-20: `test_upload_over_30_mb_rejected`, `test_broadcast_over_2_mb_rejected` and 4 more in `test_limits.py`) |
| AC-4.2 | Test: a user near 60 minutes in the current UTC day gets 429, nothing stored; the previous day does not count | Yes (2026-12-20: `test_upload_over_quota_429`, `test_broadcast_over_quota_429` and 7 more in `test_limits.py`; in the real app in T12, a fourth 15.6-minute upload got 429) |
| AC-4.3 | Test: the OpenAPI descriptions of `/upload` and `/broadcast` mention the limits | Yes (2026-12-20: `test_limits_in_openapi`, `test_quota_in_openapi`) |
| AC-4.4 | Existing test (spec 004 AC-4.2) | Yes |
| AC-5.1 | Test: `/addIWordsCsv` stores words with `lastDetectedBy` NULL | Yes (2026-12-20: `test_admin_add_iWords`) |
| AC-5.2 | `python -m pytest -v`: no test skipped with "spec 005" | Yes (2026-12-20: full suite 212 passed, 0 skipped, 5 deselected benchmarks) |
| AC-6.1 | `alembic upgrade head` on an empty database (test fixture) and on the dev volume | Yes (2026-12-20: `test_alembic_downgrade`, `test_check_alembic`, `test_columns_after_upgrade` on an empty database; the dev database is at head `9b48b92d96bf`) |
| AC-6.2 | Review of `specs/001-data-model/spec.md` and `docs/architecture.md` sections 2 and 3 | Yes (2026-12-20, T13: spec 001 sections 2, 3, AC-1.2 and Q2; `docs/architecture.md` sections 1, 2, 3) |
| AC-6.3 | Review of `requirements.txt` and constitution section 1 | Yes (2026-12-17, T2: `sentence-transformers==6.3.0` and `transformers==5.27.1` in `requirements.txt` and constitution section 1) |
| AC-7.1 | Review of `compose.yaml`; `docker inspect` shows the 2 GiB limit and no swap | Yes (2026-12-20: `docker inspect` shows `Memory` and `MemorySwap` both 2147483648; in the container `memory.max` 2 GiB, `memory.swap.max` 0; 3 GiB since 2026-12-31, checked in a container with the same settings: `memory.max` 3221225472, `memory.swap.max` 0) |
| AC-7.2 | Measurement as in spec 004 T13, recorded in `docs/architecture.md` section 10 | Yes (2026-12-20, T12: idle 577 MiB, `vanilla.wav` peak 695 MiB, 30 MB upload peak 1379 MiB, no OOM kill; `docs/architecture.md` section 10) |

## 6. Known gaps
- **G1.** Ingestion inside the request makes `/upload` and `/cerrarRTsession` slower (MiniLM on CPU). No worker is planned (spec 009 was cut on 2026-12-20).
- **G2.** No vector index on `trcpt_embedding.embedding`. With few rows an exact scan is fine; an index (HNSW) can come later if search is slow (spec 006 kept the exact scan, its G3) ([pgvector: indexing](https://github.com/pgvector/pgvector#indexing)).
- **G3.** The size limit (AC-4.1) is checked before the endpoint reads the file, but the bytes are already received and spooled to disk by Starlette (at most 1 MB in memory) before the check (rewritten in T10, plan section 3.1). Rejecting them while they stream in would need a middleware that counts the body; on Cloud Run, the platform limits the request size first.
- **G4.** Chunk size and overlap (Q5) and the limits (Q2) are first guesses, to be tuned with RAGAS (spec 008) and real use.
- **G5.** No automatic retry (decided 2026-12-20, to finish the project by mid-January 2027): a source whose ingestion failed, or that stayed `pending` because the process died, keeps its transcription but has no chunks until it is ingested again by hand. The design is ready in `plan.md` section 5.3 and `tasks.md` T9 (`ingestion_attempts` already exists, and ingestion is idempotent).
- **G6.** The daily audio quota (AC-4.2) is checked before transcribing and counted from the stored rows, so two requests of one user at the same moment can both pass the check and go a little over 60 minutes (check-then-act race, added in T11, plan section 3.2). Accepted: the quota protects resources and bills nobody. A per-user lock or an atomic counter would close it.

## 7. Open questions

All answered 2026-12-15.

- **Q1. One spec or two?** **Answered: (a)** one spec, tasks ordered storage → sessions → ingestion → limits. The vision defines Phase 5 as both, and one PR per phase keeps the process light.
- **Q2. Upload limits.** **Answered:** Claude's suggestion, to be tuned later: 25 MB per `/upload` request, 2 MB per `/broadcast` request, 60 minutes of audio per user per UTC calendar day, 429 when the quota is exceeded (it is temporary: the user can retry the next day). 2026-12-16: a daily bytes cap next to the duration quota was considered and rejected: Whisper's CPU cost follows duration, since every file is converted to 16 kHz mono and processed in 30 s windows ([OpenAI: Whisper](https://openai.com/index/whisper/)); bytes cost upload and decoding, which the per-request limits already bound (only uncompressed `.wav` is accepted, so bytes and duration stay close). 2026-12-20 (after T10): `/upload` raised to **30 MB**, the most that fits under Cloud Run's 32 MiB HTTP/1 request limit ([Cloud Run quotas](https://docs.cloud.google.com/run/quotas)) with room for the multipart overhead; 100 MB was considered and rejected, because Cloud Run would refuse it before the app. Memory with a 30 MB upload is measured in T12.
- **Q3. When is a real-time session ingested?** **Answered: (a) at close.** A `/broadcast` request carries about 3 s of audio (5-10 words): embedded alone it has too little context, and such chunks either never match or add noise to the results ([Pinecone: chunking strategies](https://www.pinecone.io/learn/chunking-strategies/)). At close, chunks of about 30 s can span requests. Expired sessions are closed and ingested by a background task, so ingestion does not depend on the client calling `/cerrarRTsession`. Rejected: (b) per request (poor chunks); (c) incremental 30 s chunks while the session is open (more complex, and searching an open session is a non-goal). Questions about a whole session or a time range don't need vector search: they are metadata queries (spec 007).
- **Q4. Closed and expired sessions.** **Answered:** 409 Conflict for `/broadcast` on a closed session: the session exists but its state does not allow the request ([RFC 9110, section 15.5.10](https://www.rfc-editor.org/rfc/rfc9110#section-15.5.10)). Not 410 Gone, which says the resource is no longer available ([section 15.5.11](https://www.rfc-editor.org/rfc/rfc9110#section-15.5.11)), while the closed session stays stored and readable. An expired session is closed automatically, with close date-time = last request + `RTSESSION_EXP`. 2026-12-16: the expiration is **sliding** (an idle timeout): every `/broadcast` renews the deadline, so a session lasts as long as it is used, and the close time only matters when the user forgets to close it. No absolute lifetime, unlike refresh tokens ([OWASP: session expiration](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html#session-expiration)); the daily quota bounds a session that never stops.
- **Q5. Chunk size.** **Answered:** about 30 s of whole segments, overlap of one segment. MiniLM was trained on up to 128 word pieces and cuts input at 256 (section 3.5); speech runs at roughly 130-160 words per minute (approximate, Claude's judgment), so 30 s is about 65-80 words, around 100 word pieces. The overlap keeps an idea that falls on a boundary whole in at least one chunk. Tuned with RAGAS in spec 008. **Changed 2026-12-26 to 45 s** after the retrieval evaluation (ADR 0009).
- **Q6. `JSONB` or `JSON`.** **Answered: `JSONB`**, with `start`/`end` stored as numbers. MiniLM only receives chunk text, so this is only about storage: `JSONB` is parsed once and stored in binary form, faster to query and indexable; `JSON` keeps the exact text, which is not needed here ([PostgreSQL: JSON types](https://www.postgresql.org/docs/current/datatype-json.html)).
- **Q7. Chunk times.** **Answered:** integers in milliseconds from the start of the source. For a batch, the recording date is unknown (only the upload date), so a relative time is true and an absolute one would be made up. For a session, Whisper restarts at 0 on every request and pauses between requests are not sent, so each request's offset comes from its received date-time. Milliseconds fit the `Integer` columns exactly (Whisper gives two decimals).
- **Q8. `batch_transcription.context`.** **Answered: dropped.** Vector search already finds the file a topic was talked about in, so a label would duplicate that; it would only add a filter ("only my meetings"), which nothing needs now. A nullable column can be added later if spec 007 needs one.
- **Q9. Reading stored transcriptions.** **Answered:** left to spec 006, to keep this spec smaller.
- **Q10. If embedding fails.** **Answered: (a)** keep the transcription, mark its ingestion "failed" for a retry. Losing a transcription because of a later step is worse, and the status also helps the worker in spec 009.
- **Q11. Local memory limit.** **Answered:** yes, `compose.yaml` mirrors ADR 0007 with 2 GiB and no swap (lesson from spec 004 T13: reproduce the target's constraints).
