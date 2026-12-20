# 005 — Plan: storage and ingestion of transcriptions

- **Status:** Approved 2026-12-16 (open points in section 10 answered). Next: `tasks.md`
- **Spec:** `specs/005-ingestion/spec.md` (approved 2026-12-16). This file is the **how**; it can change without changing the spec.
- **Last updated:** 2026-12-18 (section 5.1: two chunking rules decided in T4)

---

## 1. Target structure

```
app/
  embeddings.py    NEW  load_embedding_model(), Embedder protocol, embed_texts() (R3, AC-3.6)
  ingestion.py     NEW  build_chunks() (pure), ingest() with BatchSource / SessionSource, retry_ingestion() (R3)
  sessions.py      NEW  session deadline, close_session(), close_expired_sessions(), sweeper loop (R2)
  limits.py        NEW  size limits, audio duration, daily quota (R4)
  config.py        + get_embeddings_cache_dir() (optional, like get_whisper_cache_dir())
  models.py        BatchTranscription changed, RealTimeSession changed, + RealTimeTranscription,
                   IWord.lastDetectedBy without default
  main.py          endpoints call the modules above; `sesiones` dict deleted; lifespan loads MiniLM
                   and starts the sweeper
alembic/versions/  + "store batch transcriptions"  + "real-time sessions in the database"
tests/test_ingestion.py  NEW  chunker unit tests, ingestion and retry (fake embedder)
tests/test_sessions.py   NEW  R2 (sessions, expiry, sweeper) with a fake Whisper
tests/test_limits.py     NEW  R4
conftest.py        + fake_embedder fixture; transcribing_client also fakes load_embedding_model
compose.yaml       512M → 2G, memswap_limit 2G, cache volume for MiniLM (R7)
```

Why new modules instead of more code in `main.py`: `main.py` is already 630 lines of endpoints. Spec 003 moved auth to `app/auth.py` for the same reason (Single Responsibility, section 5). The new modules hold logic with no HTTP in it, so tests can call them directly, with a database session and a fake model, without a `TestClient`.

## 2. Data model and migrations (R1, R2, R5, AC-6.1)

### 2.1 Tables

**`batch_transcription`** (changed):

| Column | Type | Why |
|---|---|---|
| `id` | Integer PK | unchanged |
| `batch_id` | String, unique, not null | unchanged; `uuid4()` as text |
| `username` | FK `users.username`, **not null** (was nullable) | every batch has an owner (constitution section 5, ownership) |
| `received_at` | `DateTime(timezone=True)`, not null | AC-1.1; also the day of the quota (AC-4.2) |
| `audio_duration_ms` | Integer, not null | quota (AC-4.2) |
| `segments` | `JSONB`, not null (renamed from `transcription`, was `JSON`) | Q6; `start`/`end` as numbers |
| `ingestion_status` | String, not null, default `'pending'`, CHECK in (`pending`, `done`, `failed`) | AC-3.5 |
| `ingestion_attempts` | Integer, not null, default 0 | retry limit (section 2.6) |
| ~~`context`~~ | dropped | AC-1.4, Q8 |

**`rt_session`** (changed; ADR 0002 removes `exp_date` and `transcription`):

| Column | Type | Why |
|---|---|---|
| `id`, `session_id`, `username` | unchanged; `username` **not null** | owner check from the database (AC-2.4) |
| `created_at` | `DateTime(timezone=True)`, not null | AC-2.1; start of the session's time axis (AC-3.3) |
| `closed_at` | `DateTime(timezone=True)`, nullable | NULL = open; AC-2.3, AC-2.6 |
| `ingestion_status`, `ingestion_attempts` | as in `batch_transcription` | AC-3.5 |

**`realtime_transcription`** (new, ADR 0002):

| Column | Type | Why |
|---|---|---|
| `id` | Integer PK | |
| `session_id` | FK `rt_session.session_id`, not null | same key `trcpt_embedding` uses |
| `received_at` | `DateTime(timezone=True)`, not null | order, offset (AC-3.3), deadline (section 2.4) |
| `audio_duration_ms` | Integer, not null | quota |
| `segments` | `JSONB`, not null | AC-2.2 |

Index on `(session_id, received_at)`: the close, the deadline and the ingestion all read one session's rows in received order.

**Why the session deadline isn't a column:** ADR 0002 keeps `rt_session` to its identity and dates. The deadline is derived: `COALESCE(MAX(realtime_transcription.received_at), rt_session.created_at) + RTSESSION_EXP`. One source of truth, so a stored deadline can never disagree with the stored requests (my judgment; the cost is one aggregate per check, over a few hundred rows at most).

