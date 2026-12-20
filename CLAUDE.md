# CLAUDE.md — whisper_rag_llm

> Loaded at the start of every session: **how we work** and **where to pick up**. Keep it short; history lives in `specs/*/tasks.md` and git.
> Last updated: 2026-12-20.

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
- Not in git, copy by hand to a new computer: `.env` (secrets), the cheat sheet, `docs/theory/good-practices.md` (interview notes), Claude's memory folder (`%USERPROFILE%\.claude\projects\<project path>\memory`). Rebuild `.venv` as CI does: `py -3.11 -m venv .venv`, then torch CPU (`--index-url https://download.pytorch.org/whl/cpu`), then `requirements-dev.txt` (an older venv: `pip uninstall -y httpx httpcore` first, ADR 0006) (the default `python` may not be 3.11). `.env` is not needed for the tests.
- Outside compose use `POSTGRES_HOST=127.0.0.1`, not `localhost` (`::1` hangs).
- **Never run `docker compose down -v` on the real project** (deletes the dev volume). Use a throwaway project (`-p name`) for such checks.
- Tests need Docker running (testcontainers fixture fails, doesn't skip).
- `pytest -r` needs letters (`-rs`), otherwise it eats the path.
- If uvicorn's reloader gets stuck after a failed startup: `docker compose restart server_fastAPI`.
- After scripted edits, check for tabs (`\t` once turned `tests\test_db.py` into `tests<TAB>est_db.py`).
- `gh` is not installed: Marco opens PRs and issues in the browser. Keep GitHub's default merge message (issues and PRs share one number sequence).

## 3. Workflow (SDD, spec-anchored)

Per spec: issue + branch `NNN-name` → `spec.md` (EARS criteria) → `plan.md` (new work only) → `tasks.md` → implement (test first, one commit per task) → update the spec → PR (+ green CI from spec 004 on) → merge with a merge commit.
Shared rules: `specs/constitution.md` (v4.3.0: no permanent tests for removed code). Decisions: `docs/decisions/` (next: 0008). Architecture: `docs/architecture.md`.

## 4. Current state

- **Phase 1** (data model, `specs/001-data-model`) and **Phase 2** (Postgres + pgvector + Alembic, `specs/002-postgres-pgvector`): **closed**. PR #1 merged 2026-11-29 (`2fcc8b3`). `tests\test_db.py`: 18 passed.
- **Phase 3** (security fixes and session handling, `specs/003-security-fixes`): **closed**. PR #4 merged 2026-12-05 (`0821cb5`), closes issue #3. Full suite: 109 passed, 20 skipped (each skip names spec 004 or 005). Auth design: `docs/architecture.md` section 8.
- **Phase 4** (CI, `specs/004-ci`, issue #5): **closed**. PR #6 merged 2026-12-14 (`0712329`), CI green on `main`; branches `004-ci` and `003-security-fixes` deleted. T1 to T14 done (workflow, `pytest.ini`, `WHISPER_CACHE_DIR`, audio fixtures, upload and real-time tests; AC-4.6 added for a temp-file bug fixed in T5; T6 word error rate: threshold 0.52, measured 0.419 with `tiny`; measure again if the model changes; T7 `/appstatus` and `/appstatistics` bodies; T8 `/hoststatus` without a GPU, and spec Q8 renamed the `/hoststatus` and `/appstatistics` keys to English snake_case; T9 the 4 load tests as CPU benchmarks with threads, about 14 min with `-m benchmark`; T10 `httpx2==2.18.1`, ADR 0006; T11 ADR 0005 + constitution v4.0.0: every change through a pull request, benchmarks outside the Definition of Done; T12 ruleset on `main` checked: red CI blocks the merge, direct pushes rejected, `docs/architecture.md` section 9; T13 memory measured, constitution v4.0.1; T14 spec closed). Full suite locally: 124 passed, 6 skipped (all spec 005), 5 deselected (benchmarks).
- **Render spike and memory decision: done** (PR #8 merged 2026-12-15, `2e638a7`). The API with Whisper tiny does not fit in Render's free 512 MB; **ADR 0007** (constitution v4.1.0): deploy on Google Cloud Run (`europe-west3`, 2 GiB, 1 vCPU, max 1 instance, Whisper baked into the image, Secret Manager, 1 EUR budget or spend cap), database on Render's free Postgres (recreated every 30 days, data lost). **Deployment postponed to spec 010**: specs 005-009 are implemented locally first; before the setup, check whether Google asks for a validation prepayment (ADR 0007, "When"). Render resources and `.env.render` deleted.
- **Branch now:** `005-ingestion` (issue #9; pushed, **draft PR #10**, CI green on T1). **2026-12-16: spec 005 and `plan.md` approved, `tasks.md` T1-T13. T1 done (`4c6147a`). **2026-12-17: T2 (MiniLM) done** (details in `tasks.md` T2): `Embedder` protocol, `FakeEmbedder`, real-model tests in `tests/test_embeddings.py`, MiniLM cache in CI (`minilm-l6-v2-v1`) and compose (`embeddings-cache`). The second CI run restored the MiniLM cache (checked 2026-12-18). Theory note: `docs/theory/python-typing.md` (type hints, mypy, protocols). **T3 (store batch transcriptions) done 2026-12-17**: migration `21954f26eb32`, full suite 144 passed, 1 skipped (T6), 5 deselected. Compose limit raised to 2G without swap (`0050ac3`). **T4 (`build_chunks()`, `batch_to_segments()`) done 2026-12-18** (`7fb6571`): 13 unit tests, full suite 157 passed, 1 skipped (T6), 5 deselected; two chunking rules decided (plan section 5.1). **T5 (ingest batch transcriptions) done 2026-12-19** (`7c24de0`, details in `tasks.md` T5): `/upload` ingests through `asyncio.to_thread`; fixtures `ingestion_on_test_db`, `app_embedder`, `ingesting_client`; full suite 166 passed, 1 skipped (T6), 5 deselected; checked on the dev database with `psql`. **2026-12-20: plan to finish by 2027-01-15** (section 5); T9 (retry) moved to spec gap G5, phase 9 (worker) cut. **T6 done 2026-12-20** (`8187742`): sessions in the database, full suite 177 passed, 0 skipped, 5 deselected. **T7 done 2026-12-20** (expiry and the sweeper, details in `tasks.md` T7): full suite 183 passed, 0 skipped, 5 deselected. **T8 done 2026-12-20** (sessions ingested wherever they close, details in `tasks.md` T8): full suite 193 passed, 0 skipped, 5 deselected. **T10 done 2026-12-20** (size limits, 413): full suite 201 passed, 0 skipped, 5 deselected. Spec 006 draft runs in a parallel session (worktree branch from `005-ingestion`). **Next: T11** (daily audio quota). `tests/test.py` is Marco's local scratch file, excluded via `.git/info/exclude`.** The rest of this bullet is history. **Spec 005 drafted** (`specs/005-ingestion/spec.md`, commits `f7bb6d5`, `f70d987`): Q1-Q11 answered 2026-12-15. **Next: Marco approves the spec**, including six details Claude filled in (audio duration per row for the quota; "per day" = UTC calendar day; a chunk ends at the first segment boundary at or after 30 s, overlap of one segment; an expired session's close time = last request + `RTSESSION_EXP`; ingestion status pending/done/failed; a request to an expired, not yet closed session closes it and gets 409). Then Claude marks it Approved, fills section 5 (traceability) and drafts `plan.md` (migrations, background task in `lifespan`, size limit before reading the file, retry of failed ingestion, current `sentence-transformers` version from its docs, patterns + SOLID), then `tasks.md`. Who implements each task is decided when it starts. Every change to `main` needs a branch and a PR (ADR 0005).
- Roadmap (`specs/000-vision.md` section 7): 3 security fixes · 4 CI · 5 storage + ingestion · 6 `/ask` with citations · 7 LangGraph agent · 8 RAGAS · 9 worker + multi-service compose · 10 README + CD to Render.
- Still TODO in constitution section 1: LLM provider and model (sentence-transformers pinned in v4.2.0, 2026-12-16).
- **Memory (T13, 2026-12-14; Render spike, 2026-12-15): the API does NOT fit in 512 MiB without swap, nor on Render's free plan** (OOM kill while transcribing `vanilla.wav`; `docs/architecture.md` section 10). Decided by ADR 0007: Cloud Run with 2 GiB; measure again in spec 005 with MiniLM. Measure with swap off (`memswap_limit`), never trust `memory.peak` or `anon` alone. Theory notes: `docs/theory/`.

## 5. Next steps

**Plan to finish by 2027-01-15 (decided 2026-12-20; vision section 7 has the order of cuts):**
- [ ] Week 1 (to 12-27): spec 005 T6, T7, T8, T10, T11 (kept 2026-12-20: constitution section 5 requires a per-user audio limit), T12, T13, merge PR #10. Marco: ADR 0008 LLM provider (Claude drafts; 1 EUR budget, no local LLM in 2 GiB), check the Google Cloud prepayment, write 15-20 question/answer pairs on 3-4 transcripts (expected fragment and timestamp).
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
- [ ] Cheat sheet (not on this computer): add the T13 commands (`memswap_limit` override, `docker exec ... cat /sys/fs/cgroup/...`, `docker inspect` for `OOMKilled`). Also (spec 005 T2): `pip freeze > %TEMP%\before.txt` + `fc` to compare installs; `pip check`; `pip install -r ... --dry-run`; `git push -u origin <branch>`.
- [ ] `python -m pytest tests\test_auth.py` alone fails `test_import_runs_no_commands` (`app` has no attribute `main` if nothing imported it first); the full suite passes. Small test fix, own commit.
- [ ] **Spec 005**: approve the spec, then `plan.md`, `tasks.md`, implementation. Then the rest of the roadmap.

## 6. Decisions already made for future specs

**005-ingestion** (spec drafted; the points below are now decided in `specs/005-ingestion/spec.md` section 7, kept here until the spec is approved):
- `batch_transcription` stores the date-time the request was received (2026-11-16).
- ADR 0002: new table `RealTimeTranscription` (N:1 `RealTimeSession`; `id`, `session_id` FK, received date-time, full Whisper output). `RealTimeSession` keeps only `session_id`, `username`, create/close dates. Each `/broadcast` writes its row immediately.
- Open: expiry after a restart (the in-memory owner check by `username` is done, spec 003 AC-3.5), ingestion at close or per request, JSONB vs JSON, timestamptz UTC, embedding `start_time`/`end_time` vs request times, bug `timedelta(RTSESSION_EXP)` = days in `/broadcast` (`app/main.py:227`).
- Bug (found in spec 003 T4): `IWord.lastDetectedBy` has `default=0` on a foreign key to `users.username` (`app/models.py:29`), so `IWord(word=...)` in `/addIwords` fails unless a user `"0"` exists. Likely fix: `nullable=True`, no default (a word nobody has detected yet has no user); passing `None` is not enough, SQLAlchemy then applies the default (use `null()`). Needs a migration and a test.
- When done, update spec 001 and `docs/architecture.md` section 2.

**010-readme-cd** (not implemented; target is now Cloud Run, ADR 0007; the notes below were written for Render):
- Cloud Run setup (ADR 0007): check prices and the prepayment first; bake Whisper into the `Dockerfile`; Google Cloud project + billing + 1 EUR budget or spend cap; Secret Manager; deploy with `--port 8000`, `europe-west3`, 2 GiB, 1 vCPU, max 1 instance; verify the request timeout, how an OOM shows, spend caps. A new free Render database.
- `alembic upgrade head && uvicorn ...`: IF the migration fails THEN the API SHALL NOT start. Locally in the compose `command`; on Cloud Run in the container command (the default startup probe allows 240 s). On Render it was the Docker Command (pre-deploy command is paid only: https://render-www.onrender.com/changelog/predeploy-command).
- The free Render database expires every 30 days: write the procedure to recreate it (new database, migrations, admin, update the Cloud Run settings). Never migrate in `docker build` (password in image layers, constitution section 5).
- Safe because the free tier has one instance and `upgrade head` is a no-op when up to date; failed migrations roll back (`context.begin_transaction()`).
- Candidate checks: Alembic exit code, `alembic current` == `alembic heads`, `/health` comparing revisions, Render health check (https://render.com/docs/deploys#zero-downtime-deploys; check it applies to free tier).
- Fix forward, never edit an applied migration; expand/contract (https://martinfowler.com/bliki/ParallelChange.html).
- Render risks: background workers may not be free, free Postgres expires, no Docker Compose (use `render.yaml`).
