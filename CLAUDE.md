# CLAUDE.md — whisper_rag_llm

> Loaded at the start of every session: **how we work** and **where to pick up**. Keep it short; history lives in `specs/*/tasks.md` and git.
> Last updated: 2026-12-27.

## 1. How Claude works in this project

- **English everywhere**: conversations, code, commits, specs, docs. Answer step by step.
- **No `§` sign**: write "section N" (Marco can't type `§`).
- **English practice**: point out Marco's *big* grammar or spelling mistakes briefly at the start of the reply, with the corrected phrase. Ignore small slips.
- **Before every task, Claude asks Marco who does it** (with a suggestion based on the split below). Specs, plans, tasks and docs never record who did a task (decided 2026-12-01).
- **Split of work (agreed 2026-12-01, replaces "never give the solution"; now the default suggestion):**
  - **Claude does on its own, Marco reviews:** drafts of `spec.md`/`plan.md`/`tasks.md`, ADRs, docs, CLAUDE.md, the cheat sheet, commit messages, PR descriptions, closing specs; **boilerplate** (known patterns Marco already did once, e.g. env-var settings, `with SessionLocal()`, removing prints, Pydantic schemas); **config** (CI YAML, compose, Dockerfile, `render.yaml`, requirement pins, pytest options); mechanical tests; consistency checks and code review.
  - **Marco decides:** scope and non-goals, trade-offs, answers to open questions, approving each spec before implementation, merging.
  - **Marco implements, Claude mentors** (hints, guiding questions, skeletons with `TODO`s, criteria to check; diagnose from pasted code/output): the core learning features (auth/JWT design, test DB setup, chunking and embeddings, retrieval, the agent, RAGAS) and their tests.
  - **Marco may take any C task he finds interesting** (decided 2026-12-01): he tries it and Claude reviews it. **Claude does not edit Marco's code** (changed 2026-12-16): it says what is right, what is wrong and why, with hints, and Marco fixes it; Claude reviews again until it's done, then explains the finished task in full (what each part does and why). Same for any "check the files".
  - **First time a pattern or tool appears** (e.g. the first GitHub Actions workflow): Claude writes it and explains each block; Marco asks questions.
  - **Until 2027-01-15 (decided 2026-12-20, to finish the project):** the backend plumbing moves to "Claude does, Marco reviews": spec 005 T6, T7, T8, T10, T12, T13, the RAGAS harness, Dockerfile and Cloud Run config, README drafts. Marco implements (mentored) the retrieval eval, retrieval, the prompt with citations, the prompt-injection guardrail, the agent, and reads the RAGAS results. Docs and config run in a parallel session on its own git worktree while Marco implements. Still ask before each task, in one line.
  - Lighter process: no separate clarify/analyze rounds; Claude's drafts carry an "Open questions" section that Marco answers. If a task's category is unclear, Claude asks in one line.
- **Design patterns + SOLID**: at each new feature's `plan.md` (Phase 5 on, and 003), suggest fitting patterns with *why* and a source link; say so when none is needed. Point out the SOLID principles that matter.
- **Always cite sources** for claims about techniques and tools, and explain *why* for proposals about how Marco should work. Mark Claude's own judgment as such. SDD background and references: `docs/sdd.md`.
- LangChain, LangGraph and RAGAS change fast: **check the current docs** before guiding those phases.
- **Interview notes**: when a task teaches a good practice (pattern, SOLID, concurrency, testing, a bug and its lesson), add a case to `docs/theory/good-practices.md` (git-ignored, Marco's own notes; problem, what we did, why, where, source, questions it answers) and say so in one line (asked 2026-12-20).
- **Tests**: every test has a docstring `"Spec NNN AC-x.y: ..."` (constitution section 3).
- **Context**: read files only when a task needs them; don't re-read what's already in the conversation.

## 2. Environment and gotchas

- Windows, **cmd.exe**, venv `.venv`, **Python 3.11.9** (torch CPU build). Dockerfile uses `python:3.11-slim-bookworm` (patch differs on purpose).
- Commands: `chuleta_comandos_rag_llm.md` (Spanish, git-ignored; update it with every new command). Tests: `python -m pytest -v tests\test_db.py` **from the repo root** (`conftest.py` lives there). `pytest.ini` adds `-rs -m "not benchmark" --strict-markers`.
- Tests that transcribe need **ffmpeg** on the PATH (pydub). `WHISPER_CACHE_DIR` is optional locally (default `/user_home/.cache/whisper`, on Windows `C:\user_home\.cache\whisper`). Shared plain test helpers: `tests/helpers.py`; fixtures: `conftest.py`.
- Not in git, copy by hand to a new computer: `.env` (secrets), the cheat sheet, `docs/theory/` (interview and theory notes; out of git since 2026-12-23), `docs/ask.md` (guide to `/ask`), Claude's memory folder (`%USERPROFILE%\.claude\projects\<project path>\memory`). Rebuild `.venv` as CI does: `py -3.11 -m venv .venv`, then torch CPU (`--index-url https://download.pytorch.org/whl/cpu`), then `requirements-dev.txt` (don't uninstall `httpx`: `langchain-core` needs it since spec 006) (the default `python` may not be 3.11). `.env` is not needed for the tests; its variables are listed in `.env.example`.
- Outside compose use `POSTGRES_HOST=127.0.0.1`, not `localhost` (`::1` hangs).
- **Never run `docker compose down -v` on the real project** (deletes the dev volume). Use a throwaway project (`-p name`) for such checks.
- Tests need Docker running (testcontainers fixture fails, doesn't skip).
- `pytest -r` needs letters (`-rs`), otherwise it eats the path.
- If uvicorn's reloader gets stuck after a failed startup: `docker compose restart server_fastAPI`.
- After scripted edits, check for tabs (`\t` once turned `tests\test_db.py` into `tests<TAB>est_db.py`).
- `gh` is not installed: Marco opens PRs and issues in the browser. Keep GitHub's default merge message (issues and PRs share one number sequence).

## 3. Workflow (SDD, spec-anchored)

Per spec: issue + branch `NNN-name` → `spec.md` (EARS criteria) → `plan.md` (new work only) → `tasks.md` → implement (test first, one commit per task) → update the spec → PR (+ green CI from spec 004 on) → merge with a merge commit.
Shared rules: `specs/constitution.md` (v4.6.0: e5 embeddings and language detection from ADR 0009; v4.5.0: LangChain and Anthropic pins; v4.4.0: LLM rows from ADR 0008; v4.3.0: no permanent tests for removed code). Decisions: `docs/decisions/` (next: 0010). Architecture: `docs/architecture.md`. Marco's private guide to `/ask` (git-ignored; update it when `/ask` changes, and its [decided] labels in T8, T9 and T12): `docs/ask.md`.

## 4. Current state

- **Phase 1** (data model, `specs/001-data-model`) and **Phase 2** (Postgres + pgvector + Alembic, `specs/002-postgres-pgvector`): **closed**. PR #1 merged 2026-11-29 (`2fcc8b3`). `tests\test_db.py`: 18 passed.
- **Phase 3** (security fixes and session handling, `specs/003-security-fixes`): **closed**. PR #4 merged 2026-12-05 (`0821cb5`), closes issue #3. Full suite: 109 passed, 20 skipped (each skip names spec 004 or 005). Auth design: `docs/architecture.md` section 8.
- **Phase 4** (CI, `specs/004-ci`, issue #5): **closed**. PR #6 merged 2026-12-14 (`0712329`), CI green on `main`; branches `004-ci` and `003-security-fixes` deleted. T1 to T14 done (workflow, `pytest.ini`, `WHISPER_CACHE_DIR`, audio fixtures, upload and real-time tests; AC-4.6 added for a temp-file bug fixed in T5; T6 word error rate: threshold 0.52, measured 0.419 with `tiny`; measure again if the model changes; T7 `/appstatus` and `/appstatistics` bodies; T8 `/hoststatus` without a GPU, and spec Q8 renamed the `/hoststatus` and `/appstatistics` keys to English snake_case; T9 the 4 load tests as CPU benchmarks with threads, about 14 min with `-m benchmark`; T10 `httpx2==2.18.1`, ADR 0006; T11 ADR 0005 + constitution v4.0.0: every change through a pull request, benchmarks outside the Definition of Done; T12 ruleset on `main` checked: red CI blocks the merge, direct pushes rejected, `docs/architecture.md` section 9; T13 memory measured, constitution v4.0.1; T14 spec closed). Full suite locally: 124 passed, 6 skipped (all spec 005), 5 deselected (benchmarks).
- **Render spike and memory decision: done** (PR #8 merged 2026-12-15, `2e638a7`). The API with Whisper tiny does not fit in Render's free 512 MB; **ADR 0007** (constitution v4.1.0): deploy on Google Cloud Run (`europe-west3`, 2 GiB, 1 vCPU, max 1 instance, Whisper baked into the image, Secret Manager, 1 EUR budget or spend cap), database on Render's free Postgres (recreated every 30 days, data lost). **Deployment postponed to spec 010**: specs 005-009 are implemented locally first; before the setup, check whether Google asks for a validation prepayment (ADR 0007, "When"). Render resources and `.env.render` deleted.
- **Phase 5** (storage and ingestion, `specs/005-ingestion`, issue #9): **closed**. PR #10 merged 2026-12-20 (`2bcd8a8`), CI green; the remote branch is deleted (delete the local `005-ingestion` with `git branch -d`). Per-task details (decisions, test counts, commits) are in `specs/005-ingestion/tasks.md`.
  - Done: T1-T8, T10-T13 (T9 retry moved to spec gap G5). T6 sessions in the database; T7 expiry + background sweeper (`app/sessions.py`); T8 sessions ingested wherever they close; after T8 one `ingest(db, embedder, source)` with `BatchSource` / `SessionSource` (Strategy); T10 size limits in `app/limits.py` (413; `/upload` 30 MB since 2026-12-20, `/broadcast` 2 MB); T11 daily audio quota (429, 60 min per UTC day, summed from the stored rows; race = gap G6).
  - T12 memory on 2 GiB without swap: idle 577 MiB, `vanilla.wav` peak 695 MiB, 30 MB upload (15.6 min) peak 1379 MiB in about 75 s; no leak; `docs/architecture.md` section 10. T13: spec 001 and `docs/architecture.md` sections 1-3 updated, traceability all Yes, `sqlalchemy_json` removed.
  - Full suite: **212 passed, 0 skipped, 5 deselected** (2026-12-20).
  - Test users `memcheck_t12` and `memcheck_t12b` (no known password) and their batches are in the dev database.
  - `tests/test.py` is Marco's local scratch file, excluded via `.git/info/exclude`.
- **ADR 0008** merged in PR #11 (`39cd6a0`, 2026-12-21): Claude Haiku 5.5 for `/ask` and the agent, Gemini free tier as the RAGAS judge, constitution v4.4.0.
- **Phase 6** (`/ask` with citations, `specs/006-ask`): **spec approved 2026-12-21** on branch `006-ask` (in the main checkout since 2026-12-21), issue #12, PR #13 open. Key decisions: R1 retrieval evaluation first on 3-4 real recordings committed to the repo (3 Spanish + 1 English) (Whisper segments exported once to JSON), comparing 5 setups (Whisper `es` / `translate` / auto-detect x MiniLM / multilingual MiniLM / multilingual-e5-small); gate: hit rate at 5 >= 0.8 and MRR >= 0.8 over all questions (both languages) before the prompt work (Marco will revisit it when results exist); results recorded for the README. Structured output with chunk ids, chunk-range citations, threshold + LLM for "I don't know", k = 5, output filter (AC-5.7), `live_llm` marker for the live injection test, 100 questions per user per day, `GET /transcriptions`. Q15 (English questions if the translate setup wins) decided at the gate. Plan and `tasks.md` approved 2026-12-21. **Done 2026-12-21: T2 metrics (`evaluation/metrics.py`, 24 tests, `44aa9ac`) and T10 `GET /transcriptions` (6 tests, `b59ba03`); full suite 242 passed, 5 deselected.** **Done 2026-12-22: T5, the LLM adapter (`app/llm.py`, 17 tests; suite 259 passed).** **Done 2026-12-23: T4, `search_chunks()` (`app/retrieval.py`) and `embed_query()` (7 tests; suite 266 passed); `RELEVANCE_THRESHOLD` 0.6 is provisional until T3.** **Done 2026-12-23: T6, the prompt (`app/answers.py`, 12 tests; suite 279 passed); the untrusted JSON stays in the user message (plan P8).** **Done 2026-12-23: T7, `validate_answer()` (14 tests; suite 293 passed).** **Done 2026-12-23: T8, `POST /ask` (`app/ask.py`, `configure_logging()`; 30 tests; suite 323 passed).** **Done 2026-12-23: T9, 100 questions per user and UTC day (`ask_log`, migration `0c4c8d18a8ff`; 9 tests; suite 332 passed); run `alembic upgrade head` on the dev database.** **Done 2026-12-26: T1, `evaluation/export_segments.py` (6 tests; suite 338 passed), 4 recordings (Wikipedia read aloud, CC BY-SA 4.0, credits in `evaluation/README.md`), 12 segment files, 24 questions.** **Done 2026-12-26: T3, the retrieval evaluation (`python -m evaluation.retrieval_eval`), and the gate: no setup passed with 30 s chunks; chosen Whisper with language detection + `multilingual-e5-small` + 45 s chunks (hit rate at 5 0.95, MRR 0.81, threshold 0.79). T3b, the API switched to it (ADR 0009, constitution v4.6.0; suite 348 passed). Transcriptions stored before T3b must be deleted (old vectors).** **Done 2026-12-27: T11, live injection test 5 of 5; 24 questions through the real `/ask` (`python -m evaluation.ask_eval`, user `evaluation` in the dev database): 15 right, 2 partly, 2 wrong, 1 missed, 4 of 4 unanswerable "I don't know"; `max_tokens` 2048 is enough (max 584); suite 352 passed. A hit can hold only part of the answer (gap G13). Next: T12, close the spec.**
- Roadmap (`specs/000-vision.md` section 7): 3 security fixes · 4 CI · 5 storage + ingestion · 6 `/ask` with citations · 7 LangGraph agent · 8 RAGAS · ~~9 worker~~ (cut 2026-12-20) · 10 README + CD to Cloud Run.
- Constitution section 1 has no TODO left (LLM rows added in v4.4.0).
- **Memory (T13, 2026-12-14; Render spike, 2026-12-15): the API does NOT fit in 512 MiB without swap, nor on Render's free plan** (OOM kill while transcribing `vanilla.wav`; `docs/architecture.md` section 10). Decided by ADR 0007: Cloud Run with 2 GiB. **Spec 005 T12 (2026-12-20): with MiniLM it fits in 2 GiB** (peak 1379 MiB on a 30 MB upload). **Spec 006 T3b (2026-12-26): with e5 it fits with about 200 MiB to spare** (1033 MiB idle, peak 1852 MiB); 2 GiB is our setting, not Cloud Run's maximum. For spec 010, add about 60 MB of in-memory files on Cloud Run, set a low request concurrency, check the request timeout with 1 vCPU. Measure with swap off (`memswap_limit`), never trust `memory.peak` or `anon` alone. Theory notes (git-ignored): `docs/theory/`.

## 5. Next steps

**Plan to finish by 2027-01-15 (decided 2026-12-20; vision section 7 has the order of cuts):**
- [ ] Week 1 (to 12-27): ~~spec 005, PR #10 merged, branches rebased, ADR 0008 accepted~~ (done 2026-12-20); push the ADR branch and merge its PR (Marco). ~~Marco: answer spec 006 Q1-Q13~~ (spec approved 2026-12-21); check the Google Cloud prepayment; record 3-4 real recordings and write 15-20 answerable + 3-5 unanswerable questions (expected recording, time range, answer).
- [ ] Week 2 (to 01-03): spec 006 `/ask` with citations: retrieval eval first (right chunk in top k), then retrieval + prompt, prompt-injection test. In parallel: Dockerfile with Whisper baked in, Cloud Run config.
- [ ] Week 3 (to 01-10): spec 007 agent (two tools, at most 3 days), spec 008 RAGAS (2 days). In parallel: README draft.
- [ ] Week 4 (buffer, to 01-15): spec 010 deploy (Marco: Google Cloud account, billing, budget), README with RAGAS numbers and the demo link, first public post.
- Never cut: the evaluation set, citations, the injection test, the live demo.

- [x] ADR 0003 keep SQLAlchemy (2026-12-01; supersedes `razonamiento.md`).
- [ ] Decide what to do with `instrucciones.txt` (git-ignored, out of date).
- [x] **Spec 004 CI**: merged 2026-12-14. The skipped tests left in `tests/test_fastapi.py` all name spec 005 (IWords bug, real-time sessions in the DB).
- [x] **Render memory spike** (2026-12-15, OOM on Render too).
- [x] **Memory decision**: ADR 0007, Cloud Run (2026-12-15).
- [x] PR #8 (spike + ADR 0007) merged; Render resources and `.env.render` deleted (2026-12-15).
- [x] Cheat sheet: memory commands (override file, cgroup files, `docker inspect` for `OOMKilled`), `pip freeze` + `fc`, `pip check`, `--dry-run`, chunk queries (2026-12-20).
- [ ] `python -m pytest tests\test_auth.py` alone fails `test_import_runs_no_commands` (`app` has no attribute `main` if nothing imported it first); the full suite passes. Small test fix, own commit.
- [x] **Spec 005**: merged 2026-12-20 (PR #10). Next: ADR 0008 PR, then spec 006.

## 6. Decisions already made for future specs

**005-ingestion**: everything is decided in `specs/005-ingestion/spec.md` and `plan.md` (approved 2026-12-16).

**010-readme-cd** (not implemented; target is now Cloud Run, ADR 0007; the notes below were written for Render):
- README chart of the retrieval evaluation (asked 2026-12-26): a matplotlib bar chart, hit rate at 5 and MRR per setup with a line at the 0.8 gate, next to the Markdown table. A small script that reads `evaluation/results/<date>.json` (no models) and writes a PNG; matplotlib in `requirements-dev.txt` only, with its row in constitution section 1 if needed.
- Cloud Run setup (ADR 0007): check prices and the prepayment first; bake Whisper into the `Dockerfile`; Google Cloud project + billing + 1 EUR budget or spend cap; Secret Manager; deploy with `--port 8000`, `europe-west3`, 2 GiB, 1 vCPU, max 1 instance; verify the request timeout, how an OOM shows, spend caps. A new free Render database.
- `alembic upgrade head && uvicorn ...`: IF the migration fails THEN the API SHALL NOT start. Locally in the compose `command`; on Cloud Run in the container command (the default startup probe allows 240 s). On Render it was the Docker Command (pre-deploy command is paid only: https://render-www.onrender.com/changelog/predeploy-command).
- The free Render database expires every 30 days: write the procedure to recreate it (new database, migrations, admin, update the Cloud Run settings). Never migrate in `docker build` (password in image layers, constitution section 5).
- Safe because the free tier has one instance and `upgrade head` is a no-op when up to date; failed migrations roll back (`context.begin_transaction()`).
- Candidate checks: Alembic exit code, `alembic current` == `alembic heads`, `/health` comparing revisions, Render health check (https://render.com/docs/deploys#zero-downtime-deploys; check it applies to free tier).
- Fix forward, never edit an applied migration; expand/contract (https://martinfowler.com/bliki/ParallelChange.html).
- Render risks: background workers may not be free, free Postgres expires, no Docker Compose (use `render.yaml`).
