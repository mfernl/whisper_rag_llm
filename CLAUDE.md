# CLAUDE.md — whisper_rag_llm

> Loaded at the start of every session: **how we work** and **where to pick up**. Keep it short; history lives in `specs/*/tasks.md` and git.
> Last updated: 2026-12-05.

## 1. How Claude works in this project

- **English everywhere**: conversations, code, commits, specs, docs. Answer step by step.
- **No `§` sign**: write "section N" (Marco can't type `§`).
- **English practice**: point out Marco's *big* grammar or spelling mistakes briefly at the start of the reply, with the corrected phrase. Ignore small slips.
- **Before every task, Claude asks Marco who does it** (with a suggestion based on the split below). Specs, plans, tasks and docs never record who did a task (decided 2026-12-01).
- **Split of work (agreed 2026-12-01, replaces "never give the solution"; now the default suggestion):**
  - **Claude does on its own, Marco reviews:** drafts of `spec.md`/`plan.md`/`tasks.md`, ADRs, docs, CLAUDE.md, the cheat sheet, commit messages, PR descriptions, closing specs; **boilerplate** (known patterns Marco already did once, e.g. env-var settings, `with SessionLocal()`, removing prints, Pydantic schemas); **config** (CI YAML, compose, Dockerfile, `render.yaml`, requirement pins, pytest options); mechanical tests; consistency checks and code review.
  - **Marco decides:** scope and non-goals, trade-offs, answers to open questions, approving each spec before implementation, merging.
  - **Marco implements, Claude mentors** (hints, guiding questions, skeletons with `TODO`s, criteria to check; diagnose from pasted code/output): the core learning features (auth/JWT design, test DB setup, chunking and embeddings, retrieval, the agent, RAGAS) and their tests.
  - **Marco may take any C task he finds interesting** (decided 2026-12-01): he tries it, Claude reviews it, corrects it, adds what's missing, and then explains the finished task in full, as if Claude had written it (what each part does and why), pointing out what Marco's version got right and what changed.
  - **First time a pattern or tool appears** (e.g. the first GitHub Actions workflow): Claude writes it and explains each block; Marco asks questions.
  - Lighter process: no separate clarify/analyze rounds; Claude's drafts carry an "Open questions" section that Marco answers. If a task's category is unclear, Claude asks in one line.
- **Design patterns + SOLID**: at each new feature's `plan.md` (Phase 5 on, and 003), suggest fitting patterns with *why* and a source link; say so when none is needed. Point out the SOLID principles that matter.
- **Always cite sources** for claims about techniques and tools, and explain *why* for proposals about how Marco should work. Mark Claude's own judgment as such. SDD background and references: `docs/sdd.md`.
- LangChain, LangGraph and RAGAS change fast: **check the current docs** before guiding those phases.
- **Tests**: every test has a docstring `"Spec NNN AC-x.y: ..."` (constitution section 3).
- **Context**: read files only when a task needs them; don't re-read what's already in the conversation.

## 2. Environment and gotchas

- Windows, **cmd.exe**, venv `.venv`, **Python 3.11.9** (torch CPU build). Dockerfile uses `python:3.11-slim-bookworm` (patch differs on purpose).
- Commands: `chuleta_comandos_rag_llm.md` (Spanish, git-ignored; update it with every new command). Tests: `python -m pytest -v tests\test_db.py` **from the repo root** (`conftest.py` lives there).
- Outside compose use `POSTGRES_HOST=127.0.0.1`, not `localhost` (`::1` hangs).
- **Never run `docker compose down -v` on the real project** (deletes the dev volume). Use a throwaway project (`-p name`) for such checks.
- Tests need Docker running (testcontainers fixture fails, doesn't skip).
- `pytest -r` needs letters (`-rs`), otherwise it eats the path.
- If uvicorn's reloader gets stuck after a failed startup: `docker compose restart server_fastAPI`.
- After scripted edits, check for tabs (`\t` once turned `tests\test_db.py` into `tests<TAB>est_db.py`).
- `gh` is not installed: Marco opens PRs and issues in the browser. Keep GitHub's default merge message (issues and PRs share one number sequence).

## 3. Workflow (SDD, spec-anchored)

Per spec: issue + branch `NNN-name` → `spec.md` (EARS criteria) → `plan.md` (new work only) → `tasks.md` → implement (test first, one commit per task) → update the spec → PR (+ green CI from spec 004 on) → merge with a merge commit.
Shared rules: `specs/constitution.md` (v3.4.0). Decisions: `docs/decisions/` (next: 0005). Architecture: `docs/architecture.md`.

## 4. Current state

- **Phase 1** (data model, `specs/001-data-model`) and **Phase 2** (Postgres + pgvector + Alembic, `specs/002-postgres-pgvector`): **closed**. PR #1 merged 2026-11-29 (`2fcc8b3`). `tests\test_db.py`: 18 passed.
- **Branch now:** `003-security-fixes` (from `main`).
- Roadmap (`specs/000-vision.md` section 7): 3 security fixes · 4 CI · 5 storage + ingestion · 6 `/ask` with citations · 7 LangGraph agent · 8 RAGAS · 9 worker + multi-service compose · 10 README + CD to Render.
- Still TODO in constitution section 1: sentence-transformers version (Phase 5), LLM provider and model.
- Open risk: torch + Whisper tiny + MiniLM in 512 MB (measure early in Phase 4).

## 5. Next steps

- [x] ADR 0003 keep SQLAlchemy (2026-12-01; supersedes `razonamiento.md`).
- [ ] Decide what to do with `instrucciones.txt` (git-ignored, out of date).
- [ ] **Spec 003 security fixes** — issue #3, one spec (security + session handling, decided 2026-12-01). `spec.md`, `plan.md` and `tasks.md` (T1-T14) done 2026-12-01. T1-T4 done (T4: remove `ADMIN_*`/`USER_*` from the local `.env`). **ADR 0004 (2026-12-03): one `users` table with `is_admin`, `admins` dropped, no `admin_` prefix**; spec/plan/tasks updated. T5 done 2026-12-03 (migration `d62e087f970e`, AC-7.5 added). T6 done 2026-12-03. T7 done 2026-12-03 (`app/auth.py`; `get_current_principal(token, db)` pulled forward from T8). T8 done 2026-12-03 (Bearer header, `require_user`, form login, AC-3.5 session owner by username; Swagger "Authorize" check still manual). T9 done 2026-12-04 (one session per request, AC-5.1). T10 done 2026-12-04 (`refresh_token` table, migration `d822794a82e7`, spec 001 R4). T11 done 2026-12-05 (`/login` returns a refresh token, `POST /refresh` rotates it, reuse revokes the family). T12 done 2026-12-05 (`/logout` revokes the family; spec Q14). T13 done 2026-12-05 (`require_admin` on the six admin endpoints, `/register` body). **Next: T14** (close the spec) and the PR.
  - G10 (constitution section 5), lines as of `2fcc8b3`: `"soyadmin"` bypass `app/main.py:131`; `verify_exp: False` at `:136`, `:165`, `:274`, `:372`; JWT payload printed `:137`, token expiry printed `:106`; admin credentials as query params in `/register` `:473`.
  - `SECRET_KEY` from `subprocess.run(["openssl", ...])` at import time (`:30`): breaks test collection without `openssl`; read it from the environment.
  - Tests in `tests/test_fastapi.py` skipped "spec 003": API tests can't see the `user` fixture's data (use `dependency_overrides[get_db]` or a committing fixture with cleanup); tests without a DB fixture depend on order; no fixtures for `gyarados` and admin `Marco`. Leftovers: `@pytest.mark.asyncio` next to the skips, say *why* in skip reasons, re-check which spec owns the `soyadmin` tests and `test_word_error_rate` (GPU → 004?).
- [ ] **Spec 004 CI**: GitHub Actions on push/PR, install `requirements-dev.txt`, exclude/rewrite GPU tests. Also replace `httpx==0.28.1` with `httpx2` (Starlette 1.10 `TestClient` warns that `httpx` is deprecated; `tests/test_fastapi.py:5` imports `httpx`; constitution section 1 amendment), decided 2026-12-04.
- [ ] **Spec 005 ingestion** and the rest of the roadmap.

## 6. Decisions already made for future specs

**005-ingestion** (not implemented):
- `batch_transcription` stores the date-time the request was received (2026-11-16).
- ADR 0002: new table `RealTimeTranscription` (N:1 `RealTimeSession`; `id`, `session_id` FK, received date-time, full Whisper output). `RealTimeSession` keeps only `session_id`, `username`, create/close dates. Each `/broadcast` writes its row immediately.
- Open: expiry after a restart (the in-memory owner check by `username` is done, spec 003 AC-3.5), ingestion at close or per request, JSONB vs JSON, timestamptz UTC, embedding `start_time`/`end_time` vs request times, bug `timedelta(RTSESSION_EXP)` = days in `/broadcast` (`app/main.py:227`).
- Bug (found in spec 003 T4): `IWord.lastDetectedBy` has `default=0` on a foreign key to `users.username` (`app/models.py:29`), so `IWord(word=...)` in `/addIwords` fails unless a user `"0"` exists. Likely fix: `nullable=True`, no default (a word nobody has detected yet has no user); passing `None` is not enough, SQLAlchemy then applies the default (use `null()`). Needs a migration and a test.
- When done, update spec 001 and `docs/architecture.md` section 2.

**010-readme-cd** (not implemented):
- `alembic upgrade head && uvicorn ...`: IF the migration fails THEN the API SHALL NOT start. Locally in the compose `command`; on Render in the Docker Command (pre-deploy command is paid only: https://render-www.onrender.com/changelog/predeploy-command). Never migrate in `docker build` (password in image layers, constitution section 5).
- Safe because the free tier has one instance and `upgrade head` is a no-op when up to date; failed migrations roll back (`context.begin_transaction()`).
- Candidate checks: Alembic exit code, `alembic current` == `alembic heads`, `/health` comparing revisions, Render health check (https://render.com/docs/deploys#zero-downtime-deploys; check it applies to free tier).
- Fix forward, never edit an applied migration; expand/contract (https://martinfowler.com/bliki/ParallelChange.html).
- Render risks: background workers may not be free, free Postgres expires, no Docker Compose (use `render.yaml`).
