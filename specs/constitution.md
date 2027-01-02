# Constitution — whisper_rag_llm
Version: 4.9.0 · Date: 2027-01-02

## 1. Fixed stack
Changing any of these elements requires opening a decision record (ADR) in `docs/decisions/`.

| Layer | Technology | Version |
|---|---|---|
| Language | Python | 3.11 (`python:3.11-slim-bookworm`; image currently 3.11.18) |
| API | FastAPI + Uvicorn | FastAPI 0.162.0 · Uvicorn 0.54.0 |
| Persistence | PostgreSQL + pgvector (image `pgvector/pgvector:0.8.7-pg18-bookworm`) | pgvector 0.8.7 · PostgreSQL 18 |
| ORM and migrations | SQLAlchemy + Alembic + psycopg + pgvector (Python package) | SQLAlchemy 2.1.6 · Alembic 1.20.1 · psycopg 3.3.6 · pgvector 0.5.1 |
| Transcription | openai-whisper (`tiny` model, language detected per request, ADR 0009) + torch (CPU) | openai-whisper 20250625 · torch 2.15.0 (CPU build) |
| Embeddings | sentence-transformers with `multilingual-e5-small` (ADR 0009; dimension 384 → `Vector(384)` column) | sentence-transformers 6.3.0 · transformers 5.27.1 (a dependency of sentence-transformers, pinned because it only recommends v5.0+) |
| LLM (`/ask` and the agent, specs 006 and 007) | Anthropic Claude Haiku 5.5 (`claude-haiku-5-5`) through an external API, called with `langchain-anthropic` (ADR 0008) | model `claude-haiku-5-5` · langchain-anthropic 1.9.2 · langchain-core 1.9.6 · anthropic 2.24.0 (pinned in v4.5.0, spec 006 T5) |
| Agent (`POST /agent`, spec 007) | LangGraph, Graph API, with our own graph (ADR 0010) | langgraph 1.3.6 |
| Authentication | python-jose + bcrypt | python-jose 3.5.0 · bcrypt 5.0.0 |
| Packaging | Docker + Docker Compose | — |
| Evaluation with an LLM judge (spec 008, by hand; not in the image or in CI) | RAGAS, with Google Gemini 3.5 Flash-Lite on the free tier as the judge: a different model family from the generator (ADR 0008), called with the `openai` client | model `gemini-3.5-flash-lite` · ragas 0.4.4 · openai 3.77.0 |
| Testing (not in the image) | pytest + pytest-asyncio + httpx2 + testcontainers-python | pytest 9.2.0 · pytest-asyncio 1.5.0 · httpx2 2.18.1 · testcontainers 4.15.0 |

Exact versions are pinned in `requirements.txt` (and torch also in the `Dockerfile`); test-only ones in `requirements-dev.txt`, which the Dockerfile does not install; those of the evaluation in `requirements-eval.txt`, which neither the Dockerfile nor CI installs. This table and those files must always match.

**LLM (Phases 6 to 8):** decided in ADR 0008 (v4.4.0, 2026-12-20); see the two LLM rows above. Only text (the question and the retrieved chunks) and, for the agent, recording metadata go to the provider (section 5, Third parties). The API key lives in `.env` locally and in Secret Manager on Cloud Run, never in git.

## 2. Constraints
- Deployment (ADR 0007): the API on Google Cloud Run, region `europe-west3` (Frankfurt), **3 GiB of RAM and 1 vCPU per instance**, at most 1 instance, scale to zero, built from the repository's `Dockerfile` with the Whisper model inside the image. Secrets in Google Secret Manager. The database on Render's free Postgres (Frankfurt), which expires every 30 days: it is then recreated, and the deployed data is lost. Internet access is available.
- Embeddings are generated with the model loaded in the memory of the Cloud Run service.
- Memory: the container's writable file system is in memory, so files the API writes (uploaded audio) count against the 3 GiB. History: the API with Whisper tiny did not fit in Render's free 512 MB (OOM-killed while transcribing a 7-second file, locally on 2026-12-14 and on Render on 2026-12-15), which is why the target changed. With Whisper and the embedding model, 2 GiB were too tight for several 30 MB uploads in a row (peaks up to 1922 MiB, and one server that died, 2026-12-31), so the limit went from 2 to 3 GiB. With 3 GiB the measured peak is 2006 of 3072 MiB (five uploads in a row). Method and numbers: `docs/architecture.md` section 10.

## 3. Quality gates (Definition of Done)
- A task is done when its tests and the whole suite are green.
  - "The whole suite" is the default run (`python -m pytest`). Benchmarks (marker `benchmark`, run by hand with `-m benchmark`) are outside the Definition of Done: they measure speed and memory, which depend on the machine. See `docs/decisions/0005-every-change-through-a-pull-request.md`.
  - A skipped test counts as green only if it carries a reason (reviewed with `pytest -rs`).
  - If the integration tests do not run because Docker is unavailable, the suite does NOT count as green.