**Ingestion status as `String` + CHECK, not a PostgreSQL `ENUM`:** adding a value to an `ENUM` later needs `ALTER TYPE` by hand, which Alembic's autogenerate does not detect ([Alembic: what autogenerate detects](https://alembic.sqlalchemy.org/en/latest/autogenerate.html#what-does-autogenerate-detect-and-what-does-it-not-detect)). A CHECK constraint is a plain migration (my judgment, a common choice).

**`JSONB` in SQLAlchemy:** `from sqlalchemy.dialects.postgresql import JSONB`. `mutable_json_type` is dropped for these columns: the rows are written once and never changed in place, so change tracking is not needed.

**`IWord.lastDetectedBy` (R5): no migration.** `default=0` is a Python-side default (`app/models.py:42`), not a server default, and the initial migration already creates the column `nullable=True` (`e6edc15da35a`, line 58). The fix is in the model only: `Column(String, ForeignKey("users.username"), nullable=True)` with no `default`. `alembic check` (spec 002 AC-2.3) confirms that model and database agree.

### 2.2 Migrations
Two migrations, one per task that needs it (section 6), each autogenerated and then **edited by hand** (constitution section 3):

1. **"store batch transcriptions"**: drop `context`; drop `transcription` and add `segments` (`JSONB`) as autogenerate writes it (no rename needed: the table is empty, see below); add the new columns; `username` not null; the `ingestion_status` CHECK by hand (autogenerate does not detect CHECK constraints, [Alembic: what autogenerate does not detect](https://alembic.sqlalchemy.org/en/latest/autogenerate.html#what-does-autogenerate-detect-and-what-does-it-not-detect)).
2. **"real-time sessions in the database"**: drop `exp_date` and `transcription` from `rt_session`; add `created_at`, `closed_at`, the status columns; `username` not null; create `realtime_transcription` and its index.

**No guard against existing rows (decided 2026-12-17):** both tables are empty when these migrations run. On a new install, migrations run in order from an empty database; the only older database is the dev one, and no endpoint writes these tables yet (there is no deployment until spec 010). If a row did exist, PostgreSQL itself refuses to add a `NOT NULL` column without a default, and the migration's transaction undoes every step, so nothing is lost. Never "fix" that error with a made-up default such as `now()`: a false `received_at` would count old audio in today's quota.

**From the first deployment on** (spec 010), migrations run on tables with users' data: rename instead of drop + add, fill new columns with real values, and change in two steps when needed (expand/contract, [Martin Fowler: ParallelChange](https://martinfowler.com/bliki/ParallelChange.html)). A migration that refuses blocks the deploy; one that drops deletes data.

`downgrade()` reverses each one; `test_alembic_downgrade` (spec 002 AC-2.2) runs it.

## 3. Requests

### 3.1 Size limit before reading (AC-4.1, G3)
Checked in Starlette 1.10.0 (the installed version, `starlette/formparsers.py:135`): a file part of a multipart form is written to a `SpooledTemporaryFile` that keeps **at most 1 MB in memory** and spills the rest to disk (`spool_max_size = 1024 * 1024`). `UploadFile.size` is "the size of the file in bytes" ([FastAPI: UploadFile](https://fastapi.tiangolo.com/reference/uploadfile/)). So when the endpoint runs, the file is on disk, not in memory, and its size is known.

- Rule: **`if uploaded_file.size is None or uploaded_file.size > limit: 413`**, before `await uploaded_file.read()`. `size` can be `None` according to the constructor signature; rejecting `None` is the safe side. A test checks that a normal multipart upload has a `size`.
- What this does **not** prevent: the bytes are still received and spooled to disk before the check. Rejecting them earlier needs a middleware that counts the body as it streams in (a `Content-Length` check alone is skipped by chunked requests). Not worth it now: on Cloud Run, requests are limited before they reach the app ([Cloud Run quotas: request size](https://cloud.google.com/run/quotas)). It goes into the spec's known gaps when the spec is updated.
- Limits as constants in `app/limits.py`: `MAX_UPLOAD_BYTES = 30 * 1000 * 1000` (25 MB until 2026-12-20, spec Q2), `MAX_BROADCAST_BYTES = 2 * 1000 * 1000` (MB = 10^6 bytes, P4).
- AC-4.3: the endpoints get `description=` text with the limits, so `/openapi.json` shows them ([FastAPI: path operation configuration](https://fastapi.tiangolo.com/tutorial/path-operation-configuration/)).

### 3.2 Audio duration and daily quota (AC-4.2)
- Duration: `len(pcm_audio)` after the existing pydub conversion, in milliseconds ([pydub API: `len()` of an AudioSegment is its length in ms](https://github.com/jiaaro/pydub/blob/master/API.markdown)). The same number is stored as `audio_duration_ms`.
- `audio_used_today(db, username, now)`: `SUM(audio_duration_ms)` of the user's batches + the user's real-time requests (joined through `rt_session.username`) with `received_at >= start of now's UTC day`. `now` is a parameter so tests can pick the day (section 4).
- Order in the endpoint: size (413) → decode → quota (429) → transcribe. The quota check comes before Whisper, so a user over the quota costs no transcription.
- Known race (my judgment, accepted): two requests of the same user at the same moment can both pass the check and go a few seconds over 60 minutes. A per-user lock would fix it, but the quota protects resources and doesn't bill anyone, so a small overshoot is harmless. Recorded as a known gap.

### 3.3 `/upload` (R1, R3)
1. `received_at = time_now()` at the start; size check; decode; quota.
2. Transcribe (unchanged path through the worker queue).
3. Store the `batch_transcription` row (status `pending`), **commit**: the transcription is safe before ingestion starts (Q10).
4. Ingest (section 2.5 below, in a thread), set status `done` or `failed`, commit.
5. Response as today, plus `batch_id`. The response keeps times as strings (`"2.40"`), as today, so existing clients don't break; the stored segments have numbers (`2.4`). AC-1.3 compares numerically (P3).

Conversion `"2.40"` → `2.4` in one small function, `to_stored_segments(out)`, used by both endpoints.

## 4. Real-time sessions (R2)

### 4.1 Deadline and expiry
- `RTSESSION_EXP` stays 3600, now used as `timedelta(seconds=RTSESSION_EXP)` (fixes the "days" bug).
- `session_deadline(db, session)` = last request (or `created_at`) + `RTSESSION_EXP` (section 2.1). Each stored `/broadcast` row moves it forward by itself: sliding expiration, nothing to update (AC-2.2, Q4).
- Expired = `now >= deadline`. Every function that decides "expired" takes `now` as a parameter (**clock injection**), so tests don't wait an hour or patch `datetime`.

### 4.2 Endpoints
- `/crearRTsession`: insert `rt_session` (`created_at = now`), commit, return the `session_id`. The id format `"<random>#<username>"` stays (out of scope); the unique constraint now catches a duplicate.
- `get_owned_session(db, session_id, user)`: 404 / 403 from the `rt_session` row (AC-2.4). Replaces `check_session_owner` and the `sesiones` dict (AC-2.9).
- `/broadcast`:
  1. owner check; size check;
  2. **lock the session row** (`SELECT ... FOR UPDATE`, [PostgreSQL: the locking clause](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE)); closed → 409 (AC-2.5); expired → close it (section 4.3), then 409 (AC-2.7); commit (releases the lock);
  3. decode, quota, transcribe, **without** holding the lock (a transcription takes seconds);
  4. lock again, and if the sweeper closed the session in the meantime → 409 and nothing stored; otherwise insert the `realtime_transcription` row, commit, respond.
- `/cerrarRTsession`: owner check; lock; already closed → 409 (same rule as `/broadcast`); expired → close with `closed_at` = deadline, then 409 (AC-2.7; changed in T7, this line used to return the texts); otherwise `closed_at = now`. Return the texts in received order, then ingest (AC-2.3, AC-3.2).

### 4.3 `close_session` and the sweeper (AC-2.6)
- `close_session(db, session, closed_at)`: `UPDATE rt_session SET closed_at = :t WHERE id = :id AND closed_at IS NULL`; if no row changed, someone else closed it first, and the caller does nothing more. This makes closing **idempotent**, so the sweeper and a request racing on the same session can't close or ingest it twice.
- `close_expired_sessions(db, embedder, now)`: finds open sessions whose deadline ≤ `now` (one query with the aggregate from section 2.1), closes each with `closed_at = deadline`, then ingests it. Plain synchronous function: tests call it directly.
- **Sweeper:** in `lifespan`, before `yield`, `app.state.sweeper = asyncio.create_task(sweep_forever(app))`. The loop calls `close_expired_sessions` (and the retry, section 5.3) through `asyncio.to_thread` (database calls and MiniLM block), then sleeps `SWEEP_INTERVAL_SECS = 60`. The first pass runs immediately, which closes sessions that expired while the API was down (AC-2.6, "once at startup").
  - The task is kept on `app.state`, because "the event loop only keeps weak references to tasks. A task that isn't referenced elsewhere may get garbage collected at any time" ([Python: asyncio, creating tasks](https://docs.python.org/3/library/asyncio-task.html#creating-tasks)).
  - Each pass is wrapped in `try/except Exception` with a log line, so one bad session doesn't stop the loop.
  - After `yield`: `sweeper.cancel()`, then await it, ignoring `CancelledError`.
- Startup with many expired sessions: the first pass runs in the background, so the API starts serving immediately.

## 5. Ingestion (R3)

### 5.1 Chunker: a pure function (AC-3.1, AC-3.3, AC-3.4)
```python
@dataclass(frozen=True)
class TimedSegment:   # times in ms from the start of the source
    start_ms: int
    end_ms: int
    text: str

@dataclass(frozen=True)
class Chunk:
    start_ms: int
    end_ms: int
    text: str

def build_chunks(segments: list[TimedSegment], target_ms: int = 30_000) -> list[Chunk]: ...
```
- Drops `"..."` and empty texts first (AC-3.4); whitespace-only text counts as empty (decided in T4).
- A chunk ends at the first segment whose end is ≥ `target_ms` after the chunk's start; the next chunk starts with that last segment (one segment of overlap, Q5). Text = segment texts joined with spaces.
- Edge cases for the tests: no segments; one segment; a single segment longer than 30 s (one chunk with only it; the next chunk must not repeat it forever, so the overlap is skipped when the chunk has one segment); the last chunk shorter than 30 s. A chunk after the first holds the overlap plus at least one new segment, and only a new segment can end it: a long overlap segment never makes a chunk on its own, and no chunk is made of only the overlap (decided in T4).
- No database, no model: plain unit tests, fast.

Two adapters build the `TimedSegment` list:
- batch: `start * 1000`, rounded to an int;
- session: for each request, in received order, `offset_ms = (received_at − created_at)` in ms, plus each segment's time (AC-3.3).

### 5.2 Embedding (AC-3.6, AC-6.3)
- **Version:** `sentence-transformers==6.3.0`, the latest release (2026-11-11), Python ≥ 3.10, recommends PyTorch 2.2+ and transformers 5.0+ ([PyPI](https://pypi.org/project/sentence-transformers/)). Our torch 2.15.0 meets that. The task installs it, checks that `pip show torch` still says `2.15.0+cpu` (the install must not replace the CPU build), and pins `sentence-transformers` and `transformers` (the version pip resolves) in `requirements.txt` and constitution section 1 (MINOR amendment, v4.2.0).
- `load_embedding_model()` = `SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2", device="cpu", cache_folder=get_embeddings_cache_dir())` ([API reference: `cache_folder`, "Path to store models"](https://sbert.net/docs/package_reference/sentence_transformer/SentenceTransformer.html)). Called once in `lifespan`, kept on `app.state.embedder`, like Whisper (spec 003 plan section 2.8). Tests replace it with a fake.
- `embed_texts(embedder, texts)` = `embedder.encode(texts, batch_size=32, normalize_embeddings=True)`. Unit-length vectors make cosine similarity equal to the dot product, so spec 006 can use either pgvector operator (my judgment; pgvector's docs suggest inner product for normalized vectors, [pgvector: distances](https://github.com/pgvector/pgvector#querying)).
- Input length: the model "truncates input text longer than 256 word pieces" ([model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)); a 30 s chunk is about 100 (spec Q5). A test logs the longest chunk of `vanilla.wav` in word pieces, to check that estimate.
- `Embedder` is a `typing.Protocol` with one method, `encode(...)`. `ingestion.py` depends on the protocol, so the fake in tests needs no inheritance ([Python: `typing.Protocol`](https://docs.python.org/3/library/typing.html#typing.Protocol)).

### 5.3 Ingest, status and retry (AC-3.5)
- `ingest(db, embedder, source)`, with `source` a `BatchSource(batch_id)` or a `SessionSource(session_id)` (one function since 2026-12-20, after T8): build chunks → embed → in **one transaction**: delete the source's old `trcpt_embedding` rows, insert the new ones, set status `done`, `ingestion_attempts += 1`. Deleting first makes a retry **idempotent**: re-ingesting a source never leaves duplicate chunks.
- On any exception: roll back, set status `failed`, `ingestion_attempts += 1`, commit, log it. The endpoint still answers (Q10).
- **Retry** (not implemented: spec G5, decided 2026-12-20; the design stays here for later) (`retry_ingestion(db, embedder, now)`, run by the sweeper each pass): ingest again every source with status `failed` and `ingestion_attempts < MAX_INGESTION_ATTEMPTS = 4` (P2). Also sources stuck in `pending` (a batch received more than 10 minutes ago, or a closed session), which happens when the process dies between storing and ingesting.
- Ingestion runs inside the request for `/upload` and `/cerrarRTsession` (spec G1) through `await asyncio.to_thread(...)`, so the event loop isn't blocked while MiniLM runs. It gets its own `SessionLocal()`, because a SQLAlchemy `Session` must not be shared across threads ([SQLAlchemy: is the Session thread-safe?](https://docs.sqlalchemy.org/en/20/orm/session_basics.html#is-the-session-thread-safe-is-asyncsession-safe-to-share-in-concurrent-tasks)).

## 6. Tests
- **`fake_embedder`**: `encode()` returns deterministic vectors of length 384 (e.g. from a hash of each text), and counts its calls (AC-3.6). It can be told to raise, which drives AC-3.5.
- **Clock:** functions take `now`; tests pass fixed date-times (expiry, UTC day of the quota).
- **Real-time tests** use the fake Whisper model already in `conftest.py` (`transcribing_client`) where they need no real transcription; one end-to-end test with the real `tiny` model for a session spanning several requests.
- **Real MiniLM:** one test loads it and checks the dimension (384) and unit length (P1).
- **Restart (AC-2.8):** create a session with one client, then a new `TestClient(app)` with `with` (runs `lifespan` again), then `/broadcast` and `/cerrarRTsession`.
- **Size (AC-4.1):** a fake 26 MB body built in memory (zeros with a `.wav` name): the check must answer 413 without decoding it.
- Every test has a docstring `"Spec 005 AC-x.y: ..."` (constitution section 3).

## 7. Design patterns

| Pattern | Where | Why it fits | Source |
|---|---|---|---|
| **Functional core, imperative shell** | `build_chunks()` and the segment adapters are pure; `ingest_*` does the database and the model | The rules with the most edge cases (boundaries, overlap, offsets) are tested without a database or a model | [Gary Bernhardt, Functional Core, Imperative Shell](https://www.destroyallsoftware.com/screencasts/catalog/functional-core-imperative-shell) |
| **Dependency injection** via a `Protocol` | `Embedder`, `app.state.embedder`, `load_embedding_model()` replaced in tests | Same as Whisper in spec 003: the code depends on "something with `encode`", so CI can run without downloading MiniLM | [Python: `typing.Protocol`](https://docs.python.org/3/library/typing.html#typing.Protocol) |
| **Service module** (light Service Layer) | `sessions.py`, `ingestion.py`, `limits.py` | Endpoints stay thin; the rules are callable from the endpoints *and* the sweeper | [Fowler, Service Layer](https://martinfowler.com/eaaCatalog/serviceLayer.html) |
| **Unit of Work** (SQLAlchemy `Session`) | ingestion: delete old chunks + insert new + status, one commit | All or nothing; a failure leaves the old state | [SQLAlchemy, Session Basics](https://docs.sqlalchemy.org/en/20/orm/session_basics.html) |
| **Idempotent operations** | `close_session` (`WHERE closed_at IS NULL`), re-ingestion (delete then insert) | The sweeper, retries and requests can overlap; doing an operation twice must equal doing it once | [Microsoft, Transient fault handling (retries need idempotent operations)](https://learn.microsoft.com/en-us/azure/architecture/best-practices/transient-faults) |
| **Clock injection** | `now` parameter in expiry, quota, retry | Time-based rules become deterministic tests | [Fowler, ClockWrapper](https://martinfowler.com/bliki/ClockWrapper.html) |
| **Strategy** (added 2026-12-20, after T8) | `ingest(db, embedder, source)` with `BatchSource` / `SessionSource` (`IngestionSource` protocol: `key()`, `load()`, `segments()`) | Batches and sessions differ only in how their segments are loaded and which column links a chunk to them; the transaction and the status rules are written once | [Refactoring Guru, Strategy](https://refactoring.guru/design-patterns/strategy) |

**Not needed:** Repository (as in spec 003, the `Session` already plays that role); a Strategy for chunkers (one chunking rule, unlike the two sources above; a second one would come with RAGAS tuning in spec 008, and could be added then); a job queue for ingestion (spec 009).

## 8. SOLID check
- **S:** HTTP in `main.py`; session rules in `sessions.py`; chunking and embedding in `ingestion.py`; limits in `limits.py`. Each changes for one reason (e.g. RAGAS tuning only touches `build_chunks`). *Matters most here.*
- **O:** a new source type (e.g. a future import) needs only a new adapter to `TimedSegment`; `build_chunks` and `ingest` don't change.
- **D:** ingestion depends on the `Embedder` protocol, not on `SentenceTransformer`; this is what lets CI fake it.
- **I:** `Embedder` asks for one method only, not the whole `SentenceTransformer` API.
- **L:** no class hierarchies; not relevant.

## 9. Order of work (becomes `tasks.md`)

| # | Task | Criteria |
|---|---|---|
| 1 | `IWord.lastDetectedBy` without default; un-skip and rewrite the 5 IWord tests with an admin token | AC-5.1, AC-5.2 (5 of 6) |
| 2 | Install and pin `sentence-transformers`; constitution v4.2.0; `app/embeddings.py`; MiniLM in `lifespan`; `fake_embedder` fixture; real-model test | AC-6.3, AC-3.6 |
| 3 | Migration "store batch transcriptions" + model; `/upload` stores the row and returns `batch_id` | AC-1.1-1.4, AC-6.1 (part) |
| 4 | `build_chunks()` and the batch adapter, unit tests | AC-3.1 (rules), AC-3.3 (batch), AC-3.4 |
| 5 | Batch ingestion with status, in a thread, after storing | AC-3.1, AC-3.5 |
| 6 | Migration "real-time sessions in the database" + models; `/crearRTsession`, `/broadcast`, `/cerrarRTsession` from the database; 409; delete `sesiones`; rewrite the skipped session test | AC-2.1-2.5, AC-2.8, AC-2.9, AC-5.2 (6 of 6), AC-6.1 |
| 7 | Deadline, `close_session`, `close_expired_sessions`, expired-on-request, sweeper in `lifespan` | AC-2.6, AC-2.7 |
| 8 | Session adapter with request offsets; ingestion at close | AC-3.2, AC-3.3 (session) |
| 9 | Retry of failed and stuck ingestion in the sweeper (not done: spec G5, 2026-12-20) | AC-3.5 (retry) |
| 10 | Size limits (413) and OpenAPI descriptions | AC-4.1, AC-4.3 |
| 11 | Daily audio quota (429) | AC-4.2 |
| 12 | `compose.yaml` 2 GiB without swap; memory measured with both models | AC-7.1, AC-7.2 |
| 13 | Close: spec 001, `docs/architecture.md` sections 2, 3, 10, traceability, cheat sheet | AC-6.2, all |

Why this order: the IWord fix is small and independent, a warm-up. The embedding model comes before any ingestion. The batch path is done end to end first (store → chunk → embed), because it has no time logic; sessions reuse the chunker and ingestion. The limits need the stored durations (tasks 3 and 6), so they come after both storage paths. Memory is measured last, when everything that uses memory exists.

## 10. Open points
- **P1. Real MiniLM in CI.** **Answered 2026-12-16: cache it like Whisper.** `EMBEDDINGS_CACHE_DIR: /home/runner/.cache/embeddings` in the workflow's `env`, and an `actions/cache` step with that path and key `minilm-l6-v2-v1` (changed by hand if the model changes). About 90 MB of the 10 GB cache quota ([GitHub: dependency caching, usage limits](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#usage-limits-and-eviction-policy)); CI then tests the real model on every PR, so a broken pin shows there. Rejected: running the real-model test only locally.
- **P2. Retry limit.** **Answered 2026-12-16: 4 attempts**, then the source stays `failed` until someone looks at it. Rejected: retry forever every pass (an embedding bug would then run every minute).
- **P3. Times in responses.** **Answered 2026-12-16: strings** (`"2.40"`) in the responses, as today, so no client breaks; numbers in the database.
- **P4. MB.** **Answered 2026-12-16: 10^6 bytes**, matching "MB" in the spec.
- **P5. Sweep interval.** **Answered 2026-12-16: 60 s**, because a pass is cheap: one query over the **open** sessions only (few rows), where each session's last request is an index lookup on `(session_id, received_at)`, plus one query for `failed`/stuck sources (few rows). The expensive part, ingesting a session, happens once per session whatever the interval. A session can stay open up to 60 s past its deadline; a request in that window still sees it as expired (AC-2.7).
