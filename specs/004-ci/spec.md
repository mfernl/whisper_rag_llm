# 004 — Continuous integration with GitHub Actions

- **Status:** Implemented 2026-12-14 (T1-T14 done; every check in section 5 passes, AC-2.2 at the merge). Approved 2026-12-08. Section 7 answered 2026-12-07
- **Phase:** 4
- **Issue / branch:** #5 · `004-ci` (the PR closes #5)
- **Last updated:** 2026-12-14 (closed: section 5 filled, gaps resolved; AC-8.1 result: the API does not fit in 512 MiB without swap). 2026-12-11 (scope change, Q8: English snake_case keys for `/hoststatus` and `/appstatistics`; AC-4.5, AC-5.1, AC-5.2 reworded). 2026-12-09 (AC-4.6 added: bug found in T5). 2026-12-08 (approved). 2026-12-07 (Q1-Q7 answered; AC-1.1, AC-4.4, R6 rewritten; AC-2.3 added; `test_word_error_rate` has no assert)
- **Related:** `docs/decisions/0001-branch-per-spec-and-ci.md`, `docs/decisions/0005-every-change-through-a-pull-request.md` and `0006-httpx2-for-tests.md` (new, this spec), `specs/constitution.md` (section 1 stack, section 2 memory risk, section 3 quality gates), `specs/003-security-fixes/spec.md` (out of scope: tests needing audio, Whisper or a GPU)

> New work, not retroactive: section 3 describes the code **as it is now** (line numbers as of `0ad62d1`),
> and section 4 describes what it must do when this spec is implemented.

---

## 1. Context

ADR 0001 decided that every push and pull request runs the test suite on GitHub Actions, and that a pull request is merged only when that run is green (constitution section 3). Today the suite only runs by hand on Marco's machine, so nothing enforces that rule.

Two things stop the suite from running on a GitHub runner as it is:

1. **Tests written for a machine with a GPU.** 14 tests in `tests/test_fastapi.py` are skipped with "spec 004": they need Whisper, the audio files, or a CUDA GPU (`torch.cuda`, `nvidia-smi`). GitHub's standard runners have no GPU ([GitHub-hosted runners](https://docs.github.com/en/actions/using-github-hosted-runners/using-github-hosted-runners/about-github-hosted-runners)). They also still use query tokens and `soyadmin`, which spec 003 removed.
2. **Paths that only work on one machine.** The tests open `../test_audio/...` (relative to the working directory, outside the repo), and the app saves the Whisper model to `/user_home/.cache/whisper`, a folder that only exists in the Docker image.

The spec also covers two smaller items that were already assigned to Phase 4: replacing `httpx` with `httpx2` (decided 2026-12-04), and measuring whether torch + Whisper tiny fit in 512 MB (constitution section 2, "measure early in Phase 4").

## 2. Scope

### In scope
- A GitHub Actions workflow that runs the whole suite on every push and on every pull request to `main`, with Python 3.11, `requirements-dev.txt` and the CPU build of torch.
- The integration tests run in CI against the same pgvector image as locally (testcontainers; Docker is installed on Ubuntu runners, [runner images](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md)).
- A ruleset on `main` that blocks merging a pull request until CI is green (constitution section 3), and with it the end of direct pushes to `main` (Q7): constitution section 4 amendment, ADR 0005.
- Rewriting the 14 "spec 004" tests in `tests/test_fastapi.py` so they run on a CPU with header tokens; the benchmarks are marked and left out of the default run (Q2), and the word error rate test is split into a CI check and a benchmark (Q4).
- Test audio paths relative to the repo; the Whisper model folder from the environment.
- `/hoststatus` works on a machine without a GPU (Q3). Today it crashes with a 500 on any CPU-only machine, Render included.
- Renaming the response keys of `/hoststatus` and `/appstatistics` to English snake_case, like `/appstatus` (Q8, added 2026-12-11).
- Replacing `httpx==0.28.1` with `httpx2` (constitution section 1 amendment; section 1 asks for an ADR for any stack change, ADR 0006).
- Measuring the memory of the API with Whisper tiny loaded under a 512 MB limit, and recording the result (Q5).

