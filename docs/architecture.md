# Architecture — whisper_rag_llm

This document describes the system's components and pipelines. It explains **how the pieces connect**.
- *Why* the project exists and what is out of scope: `specs/000-vision.md`.
- Binding rules (stack, security, quality gates): `specs/constitution.md`.
- Concrete numbers (limits, chunk sizes, top-k…): the feature specs in `specs/NNN-name/`.

Each part is labelled **[current]** (already in the code), **[decided]** (agreed, not implemented yet) or **[planned]** (phase not started).

---

## 1. Components

| Component | Role | Status |
|---|---|---|
| API (FastAPI + Uvicorn) | Auth, upload/real-time endpoints, `/ask`, `/agent` | [current, `/ask` since spec 006, `/agent` since spec 007] |
| Whisper `tiny` (in-process, CPU) | Audio → text with timestamps | [current] |
| `multilingual-e5-small` (in-process, CPU) | Text → 384-dim vector | [current, since ADR 0009; MiniLM before] |
| PostgreSQL + pgvector | Users, transcriptions, real-time sessions, chunks and their vectors | [current, written by the endpoints since spec 005] |
| External LLM: Claude Haiku 5.5 (Anthropic API, ADR 0008) | Writes the answer from the retrieved text; in `/agent`, also chooses the tools | [current, since spec 006] |
| LangGraph agent (in-process, ADR 0010) | Runs the loop of `/agent`: the LLM picks between vector search and metadata queries, our code runs them | [current, since spec 007] |
| Worker | Moves transcription/ingestion off the request path | [not planned: phase 9 cut on 2026-12-20] |

---

## 2. Transcription pipeline [current, since spec 005]

**Batch** — `PUT /upload`
```
.wav upload → format (400) → size ≤ 30 MB (413) → decode, convert to PCM
  → daily quota (429) → temp file → Whisper → store batch_transcription (commit)
  → ingest (section 3) → response with batch_id
                                       └─ temp file deleted
```
- The batch is stored with the owner's `username`, the **date and time the request was received** (`received_at`, UTC), the decoded audio's duration and Whisper's segments (`start`/`end` as numbers, JSONB). It is committed before ingestion starts, so a failed ingestion never loses the transcription (spec 005 R1).
- A failed transcription stores nothing (spec 005 AC-1.2).