- Every acceptance criterion (EARS) has at least one test that checks it.
  - Exception (added 2026-12-20): a criterion that only says some code was removed (a function, a global, an in-memory structure) gets no permanent test. It is checked once, by review or a one-off command, and the task records how. Once the code is gone the test can't fail for a real reason, so keeping it only adds noise. What a migration produces is not removed code: a migration runs again on every new database, so its schema tests stay.
  - Every test has a docstring that starts with the spec and criterion it checks (e.g. `Spec 001 AC-1.3: ...`), followed by a short explanation of what it proves. A test that checks no criterion (e.g. a fixture test) says which task or requirement it supports.
- Work follows TDD cycles (red → green → refactor), starting with the tests for each EARS criterion. Beyond those tests, the developer decides when to stop iterating.
- Integration tests run with pytest + testcontainers-python, locally and in CI, with Python 3.11 and the image `pgvector/pgvector:0.8.7-pg18-bookworm`.
- A pull request can be merged into `main` only when the CI run on it is green. A ruleset on `main` enforces this for every user, the owner included.
- Every Alembic migration is reviewed by hand before it is committed.
- A task that changes the behaviour described in another spec is done only when that other spec has been updated to match.

## 4. Working conventions
- One commit per task.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) (`feat:`, `fix:`, `test:`, `docs:`…).
- Every migration has a message (and so a filename) that describes what it creates or changes, e.g. `alembic revision -m "add realtime_transcription table"`.
- Language: everything in English (code, commits, specs, migration names and documentation) from 2026-11-16 on.
- Issues, branches and pull requests: one GitHub issue, one branch and one pull request **per spec**, with one commit per task inside that branch. The branch is named like the spec folder (`NNN-name`), and the pull request closes the issue (`Closes #N`). See `docs/decisions/0001-branch-per-spec-and-ci.md`.
  - This applies from spec `002-postgres-pgvector` on (adopted 2026-11-20). From spec `004-ci` on, the CI gate in section 3 also applies.
  - **Every change reaches `main` through a pull request**, trivial ones included: nothing is committed or pushed directly to `main`. A change that belongs to no spec (typos, docs wording) gets its own short branch and pull request, with no issue or spec. See `docs/decisions/0005-every-change-through-a-pull-request.md`.
- Specs structure: `specs/constitution.md`, `specs/000-vision.md` and one folder per feature or phase: `specs/NNN-name/{spec.md, plan.md, tasks.md}`. Decision records go in `docs/decisions/`.

## 5. Security and data principles
- **Ownership.** Each user can only access the data they created: real-time sessions, batch transcriptions and the embeddings derived from them. Ownership is determined by the `username` of the session or batch the data belongs to. Admins can access everything.
- **Retrieval isolation.** Vector search is restricted to the requesting user's data *before* ranking, so other users' chunks can never reach the top-k results or the LLM prompt.
- **Secrets.** Passwords, keys and other secrets are read from environment variables (a `.env` file locally). They must never appear in git or in logs.
- **Credentials.** User and admin passwords are stored only as bcrypt hashes. Credentials and tokens never travel in URLs or query strings.
- **Tokens.** Every access token has an expiry date and it is always verified. There are no hard-coded tokens or authentication bypasses.
- **Third parties.** Only text (retrieved transcript chunks and the user's question) and, for the agent, the dates, durations, types and states of the asker's recordings are sent to the external LLM provider (ADR 0010). Audio and embeddings never leave the server, and usernames and source ids are never sent to the provider. This is stated in the README and in the description of every endpoint that calls the LLM. The evaluation (spec 008), run by hand, also sends its own data to Google Gemini: the questions, transcripts and answers of `evaluation/`, which are public in this repository. Data of the application's users is never sent there, and the deployed API never calls Gemini.
- **Persistence.** Each transcription request of a real-time session is stored in the database as soon as it is transcribed, linked to its session, with the date and time it was received and Whisper's full output. Closing a session records its close date and time. Transcriptions are never kept only in memory. See `docs/decisions/0002-store-each-realtime-request.md`.
- **Retention.** Transcriptions and their embeddings are kept in the database. Users cannot delete them; deletion is not a feature.
- **Upload limits.** Every audio upload is restricted by format (only `.wav`), maximum size per request and maximum amount of audio per user. The limits are stated in the endpoint description; their values are defined in the feature specs, not here.
- **Limit errors.** Exceeding a limit returns a clear error: 413 for size, 429 or 403 for quota (exact code chosen in the feature spec), and nothing is stored.
- See `docs/architecture.md` section 6 for what data leaves the server.

## 6. Governance
- **Precedence.** This constitution overrides every spec, plan and task. If a spec contradicts it, the spec is wrong: either the spec is fixed, or the constitution is amended first through this section. There are no silent exceptions.
- **Versioning.** The version follows semantic versioning:
  - MAJOR: a rule is removed or redefined in a way that can make existing specs non-compliant.
  - MINOR: a rule or section is added, or an existing one is materially expanded (e.g. filling a TODO in section 1).
  - PATCH: wording, typos or clarifications that do not change meaning.
- **Process.** Every amendment goes in its own `docs:` commit that updates the version and date at the top of this file. A MAJOR amendment also needs a decision record in `docs/decisions/` explaining why.
- **Ripple effect.** An amendment is done only when every affected spec has been updated to comply, in the same change.