### Out of scope
| Item | Where it goes |
|---|---|
| The 6 tests skipped with "spec 005" (real-time sessions in the database, the `IWord.lastDetectedBy` bug) | `005-ingestion` |
| Linting or formatting checks (ruff) in CI | A later spec (Q6) |
| Building or pushing the Docker image in CI, deploying to Render | `010-readme-cd` |
| Running the tests on a GPU runner | Not planned (paid runners) |
| Renaming tests and messages from Spanish to English | Not planned |

## 3. Components (current state)

### 3.1 How the suite runs today
- By hand, from the repo root: `python -m pytest -v` (`conftest.py` lives there). The last full run gave 109 passed, 20 skipped (2026-12-05).
- `conftest.py` starts a throwaway `pgvector/pgvector:0.8.7-pg18-bookworm` container with testcontainers, sets `POSTGRES_*` and a test `SECRET_KEY`, and runs `alembic upgrade head`. With Docker off it fails (spec 002 AC-5.2), so in CI Docker must be available.
- No other secrets are needed: the database and the signing key come from the fixtures.
- There is no `.github/` folder.

### 3.2 Dependencies
- `requirements-dev.txt` includes `requirements.txt` plus testcontainers, pytest, pytest-asyncio and `httpx==0.28.1`.
- `requirements.txt` pins `torch==2.15.0`. On Linux a plain `pip install torch` gets the CUDA build, which is several GB; the Dockerfile installs the CPU build first from `https://download.pytorch.org/whl/cpu` ([PyTorch install selector](https://pytorch.org/get-started/locally/)).
- `openai-whisper` decodes audio with the `ffmpeg` program ([openai-whisper README, Setup](https://github.com/openai/whisper#setup)); the Dockerfile installs it with `apt-get`.

### 3.3 Whisper model
- `load_whisper()` (`app/main.py:54`) loads `tiny` on `DEVICE = "cpu"` (`:40`) into `download_root="/user_home/.cache/whisper"`. That path only exists in the image (`Dockerfile`, `mkdir -p /user_home/.cache/whisper`). On a runner or on Windows the model would be downloaded to a folder the user may not be allowed to create.

### 3.4 The "spec 004" tests in `tests/test_fastapi.py`
| Test | Needs | Note |
|---|---|---|
| `test_transmision` (`:63`), `test_upload_notWavFile` (`:85`), `test_broadcastnotWavFile` (`:100`), `test_transmision_w_session_closed` (`:119`), `test_subir_archivo_real` (`:161`), `test_subir_archivos_RT` (`:179`) | Whisper, files in `../test_audio` or `../audio_chopeado` | Functional tests of `/upload`, `/broadcast` and the real-time sessions |
| `test_word_error_rate` (`:425`) | Whisper, `../test_audio/vanilla.wav` | Transcribes the file 10,000 times and prints the average WER; **asserts nothing** (Q4) |
| `test_appstatus` (`:204`), `test_appstatistics` (`:222`) | An admin token | Access control already tested in `test_auth.py::TestAdminEndpoints`; only the response body is unchecked |
| `test_hoststatus` (`:214`) | A GPU | The endpoint itself calls `torch.cuda` and `nvidia-smi` (`app/main.py:503-508`) |
| `test_subir_archivo_async` (`:234`), `test_subir_archivos_varias_sesiones_RT` (`:291`), `test_battlefield` (`:340`), `test_subir_archivo_async_word_detection` (`:479`) | Whisper, audio, a CUDA GPU | Load tests or benchmarks: they measure GPU memory and timings, and their asserts depend on the machine |

- The audio files are in git: `test_audio/` (4 files, 19 MB) and `audio_chopeado/` (5.3 MB).
- `tests/test_fastapi.py` creates `client = TestClient(app)` at module level (`:19`) and writes `pruebas.log` with `logging.basicConfig` (`:22`). `*.log` is git-ignored.

### 3.5 `/hoststatus`
- `requestHostStatus()` (`app/main.py:496`) reads GPU memory with `torch.cuda.get_device_properties(0)` and the temperature with `nvidia-smi`. Without a GPU the first call raises, so the endpoint answers 500.

## 4. Requirements and acceptance criteria

### R1. The suite runs on every push and pull request
**As** the developer, **I want** the whole suite to run on GitHub on every push and pull request, **so that** a red test is seen before merging, not after.

- **AC-1.1** WHEN a commit is pushed to `main`, or a pull request to `main` is opened or updated (Q1), THE CI SHALL run the whole test suite on a GitHub-hosted Ubuntu runner with Python 3.11, installing `requirements-dev.txt`.
- **AC-1.2** WHEN the CI installs the dependencies, THE CI SHALL install the CPU build of torch with the same version pin as `requirements.txt` and the `Dockerfile`, and `ffmpeg`.
- **AC-1.3** WHEN the CI runs the suite, THE CI SHALL run the integration tests against `pgvector/pgvector:0.8.7-pg18-bookworm` through testcontainers, so none of them is skipped or fails because Docker is missing (constitution section 3).
- **AC-1.4** IF any test fails or errors, THEN THE CI run SHALL fail, and the log SHALL show which test failed.
- **AC-1.5** WHEN the CI run ends, THE CI SHALL print the reason of every skipped test (`pytest -rs`), so a skip can be reviewed as constitution section 3 asks.
- **AC-1.6** WHEN the workflow runs, THE CI SHALL need no repository secrets, and its `GITHUB_TOKEN` SHALL have read-only access to the repository contents (least privilege, [Secure use reference: GITHUB_TOKEN](https://docs.github.com/en/actions/reference/security/secure-use#use-the-github_token-with-least-privilege)).

### R2. A pull request merges only with green CI
**As** the developer, **I want** GitHub to block merging a pull request whose CI is not green, **so that** the constitution section 3 gate doesn't depend on my memory.

- **AC-2.1** WHILE the CI run on a pull request to `main` is failing, pending or missing, THE repository SHALL NOT allow merging it (a branch ruleset with a required status check, [About rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets)).
- **AC-2.2** WHEN the CI run on a pull request is green, THE repository SHALL allow the merge with a merge commit (the workflow in CLAUDE.md section 3).
- **AC-2.3** IF a commit is pushed directly to `main`, or `main` is force-pushed or deleted, THEN THE repository SHALL reject it, for every user, the owner included (Q7, no bypass list).

### R3. The suite runs on any machine, without a GPU
**As** the developer, **I want** the tests to find their files and the model without paths that only exist on my machine or in the image, **so that** the same command works locally and in CI.

- **AC-3.1** WHEN a test opens an audio file, THE test SHALL build its path from the repo root (e.g. from `conftest.py`'s folder), so the suite passes when run from the repo root on Windows and on Linux.
- **AC-3.2** WHEN the app loads the Whisper model, THE SYSTEM SHALL use the folder in the `WHISPER_CACHE_DIR` environment variable, and `/user_home/.cache/whisper` when it is not set, so the image and the compose volume keep working unchanged.
- **AC-3.3** WHEN the default suite runs, NO test SHALL call `torch.cuda` or `nvidia-smi`.

### R4. Audio and status endpoints are tested on CPU
**As** the developer, **I want** the upload, real-time and status endpoints tested in CI, **so that** a change that breaks transcription is caught before merging.

- **AC-4.1** WHEN a logged-in user uploads `test_audio/vanilla.wav` to `/upload` with the token in the `Authorization` header, THE SYSTEM SHALL answer 200 with a non-empty transcription.
- **AC-4.2** IF a user uploads a file that is not `.wav` to `/upload` or `/broadcast`, THEN THE SYSTEM SHALL reject it with an error status and transcribe nothing (exact status as the endpoints return today; recorded in the plan).
- **AC-4.3** WHEN a user creates a real-time session, sends the chunks in `audio_chopeado/` to `/broadcast` and closes the session, THE SYSTEM SHALL answer 200 to each step; IF a chunk is sent after the session is closed, THEN THE SYSTEM SHALL reject it.
- **AC-4.4** WHEN `vanilla.wav` is transcribed once through `/upload`, THE SYSTEM SHALL reach a word error rate against its reference text at or below a threshold fixed in the plan (Q4).
- **AC-4.5** WHEN an admin calls `/appstatus` or `/appstatistics`, THE SYSTEM SHALL answer 200 with exactly the keys listed in the plan (`/appstatistics`: the English keys of Q8).
- **AC-4.6** IF transcription fails in `/upload` or `/broadcast`, THEN THE SYSTEM SHALL delete the temporary audio file and let the original error through. (Added 2026-12-09, found in T5: `path_archivo` was assigned inside the `try` after the transcription call, so the `finally` raised `UnboundLocalError`, hid the real error and left the file on disk.)

### R5. `/hoststatus` works without a GPU
**As** the admin, **I want** `/hoststatus` to answer on a server without a GPU, **so that** it works on Render and in CI.

- **AC-5.1** WHEN an admin calls `/hoststatus` on a machine without CUDA, THE SYSTEM SHALL answer 200 with the CPU and RAM usage and every GPU key present with a `null` value (Q3; key names as Q8).
- **AC-5.2** WHEN an admin calls `/hoststatus` on a machine with CUDA, THE SYSTEM SHALL return the GPU device, memory and temperature under the Q8 keys, with the same keys as AC-5.1 (not checked in CI; checked by hand if a GPU is at hand).

### R6. Benchmarks don't run by default
**As** the developer, **I want** the load tests and benchmarks kept out of the default run, **so that** CI stays fast and its result doesn't depend on the runner's speed.

- **AC-6.1** WHEN `python -m pytest` runs with no extra options, THE suite SHALL NOT run the benchmarks: the 4 load tests and the many-run word error rate average (Q2, Q4).
- **AC-6.2** WHEN a developer asks for them explicitly (Q2), THE benchmarks SHALL run on CPU, with a header token, and report their timings without asserting on GPU memory.

### R7. The test HTTP client is `httpx2`
- **AC-7.1** WHEN the test dependencies are installed, THE SYSTEM SHALL install `httpx2` (pinned) instead of `httpx`, and constitution section 1 and `requirements-dev.txt` SHALL name the same version.
- **AC-7.2** WHEN the suite runs, THE output SHALL NOT show Starlette's `httpx` deprecation warning.

### R8. The 512 MB risk is measured
- **AC-8.1** WHEN the API container runs with the compose 512 MB limit and the Whisper tiny model loaded, and transcribes `vanilla.wav`, THE peak memory SHALL be measured and recorded with the date and method in `docs/architecture.md` and constitution section 2 (Q5). MiniLM is measured in Phase 5 when it is added.

## 5. Traceability

| Criterion | How it is checked (test or command) | Passes today? |
|---|---|---|
| AC-1.1 | Open the 004 PR: the run appears in the PR checks; after the merge, a run for the push to `main` | Yes (2026-12-14: run 49379717245 on `c8b4bfe` green in the PR checks; the run for the push to `main` is checked after the merge) |
| AC-1.2 | CI log: `pip show torch` shows `2.15.0+cpu`; `ffmpeg -version` step | Yes (2026-12-08, T1: log shows `torch 2.15.0+cpu` and `ffmpeg -version`; same steps green on 2026-12-14) |
| AC-1.3 | CI log: `tests/test_db.py` and `tests/test_auth.py` pass, none skipped | Yes (2026-12-08, T1; 2026-12-14 locally: `test_db.py` 27 and `test_auth.py` 78 passed, none skipped) |
| AC-1.4 | A throwaway commit with a failing test turns the run red (then reverted) | Yes (2026-12-14, T12: draft PR #7 with a failing test, `test` red) |
| AC-1.5 | CI log ends with the `SKIPPED [...] reason` summary | Yes (2026-12-08, T2; 2026-12-14 locally: 6 `SKIPPED [...]` lines, each naming spec 005) |
| AC-1.6 | Workflow file: `permissions: contents: read`, no `secrets.*` | Yes (2026-12-14: `permissions: contents: read`, no `secrets.` in the workflow) |
| AC-2.1 | Ruleset on `main`; the PR shows "Merging is blocked" while CI runs or is red | Yes (2026-12-14, T12: PR #7 showed "Merging is blocked due to failing merging requirements") |
| AC-2.2 | The 004 PR itself merges after green CI | At the merge of the 004 PR |
| AC-2.3 | `git push` of a throwaway commit straight to `main` is rejected (then the local commit is dropped) | Yes (2026-12-14, T12: `GH013: Repository rule violations`; force push and deletion rely on the ruleset settings, not tried on the real `main`) |
| AC-3.1 | Suite passes from the repo root locally and in CI | Yes (2026-12-14: 124 passed, 6 skipped, 5 deselected locally from the repo root; CI green) |
| AC-3.2 | Test: with `WHISPER_CACHE_DIR` set, `load_whisper` uses it (mocked `whisper.load_model`); without it, the default | Yes (2026-12-14: `TestWhisperCacheDir` in `tests/test_app_startup.py`) |
| AC-3.3 | `grep -n "torch.cuda\|nvidia-smi" tests/` finds nothing outside benchmark tests | Yes (2026-12-14: the only match is `test_hoststatus_without_gpu`, which patches `torch.cuda.is_available` to `False` so the test runs without a GPU) |
| AC-4.1 - AC-4.5 | The rewritten tests in `tests/test_fastapi.py` (names in the plan) | Yes (2026-12-14: `test_upload_wav_returns_transcription` 4.1; `test_upload_rejects_non_wav`, `test_broadcast_rejects_non_wav` 4.2; `test_realtime_session_flow`, `test_broadcast_after_close_rejected` 4.3; `test_word_error_rate_below_threshold` 4.4; `test_appstatus`, `test_appstatistics` 4.5) |
| AC-4.6 | `test_upload_deletes_temp_file_when_transcription_fails`, `test_broadcast_deletes_temp_file_when_transcription_fails` | Yes (2026-12-14; bug fixed in T5) |
| AC-5.1 | Test calling `/hoststatus` with an admin token on the runner | Yes (2026-12-14: `test_hoststatus_without_gpu`) |
| AC-6.1 | `pytest --collect-only` with the default options doesn't list them (or lists them deselected) | Yes (2026-12-14: default run `5 deselected`) |
| AC-6.2 | Run by hand with the opt-in option | Yes (2026-12-11, T9: `-m benchmark`, about 14 min on CPU) |
| AC-7.1 | `pip show httpx2`; constitution section 1 table | Yes (2026-12-14: `pip show httpx2` 2.18.1, `httpx` not installed; constitution v4.0.0 section 1) |
| AC-7.2 | `pytest -W error::DeprecationWarning` on the API tests, or the warnings summary | Yes (2026-12-14: warnings summary has no `httpx` warning; 5 warnings left, from opentelemetry, pydub's `audioop` and Whisper's FP16 note) |
| AC-8.1 | `docker stats` or the cgroup peak, method in the plan; result in the docs | Yes (2026-12-14, T13: measured and recorded in `docs/architecture.md` section 10 and constitution section 2; the result is that it doesn't fit without swap) |

## 6. Known gaps

- **G1.** *Resolved in T4 (`b9ac329`): the module-level client is gone; tests use `api_client` or `transcribing_client`, which runs `lifespan`.* `tests/test_fastapi.py` builds a module-level `TestClient(app)` (`:19`) besides the `api_client` fixture. The rewritten tests should use the fixture, or a variant that runs `lifespan` (Whisper and the worker are only started there, spec 003 AC-6.2).
- **G2.** *Resolved in T4 and T5 (plan section 2.5): the transcribing tests use `iWordDetection=false`, so nothing is written outside `db_session`; word detection writes are tested in spec 005.* The tests that need Whisper must start `lifespan`, which also calls `get_engine()` and `load_iwords()`. With `pg_engine` this points at the test container, but writes from the worker are not rolled back by `db_session`. The plan must say how these tests clean up.
- **G3.** *Resolved in T1 (`8c870e0`): `actions/cache` with the key `whisper-tiny-v1`.* CI downloads the Whisper tiny model (about 75 MB) on every run unless it is cached (`actions/cache`, [Caching dependencies](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching)).


## 7. Open questions

All answered 2026-12-07 (Claude's suggestions accepted).

- **Q1. Which events trigger the workflow?** **Answered: (b)** `push` to `main` + `pull_request` to `main`. Rejected (a), `push` to any branch: a push to a branch with an open PR would run twice (once per event), and with one PR per spec every branch gets a PR anyway (AC-1.1). *(Claude's judgment.)*
- **Q2. What to do with the benchmarks?** **Answered: (a)** mark them `@pytest.mark.benchmark`, exclude the marker by default in the pytest options, rewrite them for CPU, run them by hand with `-m benchmark` ([pytest: custom markers](https://docs.pytest.org/en/stable/example/markers.html)). They stay next to the code they measure, and pytest still collects them, so an import error in them is still seen. Rejected: a script outside `tests/` (b), deleting them (c).
- **Q3. What does `/hoststatus` return without a GPU?** **Answered: (a)** the GPU fields with `null` values: clients see the same keys on every server, and `null` says "no GPU" explicitly (AC-5.1). *(Claude's judgment.)*
- **Q8. English key names for `/hoststatus` and `/appstatistics`?** (Added and answered 2026-12-11, during T8: scope change.) **Answered:** yes, both endpoints, in snake_case like `/appstatus` (`uptime`, `whisper_version`, `connected_clients`). Before, plan section 2.8 kept the Spanish names out of scope. Why: one style across the admin endpoints, English everywhere (CLAUDE.md section 1), and snake_case keys read as `body.cpu_percent` in a client ([Zalando RESTful API guidelines, rule 118](https://opensource.zalando.com/restful-api-guidelines/#118)). No code in the repo reads these keys (checked 2026-12-11), so nothing else changes. The new names are in plan sections 2.6 and 2.8; units go in the key, so values are plain numbers (the temperature too, no `"°C"` text).
- **Q4. Word error rate: CI test or benchmark?** **Answered: both, split.** `test_word_error_rate` (`:425`) transcribes `vanilla.wav` 10,000 times, prints the average and asserts nothing: as written, it is a benchmark. It becomes two tests:
  - a **regression test** in CI: one transcription, `wer <= threshold` (AC-4.4). It catches a broken model load, broken audio decoding or broken segment joining, which status-code checks miss. The threshold is the WER measured once on CPU plus a margin (value in the plan).
  - a **benchmark** (Q2): the many-run average, for comparing models or settings (AC-6.1).
  - One run is enough for the CI test because Whisper decodes at temperature 0 first and only retries at higher temperatures when the output looks bad ([`transcribe()` in openai-whisper](https://github.com/openai/whisper/blob/main/whisper/transcribe.py)), so one machine usually gives the same text every time. *(Claude's judgment; checked once while measuring the threshold.)*
- **Q5. Measure the 512 MB risk here?** **Answered:** yes, as the last task (R8). MiniLM is measured in Phase 5; what to do if it doesn't fit stays open (constitution section 2).
- **Q6. Add a linter (ruff) to CI now?** **Answered:** no. Its first run would flag a lot of existing code (unused imports, commented-out blocks) and turn this spec into a clean-up, and a red run would be harder to read. A later spec can add it as one more workflow step ([Ruff](https://docs.astral.sh/ruff/)).
- **Q7. Which ruleset options for `main`?** **Answered: (a)** require the CI status check, block force pushes and deletion, no required reviews (solo project, ADR 0001), **no bypass list**. A required status check also rejects direct pushes to `main`, because the commit must have passed the check on another branch first ([Available rules for rulesets, "Require status checks to pass"](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets#require-status-checks-to-pass-before-merging)). So every change to `main`, trivial ones included, goes through a pull request: constitution section 4 drops "trivial changes may be committed directly to `main`" (ADR 0005, AC-2.3). Why: "trivial" is a judgment call, a bypass also skips the check by accident, and GitHub flow sends everything through a pull request ([GitHub flow](https://docs.github.com/en/get-started/using-github/github-flow)). Rejected: (b) a bypass for the owner.