**Real-time** — `/crearRTsession` → `/broadcast` (chunks) → `/cerrarRTsession`
- `rt_session` stores the owner's `username` and the session's **create and close date and time** (`closed_at` empty = open). Each `/broadcast` request is stored **as soon as it is transcribed** as a `realtime_transcription` row (N:1 to `rt_session`): the date and time it was received, its duration and Whisper's segments. See ADR `docs/decisions/0002-store-each-realtime-request.md`. Sessions survive a restart: nothing is kept in memory.
- `/broadcast`: owner check (404/403 from the database) → format → size ≤ 2 MB → lock the session row (`SELECT ... FOR UPDATE`): closed → 409, expired → close it, ingest, 409 → release the lock → decode → daily quota (429) → Whisper **without** the lock → lock again: closed meanwhile → 409, nothing stored; otherwise store the row.
- **Expiry (sliding):** a session's deadline is its last request (or `created_at`) + `RTSESSION_EXP` (3600 s). It is derived, not stored, so it can't disagree with the stored requests. A background **sweeper** (`app/sessions.py`, an asyncio task started in `lifespan`) runs once at startup and then every 60 s: it closes idle sessions with `closed_at` = deadline and ingests them. Closing is idempotent (`UPDATE ... WHERE closed_at IS NULL`), so the sweeper and a request can't close or ingest a session twice.
- `/cerrarRTsession`: closes the session, returns the texts in received order and ingests it.
- Real time of a segment ≈ the request's received time + the segment's `start` offset (Whisper's offsets count from the start of that chunk).

**Limits** (`app/limits.py`, spec 005 R4): 30 MB per `/upload`, 2 MB per `/broadcast` request (413, checked before reading the file); at most **60 minutes of audio per user and UTC day**, batch and real-time together (429, checked after decoding and before Whisper). The used audio is summed from the stored rows, so the quota survives restarts and needs no reset (spec 005 gap G6: two simultaneous requests can go a little over).

---

## 3. Ingestion pipeline [current, since spec 005]
Runs once per stored transcription: a batch right after it is stored, a session when it closes (by its owner, by a late request or by the sweeper). Inside the request, in a worker thread with its own database Session (spec 005 gap G1: it makes those requests slower).
```
stored segments (seconds) → timed segments in ms from the start of the source
  → drop "..." and empty texts
  → chunks of about 45 s, one segment of overlap        (app/ingestion.py, pure function)
  → "passage: " + text → e5 → normalized vector(384)    (app/embeddings.py)
  → one transaction: delete the source's old chunks, insert the new ones,
    ingestion_status = done                             (idempotent: re-ingesting never duplicates)
  → trcpt_embedding: embedding + text + start_time + end_time (ms)
                     + session_id XOR batch_id   (constraint check_one_source)
```
- **Times:** a batch chunk's times are the segments' times in ms. A session chunk's times are each segment's time plus its request's offset from the session's `created_at`, so chunks can span requests (spec 005 AC-3.3).
- **One `ingest(db, embedder, source)`** for both sources: `BatchSource` and `SessionSource` know how to load their segments and which key to store (Strategy pattern).
- **Failure:** any error rolls back, sets `ingestion_status = failed` and counts the attempt; the transcription is kept and the endpoint still answers. There is no automatic retry yet (spec 005 gap G5).
- The embedding model is loaded once at startup and kept on `app.state.embedder`, like Whisper.
- The `text` column is stored next to the vector because **we search with the vector but send the text** (section 4).
- Ownership is not stored on the chunk: it is reached through `session_id → rt_session.username` or `batch_id → batch_transcription.username`.

---

## 4. Question pipeline — `/ask` [current, since spec 006]
Runs on every question. This is RAG: a retriever selects relevant passages and only those go to the generator ([Lewis et al., 2020](https://arxiv.org/abs/2005.11401)).
```
POST /ask {"question"} → token (401) → 1 to 500 characters (422) → LLM key set (503)
  → 100 questions per user and UTC day (429); the question is counted now   (app/limits.py)
  → "query: " + question → e5 (same model as ingestion) → vector(384)       (app/embeddings.py)
  → the 5 nearest chunks, only the asker's (an admin: everyone's)           (app/retrieval.py)
  → no chunk, or the best one under 0.79 → answered: false, LLM not called
  → system message: our fixed rules                                         (app/answers.py)
    user message: chunk texts (labels c1 to c5) + question, as JSON
  → Claude Haiku 5.5, structured output (502 provider error, 504 after 30 s)  (app/llm.py)
  → validation: drop unknown citations, uncited statements, prompt leaks    (app/answers.py)
  → {answered, statements [text, citations], citations [source, start, end, text]}
```
- **The order of the steps is in `app/ask.py`** (`ask_question()`); each step's own rules live in the file named next to it. `app/main.py` only handles HTTP.
- **Search:** exact cosine search in pgvector, no vector index (spec 006 G3). The owner filter is in the `WHERE` of the same statement as the ranking, so another user's chunk can never take one of the 5 places.
- **No answer is not an error:** status 200 with `answered: false` and empty lists. The API returns no sentence such as "I don't know": the client chooses the words. It happens in three ways: the threshold, the LLM's own `answered: false`, or no statement left after the validation. In practice the threshold stops almost nothing (none of the 24 evaluation questions), so the LLM decides.
- **Citations can't be invented:** the LLM only sees labels and texts and returns labels. The source, the times and the text of a citation are copied from the database row. A citation covers the whole chunk (about 45 s), not the exact sentence.
- **Prompt injection:** a transcript is untrusted, so it travels as JSON in the user message, never in the system message. No tools are bound: an injected instruction can only change the answer's text, and the validation removes statements that repeat the system prompt. Checked against the real LLM, 5 of 5 runs (spec 006 section 5).
- **Ports and Adapters:** the pipeline depends on the `AnswerGenerator` protocol; `AnthropicGenerator` is the only code that knows LangChain and Anthropic. It is created once at startup (`app.state.answer_generator`); the tests put a fake there. Without a key the API starts and `/ask` answers 503.
- **Database connection:** the transaction ends before the LLM call, so a slow answer doesn't hold a connection of the pool.
- **Log:** one line per LLM call with chunk ids, token counts, latency and removals; never the question or a transcript.
- **`GET /transcriptions`** lists the asker's batches and sessions (an admin: everyone's), with the ids that `/ask` cites.
- **Measured** (spec 006 section 5, 20 answerable and 4 unanswerable questions): right chunk in the top 5 for 0.95 of them, MRR 0.81; end to end, 15 right, 2 partly right, 2 wrong and 1 not found, and 4 of 4 unanswerable ones without an answer. About 1.3 s of LLM time and 0.0003 USD per question.
- Why retrieve instead of sending the whole transcript: lower cost and latency, timestamped citations, and it scales to questions over several transcripts.
- Vector search: [pgvector README](https://github.com/pgvector/pgvector). Embedding model and semantic search: [sentence-transformers](https://www.sbert.net/).

---

## 5. Agent — `/agent` [current, since spec 007]
For questions that name a day ("What did they say about the budget last Tuesday?"), are about the recordings themselves ("How many did I upload last week?"), or need two steps ("What does my longest recording say about engines?"). `/ask` stays as it is.
```
POST /agent {"question", "time_zone"} → token (401) → question and time zone (422) → LLM key set (503)
  → the daily limit of /ask, shared (429); the question is counted now       (app/limits.py)
  → system message: our fixed rules                                          (app/agent_prompt.py)
    user message: calendar (today and the 14 days before) + question, as JSON  (app/dates.py)
  → the LangGraph loop, at most 4 tool calls and 60 s (504)                  (app/agent.py)
      llm ──(tool call)──► tools ──► llm ...                                 (app/agent_llm.py, app/agent_tools.py)
       └───(answer)──► end
  → validation, as in /ask                                                   (app/answers.py)
  → {answered, statements, citations, steps}
```
- **Two tools, both only read:** `search_transcript` is the search of section 4 with optional filters by day and by recording; `query_metadata` runs fixed queries (count, total length, and the first 20 recordings; `app/recordings.py`). The LLM never writes SQL. Each call has its own read-only PostgreSQL transaction.
- **The LLM decides, our code runs.** The LLM only gives a tool name and arguments. The code checks them, turns local days into UTC limits, and adds the owner filter. Who asks is in the run's hidden context, never in a message or in a tool's arguments, so a hidden order in a recording can't change it.
- **Labels, not ids:** the LLM sees `c1` (fragment), `s1` (recording) and `q1` (query). A citation copies its values from the database. `steps` shows every tool call with the dates used, so a wrong "last Tuesday" is easy to see.
- **An answer without any tool call is not accepted:** the LLM is asked once more, and that time the API forces a tool call. So a question makes at most 6 LLM calls. Not every Claude model accepts a forced call: check it before changing `LLM_MODEL` (plan of spec 007, section 3).
- **Prompt injection:** checked with a fake LLM that obeys the attacker, and with the real one, 5 of 5 runs (spec 007 section 5).
- **Ports and Adapters:** the loop depends on the `AgentLLM` protocol; `AnthropicAgentLLM` is the only code of the agent that knows Anthropic.
- **Log:** one line per question with the tools, LLM calls, tokens, chunk ids and time; never the question or a text.
- **Measured** (spec 007 section 5, second run): right tools and dates in 11 of 12 new questions, 11 of 12 right answers, 16 of 20 on the old ones, and 4 of 4 unanswerable ones without an answer. About 4 s and 0.001 USD per question, 3 times `/ask`.

---

## 6. What leaves the server

| Data | Leaves the server? | Where to |
|---|---|---|
| Audio | No | — |
| Embeddings (vectors) | No | — (the model runs locally) |
| Transcript text: the retrieved chunks (5 at most in `/ask`; 5 for each search in `/agent`) + the question | **Yes** | Anthropic (Claude Haiku 5.5, ADR 0008) |
| Only `/agent`: dates, durations, types and states of the user's recordings, where each chunk starts, and today's date with the time zone | **Yes** | Anthropic (constitution section 5, v4.7.0) |
| Usernames, source ids and similarities of the chunks | No | — (the source is added to the answer afterwards). `/ask` doesn't send the times of the chunks either |
| Credentials and secrets | No | — |

Nothing is sent if no key is set. `/ask` also sends nothing if no chunk reaches the threshold; `/agent` always sends the question, because the LLM chooses the search. Anthropic's inference runs "global", so the texts can leave the EU (spec 006 G7). The descriptions of both endpoints say what is sent and to whom; the README must say it too (constitution section 5, spec 010).

LangChain can also send prompts to LangSmith, but only if tracing is switched on (`LANGSMITH_TRACING`): never set it here.

---

## 7. Database access layer (`app/models.py`, `app/database.py`)

SQLAlchemy separates **what the tables look like** from **how to talk to the database**. These are the objects involved:

| Object | What it is | How many | Lives for | Needs the database? |
|---|---|---|---|---|
| `Base` | The catalogue of tables (`Base.metadata`). Every model (`class User(Base)`) registers itself in it. | One | The whole program | No |
| Engine | Knows the URL and the dialect, and keeps a **pool** of open connections that it lends out and takes back. | One per database, per process | The whole process | Only when a connection is first used |
| `SessionLocal` | A `sessionmaker`: a **factory** set up with the engine. Calling `SessionLocal()` gives you a new Session. | One | The whole process | No |
| Session | A **unit of work**: it tracks the objects you load or add, holds a transaction, and `commit()`s or `rollback()`s it. Not safe to share between threads or requests. | One per request or task | Short: open, work, close | Yes, it borrows a connection from the engine |
| `get_db()` | A FastAPI dependency with `yield`: opens a Session for each request and **always closes it** after the response, even if the endpoint raised an error. | One function | — | Yes, through the Session |

Analogy: `Base` is the house's **blueprint**. The engine is the **switchboard** with a few phone lines. `SessionLocal` is the "new call" button. A Session is **one phone call**: you make it, say what you need, and hang up. `get_db` makes sure every endpoint hangs up.

Sources:
- Declarative models and `Base`: [SQLAlchemy, Declarative Mapping Styles](https://docs.sqlalchemy.org/en/20/orm/declarative_styles.html). The 2.0 style is `class Base(DeclarativeBase)`; `declarative_base()` is the older one: [API](https://docs.sqlalchemy.org/en/20/orm/mapping_api.html#sqlalchemy.orm.DeclarativeBase).
- Engine: "intended to normally be a permanent fixture established up-front and maintained throughout the lifespan of an application", [SQLAlchemy, Working with Engines and Connections](https://docs.sqlalchemy.org/en/20/core/connections.html#basic-usage). `create_engine()` does not connect; the first connection is opened on first use: [Engine Configuration](https://docs.sqlalchemy.org/en/20/core/engines.html).
- Session per request, closed at the end: [SQLAlchemy, Session Basics, "When do I construct a Session…"](https://docs.sqlalchemy.org/en/20/orm/session_basics.html#when-do-i-construct-a-session-when-do-i-commit-it-and-when-do-i-close-it).
- `get_db` with `yield`: [FastAPI, Dependencies with yield](https://fastapi.tiangolo.com/tutorial/dependencies/dependencies-with-yield/).

### One engine: the singleton
- **[current]** `main.py` does **not** create a second engine. Python runs a module only the first time it is imported and caches it in `sys.modules`. Every later `import` gets that same module object, so every file that imports `engine` from `app.database` shares **the same** engine ([Python FAQ, "How do I share global variables across modules?"](https://docs.python.org/3/faq/programming.html#how-do-i-share-global-variables-across-modules)). A module-level object is already a singleton in Python.
- **The problem was *when*, not *how many*.** Until spec 002 T4, `app/database.py` read and checked the settings at **import time**, so importing anything from it (even `Base`) failed without a full `.env` (spec 002 G7, and the import part of G1). It also fixed the URL before a test or Alembic could choose a different one (testcontainers, spec 002 T6).
- **[current, since spec 002 T4] Lazy singleton.** `Base` lives in `app/models.py` and needs no settings. `get_engine()` in `app/database.py` builds the engine **the first time it is called**, keeps it in the private `_engine`, and returns the same engine on every later call. `SessionLocal` is created unbound and is bound inside `get_engine()`. `lifespan` in `app/main.py` calls `get_engine()` first, so missing settings still stop the app at startup. Nothing touches the settings on import.
  - Why a plain function and not a `Singleton` class: in Python a module or a cached function already guarantees a single instance, and a class would add code without adding behaviour ([Refactoring Guru, Singleton](https://refactoring.guru/design-patterns/singleton) describes the pattern; the "no class" choice is Claude's judgment, agreed with Marco).
  - Who reaches for it: `app/main.py` (in `lifespan` at startup and in each request through `get_db`) and `alembic/env.py` (only when Alembic runs). `tests/test_db.py` only needs `Base`.
- **[current, since spec 003 T9] One session per request.** Every endpoint gets its Session from `Depends(get_db)` and nothing else; FastAPI caches the dependency per request, so the auth dependencies and the endpoint share the same Session. `SessionLocal()` is called directly only in `lifespan` (spec 003 AC-5.1).

---

## 8. Authentication and authorization (`app/auth.py`, `app/security.py`) [current, since spec 003]

**Two tokens per login** (spec 003 R1, plan section 2.3):

| Token | What it is | Lives | Stored on the server? | Sent as |
|---|---|---|---|---|
| Access token | JWT signed with `SECRET_KEY` (HS256); claims only `sub`, `iat`, `exp` (no role) | 30 min | No | `Authorization: Bearer <token>` on every protected endpoint |
| Refresh token | 256 random bits (`secrets.token_urlsafe(32)`), not a JWT | 24 h from login, never extended | Only its SHA-256 hash, in `refresh_token` | JSON body of `/refresh` and `/logout` |

```
POST /login  (form: username, password)
  → bcrypt check (dummy hash if the user doesn't exist, same 401 either way)
  → access token + refresh token (new family_id, expires login + 24 h)

POST /refresh  {"refresh_token"}
  unknown or expired      → 401
  already revoked (reuse) → revoke the whole family, 401
  valid                   → revoke it, insert a new one (same family, same expires_at),
                            new access token          — one commit

POST /logout  {"refresh_token"} + access token
  unknown / another user's → 401
  otherwise                → revoke the whole family, 200
```
- **Why two tokens:** the access token is checked without the database (fast, on every request) but can't be revoked, so it is short. The refresh token can be revoked because it lives in the database ([RFC 6749 section 1.5](https://www.rfc-editor.org/rfc/rfc6749#section-1.5)).
- **Rotation and reuse detection:** a refresh token works once. If an old one shows up again, someone else may have used it, so every token of that login (family) is revoked ([RFC 9700 section 4.14.2](https://www.rfc-editor.org/rfc/rfc9700#section-4.14.2)).
- **SHA-256, not bcrypt, for refresh tokens:** the token is already 256 random bits, so there is nothing to brute-force; SHA-256 is deterministic, so the row is found by its hash. Passwords use bcrypt with a new salt per hash, because they are guessable.
- **Signing key:** `SECRET_KEY` from the environment, read by `get_secret_key()` on first use; `lifespan` calls it, so the app refuses to start without it. The same key across restarts keeps tokens valid.

**Who may call what** (dependency chain, plan section 2.5):
```
get_db ──► get_current_principal(token, db) ──► require_user    every logged-in user
           decode JWT, load the user, 401    └─► require_admin   is_admin true, else 403
```
- **Admins** are rows of `users` with `is_admin` true (ADR 0004); they log in through the same `/login`. `require_admin` reads the flag from the database on every request, so removing it takes effect at once. Admin-only: `/register`, `/addIWordsCsv`, `/deleteIWordsCsv`, `/appstatus`, `/hoststatus`, `/appstatistics`.
- **The first admin** is created with `python -m app.create_admin` (never by seeding at startup, never in a migration).
- **Credentials and tokens never travel in the query string** (constitution section 5): login is a form body, `/register` a JSON body, tokens a header or a JSON body.
- **Not covered:** forcing a user out (revoking every refresh token of a user) is left for a future disable-user feature (spec 003 section 2, Out of scope).

## 9. Continuous integration and the `main` ruleset [current, since spec 004]

**Workflow** (`.github/workflows/ci.yml`, spec 004 R1, plan section 2.1): one job, `test`, on `ubuntu-24.04`, for every pull request to `main` and every push to `main`.
```
checkout ─► Python 3.11 (pip cache) ─► ffmpeg ─► torch CPU ─► requirements-dev.txt
        ─► Whisper model cache ─► python -m pytest -v
```
- `pytest.ini` applies the same options locally and in CI: `-rs`, `-m "not benchmark"`, `--strict-markers`. Benchmarks run only by hand (`-m benchmark`) and are not part of the gate (constitution section 3, ADR 0005).
- Integration tests start their own Postgres with testcontainers (the runner has Docker); no `.env` is needed.
- Least privilege: `permissions: contents: read`. A new push to the same pull request cancels the older run; runs on `main` are never cancelled.

**Ruleset on `main`** (spec 004 R2, plan section 2.2, set by hand in *Settings → Rules → Rulesets*):

| Setting | Value |
|---|---|
| Target | default branch (`main`), enforcement Active |
| Bypass list | empty: applies to the owner too (spec 004 Q7) |
| Restrict deletions | on |
| Block force pushes | on |
| Require a pull request before merging | on, 0 approvals; merge methods: merge, squash, rebase (we use merge commits) |
| Require status checks to pass | `test` (GitHub Actions); "up to date before merging" off |

- **Result:** every change reaches `main` through a pull request with a green `test` check (constitution sections 3 and 4, ADR 0005).
- **Checked on 2026-12-14** (spec 004 T12): a pull request with a failing test showed "Merging is blocked"; a direct `git push` to `main` was rejected with `GH013: Repository rule violations` (required check `test`, changes must be made through a pull request).
- **Renaming the job `test` breaks the rule**: pull requests would wait forever for a check that never comes. Rename it in the ruleset in the same change.

## 10. Memory [512 MB: measured 2026-12-14 locally and 2026-12-15 on Render, Whisper tiny only · 2 GiB with Whisper and MiniLM: measured 2026-12-20, spec 005 T12 · 2 GiB with Whisper and e5: measured 2026-12-26, spec 006 T3b, and again 2026-12-31 with the agent, spec 007 T11 · **3 GiB, the limit since 2026-12-31**]

**Result: the API does not fit in 512 MiB of RAM, locally or on Render's free plan.** Locally, with no swap, transcribing a 7-second file (`vanilla.wav`) makes the kernel kill the API (out-of-memory kill), with or without uvicorn's `--reload` (spec 004 R8, AC-8.1). Background on the terms (cgroups, anonymous memory, page cache, swap, exit code 137): [Docker: resource constraints](https://docs.docker.com/engine/containers/resource_constraints/) and [Linux kernel: cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html).

| Run | Settings | Anonymous memory, idle with the model | Anonymous memory, peak during `/upload` | Result |
|---|---|---|---|---|
| 1 | compose as is: 512 MiB RAM **+ 512 MiB swap** (Docker's default), `--reload` | 368 MiB in RAM | 375 MiB in RAM; swap peaked at **185 MiB** (`memory.swap.peak`, read after the run) | answered in 8.2 s; looked like it fit (wrong, see below) |
| 2 | no swap (`memswap_limit: 512m`), `--reload` | 404 MiB (reloader included) | 488 MiB or more | worker killed (`oom_kill 1`); the reloader kept the container "running" but the API was down; no answer |
| 3 | no swap, production command (`uvicorn app.main:app`, no `--reload`) | 375 MiB | 481 MiB or more | **container killed, exit code 137, `OOMKilled: true`**; no answer |

- In runs 2 and 3, `memory.current` was at the limit (512 MiB) when the kill came: the kernel had already dropped almost all the file cache, and the libraries' code also needs some of it to run.
- Peaks are the highest 0.2 s sample before the kill, so the real peak was a little higher.
- Startup alone fits: model loading peaked at 423 MiB (run 2) and 375 MiB (run 3).
- Not a reason to relax: MiniLM (Phase 5) adds its weights, about 90 MB on disk ([Hugging Face: all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/main)), plus `sentence-transformers` itself.

### On Render's free plan (spike, 2026-12-15)

The same request (`PUT /upload` with `vanilla.wav`, Whisper `tiny`) on a Free web service: transcription reached 66 % in 1 min 38 s, then Render stopped the instance with the event **"Ran out of memory (used over 512MB) while running your code"** and restarted it; the client got 502 Bad Gateway after 241 s. Startup and login fit. Render's free plan shows no memory chart (paid only), so there is no number, only the event. So Render gives no swap or slack that changes the local result. Details, timeline and how to recognise an OOM there: `docs/spikes/render-memory-check.md`.

### Decision

**Decided 2026-12-15 (ADR 0007): the API moves to Google Cloud Run with 2 GiB and 1 vCPU per instance** (Frankfurt, at most 1 instance, Whisper baked into the image); the database stays on Render's free Postgres. **Since 2026-12-31 it is 3 GiB** (end of this section). Options that were weighed: transcribe in the Phase 9 worker, a lighter Whisper runtime, a paid Render plan, other free hosts (most also give 512 MB). On Cloud Run the container's writable file system is in memory, so uploaded audio counts against the 2 GiB. Measure again in spec 005, when MiniLM is added.

### On the 2 GiB target with Whisper and MiniLM (spec 005 T12, 2026-12-20)

**Result: it fits.** With both models loaded, 2 GiB and no swap, the highest anonymous memory over six uploads of a 30 MB file (the `/upload` limit) was **1379 MiB, about 670 MiB below the limit**; no out-of-memory kill. Same method as above (production command, no `--reload`; `memory.max` 2 GiB, `memory.swap.max` 0, checked in the container).

| Moment | Anonymous memory (`anon`) | Page cache (`file`) | Notes |
|---|---|---|---|
| Idle, both models loaded | 577 MiB | 1021 MiB | MiniLM adds about 200 MiB to Whisper alone (375 MiB in run 3 above) |
| `/upload` of `vanilla.wav` (33 s of audio, 6.4 MB), with ingestion | peak **695 MiB** | 1305 MiB | 200 in 7.3 s; 1 chunk stored, `ingestion_status` done |
| `/upload` of a 30 MB WAV (29.99 MB: 15.6 min of speech, 16 kHz mono 16-bit), run 1 | peak **1083 MiB** | down to 762 MiB | 200 in 73.7 s; 238 segments, 33 chunks, `done` |
| Same file, runs 2 to 6 (runs 2 and 3 as one user, 4 to 6 as a second user) | peaks 1259, **1379**, 1305, 1340, 1260 MiB | about 570 MiB | 200 in 75 to 82 s each |
| Between requests, after the first big upload | about 951 MiB, stable | | |

- **No leak:** after the first big upload the memory between requests stays at about 951 MiB, and the peaks stop rising (they vary by about 120 MiB from run to run). Python and its allocator keep memory they have used once instead of giving it back to the system, so the resting level after a big request is higher than at startup (my reading of the numbers; [Python docs: memory management](https://docs.python.org/3/c-api/memory.html) describes the allocator).
- **`memory.current` sat at the 2 GiB limit** during every upload, and the kernel hit the limit 4659 times (`memory.events max`). That is page cache being reclaimed, not a problem: `oom` and `oom_kill` stayed 0. As learned in run 1 above, this is why `anon` is the number to compare, and why swap must be off.
- **The quota works in the real app:** a fourth 15.6-minute upload by the same user got 429 in 0.14 s (spec 005 AC-4.2).
- **For Cloud Run (spec 010):** add the in-memory file system: the uploaded file spooled by Starlette (about 30 MB) and the temp WAV for Whisper (about 30 MB), so about 1.45 GiB at the measured peak; still under 2 GiB. Only one request at a time was measured: Whisper runs one job at a time (worker queue), but decoding and ingestion of two big uploads could overlap. Spec 010 should set Cloud Run's request concurrency low and check the request timeout: here 15.6 min of audio took about 75 s on 8 host CPUs (no CPU limit); with 1 vCPU it will be slower.

**Method:** `docker compose up` with a temporary override file (not committed) that runs `uvicorn app.main:app` without `--reload`; a shell loop in the container wrote `memory.current`, `memory.peak`, `anon` and `file` from `memory.stat`, `memory.swap.current` and `oom_kill` every 0.2 s; `docker inspect` showed `OOMKilled=false`. Two test users (`memcheck_t12`, `memcheck_t12b`) with their batches are left in the dev database; their tokens were signed with the app's `create_access_token`, so no password was used. The 30 MB file was `vanilla.wav` converted to 16 kHz mono 16-bit and repeated: the longest audio that fits in 30 MB, so the most work for Whisper and ingestion.

**Limits:** Docker Desktop on WSL 2, not Cloud Run; speech repeated from one recording (Whisper's work is realistic, the chunk texts repeat); one request at a time.

### On the 2 GiB target with Whisper and multilingual-e5-small (spec 006 T3b, ADR 0009, 2026-12-26)

**Result: it still fits, with about 200 MiB to spare** (about 670 MiB with MiniLM). 2 GiB, no swap, production command, no out-of-memory kill.

| Moment | Anonymous memory (`anon`) | With the temp file (`anon` + `shmem`) | Notes |
|---|---|---|---|
| Idle, both models loaded | 1033 MiB | 1033 MiB | 577 MiB with MiniLM; e5's weights are 449 MiB |
| `/upload` of `vanilla.wav` | peak 1159 MiB | 1159 MiB | 200 in 18.5 s |
| `/upload` of a 30 MB WAV, runs 1 to 3 | peaks 1724, **1823**, 1746 MiB | 1753, **1852**, 1775 MiB | 200 in 225, 178 and 195 s; 18 or 19 chunks, `done` |
| Between requests, after the first big upload | about 1365 MiB, stable | | no leak seen |

- **For Cloud Run (spec 010):** the temp WAV was in memory here (`tmpfs`), as it will be there, but Starlette's spooled copy of the upload (about 30 MB) was not: expect about 1880 MiB. If that is too tight, raise the memory setting or lower the 30 MB limit; 2 GiB is the project's choice (ADR 0007), not Cloud Run's maximum.
- **Times are not comparable** with the table above: this audio is different (three of the evaluation recordings joined) and other work ran on the computer during part of the test. Spec 010 must check the request timeout with 1 vCPU.
- **Method:** as above, in a throwaway container and database, removed afterwards. **Limits:** the same, and only three big uploads.

### With the agent (spec 007 T11, 2026-12-31)

**Result: 2 GiB is too tight for 30 MB uploads, and the agent isn't the reason.** In one of six measurements the server closed the connection during the third big upload, without an answer. The same measurements with the code of `main`, without the agent, give the same peaks.

`anon` + `shmem` in MiB, 2 GiB, no swap, production command. Each row is a new container and database; each number is one 30 MB upload (15.6 min of speech), in order.

| Code | How it ran | Idle | Peak of each 30 MB upload |
|---|---|---|---|
| Agent | alone | 980 | 1605, **1922**, **server died** |
| Agent | next to the row below | 981 | 1690, 1767, 1698, 1836, 1800 |
| `main` | next to the row above | 975 | 1600, 1749, 1806, 1884, 1735 |
| `main` | alone | 973 | 1495, 1710, 1882, 1841 |
| Agent | alone | 980 | 1588, 1735, 1751, 1825 |
| Agent, `MALLOC_ARENA_MAX=2` | alone | 980 | 1522, 1716, 1815, 1858 |

- **The agent adds about 7 MiB.** LangGraph, the tools and the client are loaded at startup; an upload doesn't use them.
- **The peak comes while Whisper transcribes,** not in the ingestion: in the last five rows, the highest value after the transcription was 1563 MiB.
- **The first big uploads leave more memory in use** (about 1100 MiB before them, 1210 to 1570 after), so the third or fourth has the highest peak. The same file varies by up to 300 MiB between uploads.
- **Limiting the allocator's arenas didn't help** (`MALLOC_ARENA_MAX=2`, [glibc](https://sourceware.org/glibc/manual/latest/html_node/Memory-Allocation-Tunables.html)).
- **Why the server died is not proven.** An out-of-memory kill is the likely reason (Claude's judgment): the upload before it was 126 MiB below the limit. The script removed that container before its exit state was read; the later runs read it, and none of them died.
- **Decision (2026-12-31, spec 007 AC-7.3): 3 GiB,** here and on Cloud Run (ADR 0007, "Changes"). Not chosen: smaller uploads, or waiting for spec 010.
- **With 3 GiB, five uploads in a row** (agent, alone, idle 980 MiB): peaks 1628, 1782, 1939, **2006** and 1753 MiB, all answered with 200, no kill. That leaves about 1 GiB. **Not known:** whether the memory at rest stops growing after more uploads (it was 1647 MiB after the fifth).
- **For Cloud Run (spec 010):** add about 30 MB for Starlette's copy of the upload, which was not in memory here.
- **Method:** as above, in throwaway compose projects with their own database and copies of the model caches, removed afterwards. The audio is three of the evaluation recordings joined and cut to 29.98 MB.

**Method:**
- `docker compose up --build` on Docker Desktop 29.10.1 (WSL 2, cgroup v2), dev database migrated with `alembic upgrade head`. Runs 2 and 3 used a temporary override file (not committed) with `memswap_limit: 512m`, which sets RAM + swap = 512 MiB, so no swap; run 3 also replaced the command.
- Inside the container, from `/sys/fs/cgroup/`: `memory.max`, `memory.current`, `memory.peak`, `memory.stat` (`anon`, `file`), `memory.events` (`max`, `oom_kill`), `memory.swap.max`, `memory.swap.current`; a shell loop wrote them to a file every 0.2 s. `docker inspect` for `OOMKilled` and the exit code. ([kernel docs: cgroup v2 memory interface files](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory-interface-files), [Docker docs: memory and swap limits](https://docs.docker.com/engine/containers/resource_constraints/#--memory-swap-details)).
- One admin user created for the requests (`memcheck_t13`, left in the dev database).
- In run 2 a `docker compose exec python ...` (resetting that user's password) ran inside the measured container and briefly raised anonymous memory by about 40 MiB; it had ended before the upload started. Run 3 did that step before starting the container.

**Limits:** one short file (longer audio needs more memory, so this is a lower bound); Docker Desktop, not Render (Render was checked by the spike above).

### How the first result was caught

The first measurement (run 1) was reported as "it fits: 375 MiB, about 137 MiB of headroom" and written into this file, the constitution and `tasks.md`, ready to commit. It was wrong: Docker had given the container as much swap as RAM, and 185 MiB of the API's memory had been moved to swap, where the measure (`anon` in `memory.stat`, which only counts memory in RAM) could not see it.

The developer (Marco) did not approve the commit. He asked for an exact, step-by-step account of what had been done, and then asked what four terms meant ("dev database", `memory.peak`, anonymous memory, `memory.current`) and whether the app had been built in another container. Explaining anonymous memory meant explaining what the kernel does when RAM runs out, which is to move it to swap. That made Claude check the swap counters, which showed 185 MiB in use. The conclusion was withdrawn before anything was committed, and runs 2 and 3 measured with swap off.

Lessons:
- **Ask for every term in a result to be explained.** A number you can't explain is a number you can't trust; here the gap was in the explanation, not in the arithmetic.
- **Know what a metric leaves out.** `anon` counts anonymous memory in RAM, not what has been swapped out; `memory.peak` includes reclaimable file cache. Each one alone gave a wrong picture.
- **Reproduce the target's constraints.** Render's limit is about RAM; a local test with swap answers a different question.
- **Watch what else runs inside the measured cgroup** (the `exec` in run 2).
