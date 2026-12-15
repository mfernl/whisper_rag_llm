# Spike: does the API fit in Render's free 512 MB?

- Status: **done**, 2026-12-15. Answer: **it does not fit** (Render: "Ran out of memory (used over 512MB)").
- Date: planned 2026-12-14, run 2026-12-15
- Why: spec 004 T13 showed that the API with Whisper tiny is OOM-killed in Docker with 512 MiB and no swap (`docs/architecture.md` section 10). Render's docs say nothing about swap or about what happens when a service runs out of memory, so only a real deploy answers it. The answer decides what to do about memory before spec 005 (constitution section 2).
- Output: knowledge, not code. A spike is a short, time-boxed experiment to answer a question ([Agile Alliance: spike](https://agilealliance.org/glossary/spike/)). The result goes into `docs/architecture.md` section 10; this file keeps the plan and the raw notes.

## What Render's docs say (checked 2026-12-14)

| Fact | Source |
|---|---|
| Free web service: 0.1 CPU, 512 MB RAM | [compute plans](https://render.com/docs/compute-plans) |
| Swap, out-of-memory events: not documented | (searched: free, web-services, docker, service-metrics, deploys) |
| No Shell, no one-off jobs on free; pre-deploy command is paid only | [free](https://render.com/docs/free), [deploys](https://render.com/docs/deploys) |
| Free Postgres: one per workspace, expires after 30 days (deleted 14 days later), 1 GB | [free](https://render.com/docs/free#free-postgres) |
| pgvector: PostgreSQL 13 and later, `CREATE EXTENSION vector` (our first migration does it) | [extensions](https://render.com/docs/postgresql-extensions) |
| External connections always use TLS; `sslmode=disable` is rejected | [creating and connecting](https://render.com/docs/postgresql-creating-connecting) |
| Default `PORT` 10000, can be overridden with the env var | [web services](https://render.com/docs/web-services) |
| Metrics page shows memory usage | [service metrics](https://render.com/docs/service-metrics) (on the free plan the memory and CPU charts are paid only, seen in the dashboard on 2026-12-15) |
| Free services spin down after 15 min idle (about 1 min to wake), file system wiped | [free](https://render.com/docs/free) |

Consequences: migrations and the admin are created **from the developer's PC** through the external URL. SSL needs no code change: psycopg uses libpq, which reads `PGSSLMODE` ([libpq environment variables](https://www.postgresql.org/docs/current/libpq-envars.html)). Whisper downloads again on every start. With 0.1 CPU, transcribing will be much slower than locally.

## Steps

**In the Render dashboard (Marco):**

1. *New → Postgres*: name `whisper-rag-db`, **PostgreSQL 18** (constitution section 1), Free, a region (e.g. Frankfurt). The web service must be in **the same region** (internal connections).
2. Create `.env.render` in the repo root (git-ignored by `.env.*`) from the database's **external** connection details:
   ```
   POSTGRES_HOST=<external host, e.g. dpg-xxxx.frankfurt-postgres.render.com>
   POSTGRES_PORT=5432
   POSTGRES_USERNAME=...
   POSTGRES_PASSWORD=...
   POSTGRES_DB=...
   PGSSLMODE=require
   ```
   Easy to get wrong (it happened in the run): the dashboard's *Hostname* is the **internal** one; the external host is the one inside the *External Database URL* and ends in `.render.com`. `PGSSLMODE` is not in the dashboard: add it by hand.
3. *New → Web Service*: the GitHub repo, branch `main` (after spec 004 is merged), Language **Docker**, instance **Free**, same region. Environment variables:
   - `POSTGRES_HOST` = the **internal** hostname (`dpg-xxxx-a`), `POSTGRES_PORT=5432`, `POSTGRES_USERNAME`, `POSTGRES_PASSWORD`, `POSTGRES_DB`
   - `SECRET_KEY` = a new random key (`python -c "import secrets;print(secrets.token_urlsafe(32))"`), not the local one
   - `PORT=8000` (the `Dockerfile` runs uvicorn on 8000)
   - Auto-deploy: off.
   The first deploy fails at startup (no tables yet). Expected.

**From the PC (Claude, with `.env.render`):**

4. `alembic upgrade head` against the Render database; create a throwaway admin. Then *Manual Deploy* (or *Restart*) in the dashboard.
5. When the logs say `Application startup complete`: log in and `PUT /upload` with `test_audio/vanilla.wav` to the Render URL; time it. Meanwhile, in the dashboard, watch **Logs**, **Events** and **Metrics → Memory**.

**Reading the result:**

6. - The upload answers and the service doesn't restart → it fits on Render (Render may count memory differently, or give swap). Note the memory chart's peak.
   - The request fails, the instance restarts, or memory hits 512 MB and drops → it doesn't fit. Note what Render shows (log line, event), so a future OOM is recognised.
   - Startup itself fails for memory → it doesn't fit even idle.

**Clean up and record:**

7. Suspend or delete the web service; delete the database (only one free one per workspace). Delete `.env.render`.
8. Add the result, the date and the method to `docs/architecture.md` section 10, mark this file "done", and record the memory decision options for spec 005.

## Notes

- The service URL is public while it runs: only the test audio and a throwaway admin are used; `/register` is admin-only.
- If the free service is suspended for "high service-initiated traffic" (Render's free page), note it; it is not the memory result.

## Results

Run on 2026-12-15, Frankfurt, PostgreSQL 18, web service on the Free instance from `main` at `0712329`, Whisper `tiny`, one request.

| Time (UTC) | What happened | Source |
|---|---|---|
| 10:56:00 | `POST /login` 200 in 2.3 s; `PUT /upload` with `test_audio/vanilla.wav` (`iWordDetection=false`) starts; the audio is saved and Whisper starts (`FP16 is not supported on CPU; using FP32 instead`) | client script, service log |
| +1:38 | transcription at 66 % (2200 of 3312 frames, about 22 frames/s) | service log |
| +1:55 | the progress bar prints 2200 frames again: no progress since 1:38 | service log |
| about 11:00 | **Event "Instance failed: Ran out of memory (used over 512MB) while running your code."**; log: `Instance srv-... restarted`; the client gets **502 Bad Gateway after 241.3 s**, empty body | Events tab, service log, client |
| 11:01 | `GET /openapi.json` answers 502 in 0.6 s with header `x-render-routing: no-deploy`: no instance running for a while after the kill | client |

**Answer: the API does not fit in Render's free 512 MB.** Render gives no swap or extra room that saves it: the same request that was OOM-killed locally with swap off (`docs/architecture.md` section 10, runs 2 and 3) is OOM-killed on Render. Startup and login fit.

How to recognise a future OOM on the free plan (no memory chart): the **Events** tab says "Ran out of memory (used over 512MB)"; the log shows `Instance ... restarted` with no error from the app; clients get 502 from Render's proxy, then `x-render-routing: no-deploy` until the instance is back.

Method notes:
- Steps 4 and 5 ran from Git Bash with `.env.render` exported into one shell (`set -a; . ./.env.render; set +a`). `alembic current` = `alembic heads` = `d822794a82e7` after the migration.
- The throwaway admin (`spike_admin`) was created by calling `create_admin()` directly with a random password (`secrets.token_urlsafe`), because `python -m app.create_admin` needs a terminal for `getpass`. The password stayed in a file outside the repo.
- The client was a small Python script with `httpx2` (ADR 0006), password read from that file, timeout 30 min.
- A log line about port binding (`Docs on specifying a port: https://render.com/docs/web-services#port-binding`) appeared before the login, only a fragment was copied. The app answered on `PORT=8000`, so it did not block the spike; check it in spec 010.

Limits: one request, one short file (7 s); no memory number, only Render's "over 512MB"; the cause of the progress-bar stall at 66 % is not known (memory pressure is the likely one, Claude's judgment).

Decision that followed: ADR 0007 (the API moves to Google Cloud Run, the database stays on Render's free Postgres).

Clean-up (step 7): the deployment waits until spec 010 (ADR 0007, section "When"), and a free database expires after 30 days anyway, so the Render web service and database are deleted now and `.env.render` with them; spec 010 creates a new free database.
