# 004 — Tasks

- **Spec:** `specs/004-ci/spec.md` · **Plan:** `specs/004-ci/plan.md`
- **Issue:** #5 · **Branch:** `004-ci` (the pull request says `Closes #5`)
- **Last updated:** 2026-12-09 (T5 done; AC-4.6 added). 2026-12-08 (first draft, from plan section 5; T1 to T4 done; T4 'Done when' no longer checks the teardown)

> Rules (constitution sections 3 and 4): one commit per task, test first (red → green) where the task changes behaviour, every test has a docstring `Spec 004 AC-x.y: ...`, and each task names the gaps (G) and criteria (AC) it closes.
> Tests run from the repo root with Docker on: `python -m pytest -v` (from T2 on, `-rs` and `-m "not benchmark"` come from `pytest.ini`).
> From T1 on, every push to `004-ci` also runs in CI: check the run on the PR after each push.

**Format of each task:** Closes · Depends on · Steps · Done when · Commit.

Before T1: commit `spec.md`, `plan.md` and this file as `docs(spec): add spec 004 continuous integration`.

---

## Block A: CI first

### T1. Workflow `ci.yml` with today's suite
- **Closes:** AC-1.1, AC-1.2, AC-1.3, AC-1.5 (partly, until T2), AC-1.6, G3 · **Depends on:** nothing.
- **Steps:**
  - New `.github/workflows/ci.yml` as in plan section 2.1. Check each action's current major version in its README (`actions/checkout`, `actions/setup-python`, `actions/cache`) and write it in.
  - Comment next to the job name: renaming `test` breaks the ruleset (plan section 2.2).
  - Run `pytest -v -rs` in the workflow for now (no `pytest.ini` yet).
  - No test changes: the "spec 004" tests stay skipped.
  - Push `004-ci` and open the pull request to `main` as a **draft** (`Closes #5`); the description is finished in T14.
- **Done when:** the run appears in the PR checks and is green; the log shows `torch 2.15.0+cpu`, `ffmpeg -version`, `tests/test_db.py` and `tests/test_auth.py` passed with none skipped, and the skip reasons at the end. A second run hits the pip and Whisper caches (spec G3; the model cache only fills once a test loads Whisper, from T4 on).
- **Commit:** `ci: run the test suite on GitHub Actions`
- **Done 2026-12-08.** Draft PR to `main` open (`Closes #5`); run 48040092888 on `8c870e0` green in 2 min 20 s (ffmpeg 44 s, torch 16 s, requirements 18 s, tests 45 s). Actions: `checkout@v7`, `setup-python@v7`, `cache@v6` (latest majors on their releases pages, 2026-12-08). Change from plan section 2.1: `cancel-in-progress` only for pull requests, so a run on `main` is never cancelled and every merge gets a result (plan updated). The Whisper cache saves nothing yet: no test loads the model until T4. The pip cache is filled from this run on.

### T2. `pytest.ini`
- **Closes:** AC-1.5, AC-6.1 (mechanism; the markers come in T6 and T9) · **Depends on:** T1.
- **Steps:**
  - New `pytest.ini` in the repo root as in plan section 2.9.
  - Workflow: back to plain `python -m pytest -v` (the options now come from the file).
  - Check by hand with a temporary `@pytest.mark.benchmark` test: deselected by default; `python -m pytest -m benchmark` runs only it (the last `-m` wins); `@pytest.mark.benchmrk` is an error. Remove the temporary test.
  - Cheat sheet: `-m benchmark`.
- **Done when:** the three checks above behave as described; CI green with the skip reasons listed.
- **Commit:** `test: add pytest.ini with a benchmark marker`
- **Done 2026-12-08.** Checked with a temporary test file (deleted): default run → `1 passed, 1 deselected`; `-m benchmark` → only the marked test; `@pytest.mark.benchmrk` → collection error `'benchmrk' not found in markers`. Also added `asyncio_default_fixture_loop_scope = function`: pytest-asyncio warned that it was unset; `function` is its current default, so behaviour doesn't change (plan section 2.9 updated). `--collect-only`: 129 tests, the same as before. The full suite was not run locally (Docker off); CI runs it. Found on the way: the local venv can't find `ffmpeg` (pydub warns at import), which T4 needs locally.

## Block B: run anywhere

### T3. Whisper model folder from `WHISPER_CACHE_DIR`
- **Closes:** AC-3.2 · **Depends on:** T1.
- **Steps:**
  - Tests first (new tests next to the other config tests): with `WHISPER_CACHE_DIR` set, `load_whisper_model()` passes it as `download_root` to a mocked `whisper.load_model`; without it, `/user_home/.cache/whisper`.
  - `app/config.py`: `get_whisper_cache_dir()` (plan section 2.3). `load_whisper_model()` uses it.
  - Workflow: `WHISPER_CACHE_DIR` already set at job level (T1); check the cache path matches it.
  - Cheat sheet: how to set it in cmd.exe (`set WHISPER_CACHE_DIR=...`) and in `.env`.
- **Done when:** new tests pass (red first against the hard-coded path); `docker compose up` still loads the model from the volume without downloading it again.
- **Commit:** `feat(config): read the Whisper model folder from WHISPER_CACHE_DIR`
- **Done 2026-12-08.** `TestWhisperCacheDir` in `tests/test_app_startup.py` (2 tests, no database) with a `load_model_calls` fixture that fakes `whisper.load_model` and records the model name and keyword arguments. Red first: with the hard-coded path, the env-folder test failed; the default-folder test passed, as expected. `DEFAULT_WHISPER_CACHE_DIR` constant in `app/config.py`; not cached, unlike `SECRET_KEY` (read once at startup). `docker compose up --build`: the API starts and loads the model from the volume, no download. Workflow unchanged (`WHISPER_CACHE_DIR` already set in T1). Full suite not run locally; CI runs it. Two follow-up commits: `test_model_is_tiny` (the CI cache key and the 512 MB budget assume tiny; red with `LOAD_MODEL = "base"`), and the folder tests compare the name with `main.LOAD_MODEL` again, so only that test fails when the model changes.

### T4. Fixtures: `REPO_ROOT`, `whisper_model`, `transcribing_client`
- **Closes:** AC-3.1 (paths), G1, G2 (plan section 2.5) · **Depends on:** T3.
- **Steps:**
  - `conftest.py`: `REPO_ROOT` (plan section 2.4); `whisper_model` (scope `session`); `transcribing_client` (patches `main.load_whisper_model`, overrides `get_db`, runs `lifespan` with `with TestClient(app)`, empties `main.sesiones` at teardown).
  - A smoke test: `transcribing_client` starts, `app.state` has the session's model and a live worker. (Teardown stopping the worker is not checked here: the test can't see it, and `test_app_startup.py::TestLifespan` already proves that `lifespan` stops it.)
  - `tests/test_fastapi.py`: delete the module-level `client = TestClient(app)` and `logging.basicConfig(...)`; `test_get_openapi` uses `api_client`.
- **Done when:** the smoke test passes locally and in CI (CI downloads the model once, then the cache hits); the full suite count is unchanged except for the new test.
- **Commit:** `test: add fixtures for tests that transcribe audio`
- **Done 2026-12-08.** `conftest.py`: `REPO_ROOT` (also used by `pg_engine` for `alembic.ini`), `whisper_model` (session; calls `main.load_whisper_model()`), `transcribing_client` (monkeypatches `load_whisper_model`, `IWORDS_CACHE` and `sesiones`; overrides `get_db`; `with TestClient(main.app)` runs `lifespan`). Smoke test `test_transcribing_client_starts_model_and_worker` (`state.model is whisper_model`, worker alive). Red: without the `load_whisper_model` patch, `lifespan` loads a second model and the `is` check fails (`dependency_overrides` can't replace it: `lifespan` calls it directly, not through `Depends`). Loaded once: a temporary print showed one load for two tests. `test_get_openapi` uses `api_client`; the module-level client and `logging.basicConfig` are gone. Full suite locally: 113 passed, 20 skipped (109 + 3 from T3 + 1). On Windows `WHISPER_CACHE_DIR` is optional: without it, the model goes to `C:\user_home\.cache\whisper`; the cheat sheet gives `setx` to set it for good.

## Block C: rewrite the "spec 004" tests

### T5. Upload, non-wav and real-time tests
- **Closes:** AC-4.1, AC-4.2, AC-4.3, AC-4.6, AC-3.1 (these tests) · **Depends on:** T4.
- **Steps:**
  - Rewrite as in plan section 2.6: `test_upload_wav_returns_transcription`, `test_upload_rejects_non_wav`, `test_broadcast_rejects_non_wav`, `test_realtime_session_flow`, `test_broadcast_after_close_rejected`. Header tokens, `iWordDetection=false`, paths from `REPO_ROOT`.
  - Delete the old tests they replace (`test_subir_archivo_real`, `test_transmision`, `test_upload_notWavFile`, `test_broadcastnotWavFile`, `test_subir_archivos_RT`, `test_transmision_w_session_closed`).
  - Red check: break the behaviour on purpose once per test (e.g. accept `.mp3`) and see it fail; restore.
- **Done when:** the five tests pass locally and in CI; no skip left for them.
- **Commit:** `test(api): test upload and real-time transcription on CPU`
- **Done 2026-12-09.** The five tests in `tests/test_fastapi.py` use `transcribing_client`, except `test_upload_rejects_non_wav` (`api_client` + the `no_transcription` fake: a wrong transcription fails at once instead of waiting for a worker that isn't running). `user_headers` signs the token with `create_access_token`, so it needs no client. `send_wav` sends `path.name`, never the path. Chunks from `audio_chopeado/` (tracked; `temp_audio_RT/` is git-ignored and is the app's scratch folder), `sorted()` so every machine sends them in the same order. `login()` and `bearer()` moved to `tests/helpers.py` (separate refactor commit). Bug found: `path_archivo` was assigned inside the `try` after the transcription call in `/upload` and `/broadcast`, so a failed transcription raised `UnboundLocalError` and left the temp file; fixed in its own commit with AC-4.6 (added to the spec) and two tests, red first with that `UnboundLocalError`. Red check for AC-4.2: accepting `.mp3` makes both reject tests fail (500: pydub can't decode it as WAV). `test_fastapi.py` + `test_auth.py` locally: 87 passed, 14 skipped.

### T6. Word error rate: regression test + benchmark
- **Closes:** AC-4.4, AC-6.1 (this benchmark) · **Depends on:** T2, T5.
- **Steps:**
  - Normalise both texts with jiwer transforms (plan section 2.7, P1).
  - Measure the WER locally on CPU once, then 5 more times to check it doesn't change (Q4's assumption). If it changes, stop and tell before choosing the threshold.
  - `test_word_error_rate_below_threshold`: one transcription, `wer <= measured + 0.10` (P2), comment with the date and the measured value.
  - `test_word_error_rate_average`: the many-run average, `@pytest.mark.benchmark`.
  - Record the measured value and the threshold in plan section 2.7.
- **Done when:** the CI test passes locally and in CI; the benchmark is deselected by default and runs with `-m benchmark`.
- **Commit:** `test(api): check the word error rate against a threshold`
- **Done 2026-12-11.** Constants `WER_REFERENCE`, `WER_TRANSFORM`, `WER_THRESHOLD`, `WER_RUNS` and helpers `transcribe_vanilla()` (joins the segments with spaces) and `word_error_rate()` in `tests/test_fastapi.py`; the old skipped `test_word_error_rate` is gone. jiwer 4.0.0 needs `ReduceToListOfListOfWords()` as the last transform. Measured WER 0.419 on CPU, the same in every run (benchmark: average 0.419 over 100 runs, 12 min); threshold 0.52 (plan section 2.7). Red check: with the threshold at 0.30 the CI test fails with the score in the message. `WER_RUNS = 100`, not 10,000: the value doesn't change between runs, and one run takes about 7 s. Found: with `language="es"`, Whisper `tiny` drops the English sentence of `vanilla.wav` (18 of the 62 words). `es` is on purpose (the audio is in Spanish; larger models kept the English), so nothing to fix (plan section 2.7). Full suite locally: 121 passed, 13 skipped, 1 deselected.

### T7. `/appstatus` and `/appstatistics` bodies
- **Closes:** AC-4.5 · **Depends on:** T4 (only if the keys need `lifespan`; otherwise `api_client` with an admin token is enough).
- **Steps:**
  - Rewrite `test_appstatus` and `test_appstatistics` with an admin header token: 200 and the keys listed in plan section 2.6. Check the exact key names in `app/main.py` first and fix the plan if they differ.
- **Done when:** both pass locally and in CI.
- **Commit:** `test(api): check the app status and statistics bodies`
- **Done 2026-12-11.** Both endpoints read module globals, not `lifespan`, so `api_client` is enough. New fixture `admin_headers` (signed token, like `user_headers`); the `admin` fixture moved from `test_auth.py` to `conftest.py` (separate refactor commit). Each test checks the exact key set and the type of each value. Key names in `app/main.py` match the plan; the three statistics keys are now listed there. Red check: renaming `connected_clients` and `Total queries recibidas` in `app/main.py` makes each test fail; restored. Found: `python -m pytest tests\test_auth.py` alone fails `test_import_runs_no_commands` (`app` has no attribute `main` when nothing imported it before); the full suite and CI pass. Not fixed here.

### T8. `/hoststatus` without a GPU
- **Closes:** AC-5.1, AC-3.3 (this test), Q8 (key names; AC-4.5 changes with it) · **Depends on:** T1, T7.
- **Steps:**
  - Test first: `test_hoststatus_without_gpu`, `torch.cuda.is_available` patched to `False`, admin token: 200, exactly the keys of plan section 2.8, CPU and RAM numbers, GPU keys `null`. Red: today it answers 500.
  - `app/main.py` `requestHostStatus()`: the `if torch.cuda.is_available()` branch of plan section 2.8; rounding inside the `if`; one `return` with the Q8 keys.
  - `/appstatistics`: rename its keys (plan section 2.6); update `test_appstatistics` first (red), then the endpoint.
  - Delete the old `test_hoststatus`.
  - AC-5.2: if a GPU machine is at hand, call `/hoststatus` by hand and check the GPU numbers; otherwise say so in the task's "Done" note.
- **Done when:** the test passes locally and in CI.
- **Commit:** `fix(api): answer /hoststatus on machines without a GPU`
- **Done 2026-12-11.** Scope change first (spec Q8, own commit): English snake_case keys for `/hoststatus` and `/appstatistics`. `test_hoststatus_without_gpu` patches `main.torch.cuda.is_available` to `False`, so a GPU machine tests this branch too; checks the 8 keys of plan section 2.8, CPU and RAM as floats, every GPU key `null` (`HOSTSTATUS_GPU_KEYS`). `test_appstatistics` uses the new keys. Red: the old endpoint raised `Torch not compiled with CUDA enabled` and the statistics test saw the Spanish keys; also `if torch.cuda.is_available:` (no brackets, the function object is always true) fails the test. Endpoint: one `return` after `if`/`else`, so both cases have the same keys; `gpu_temp_c` is an `int` (`nvidia-smi --id=0`, same GPU as the memory calls). AC-5.2: no GPU at hand; a throwaway test (not committed) faked the `torch.cuda` calls and `nvidia-smi` and got 200 with the 8 keys and numbers. Full suite locally: 124 passed, 10 skipped, 1 deselected.

### T9. The 4 benchmarks
- **Closes:** AC-3.3, AC-6.1, AC-6.2 · **Depends on:** T2, T4.
- **Steps:**
  - `test_subir_archivo_async`, `test_subir_archivos_varias_sesiones_RT`, `test_battlefield`, `test_subir_archivo_async_word_detection`: `@pytest.mark.benchmark`, header tokens, `torch.cuda` lines removed, timings printed instead of GPU memory asserts (plan section 2.6).
  - Check that `app.router.lifespan_context(app)` still works with the installed Starlette for the async ones; if not, use `transcribing_client` with threads (plan section 2.6).
  - `test_subir_archivo_async_word_detection` writes IWords: check it can run now, or leave it skipped with a reason naming spec 005 (the `IWord.lastDetectedBy` bug).
- **Done when:** `python -m pytest -m benchmark` runs them on CPU; the default run deselects them; `grep -n "torch.cuda\|nvidia-smi" tests/` finds nothing outside benchmark tests.
- **Commit:** `test: run the load tests as CPU benchmarks`
- **Done 2026-12-11.** Threads, not `lifespan_context`: the 4 benchmarks use `transcribing_client` and `run_concurrently()` (a `ThreadPoolExecutor`); the decision and why are in plan section 2.6. Same names, `@pytest.mark.benchmark`, header tokens, no `torch.cuda`; each prints its total time and checks every response is 200. Sizes as constants (`BENCH_UPLOADS = 20`, `BENCH_SESSIONS = 20`, `BATTLE_UPLOADS = 2`, `BATTLE_SESSIONS = 10`, `DETECTION_UPLOADS = 10`), one round each (the old ones repeated 5 times). Helper `realtime_session()` (create, every chunk, close). `send_wav` now keeps an `iWordDetection` it is given (false by default). Word detection runs now: the test's `IWord` row sets `lastDetectedBy` itself (the default 0 is the spec 005 bug) and `IWORDS_CACHE` is set by hand (`load_iwords` reads through another connection). First run on CPU: 20 uploads 122.5 s, 20 sessions 455.1 s, 2 uploads + 10 sessions 185.3 s, 10 detection uploads 53.9 s (13 min 46 s in all; one worker, so these measure its queue). Unused imports gone, `httpx` among them. AC-3.3 grep: the only `torch.cuda` left in `tests/` is T8's patch of `is_available`, which calls no GPU code. Default run: 124 passed, 6 skipped (all spec 005), 5 deselected.

## Block D: dependencies and rules

### T10. `httpx` → `httpx2` + ADR 0006
- **Closes:** AC-7.1, AC-7.2 · **Depends on:** T1.
- **Steps:**
  - Choose the version (plan section 2.10); `requirements-dev.txt` and `tests/test_fastapi.py:5`.
  - `pip show httpx`: does another package still need it?
  - ADR 0006 (`docs/decisions/0006-httpx2-for-tests.md`), citing Starlette's warning and changelog. Constitution section 1 updated here or in T11 (one constitution bump: v4.0.0 in T11).
- **Done when:** the suite passes; the warnings summary has no `httpx` deprecation warning (locally and in CI).
- **Commit:** `build(deps): replace httpx with httpx2 in the tests`
- **Done 2026-12-11.** `requirements-dev.txt`: `httpx2==2.18.1`. `pip show httpx`: required by nothing; uninstalled from the local venv with its `httpcore` (`pip uninstall -y httpx httpcore`, then `pip install -r requirements-dev.txt`); `pip check` clean. No test imported `httpx` any more (removed in T9). ADR 0006 written; the Starlette docs site was unreachable, so it cites the `testclient.py` source and the GitHub release notes (1.2.0, 1.2.1, 1.3.0). Warnings summary: the `httpx` warning is gone (6 → 5); the rest come from opentelemetry (via FastAPI), pydub's `audioop` and Whisper's FP16 note. Constitution section 1 waits for T11 (AC-7.1's constitution half closes there). Full suite locally: 124 passed, 6 skipped, 5 deselected.

### T11. ADR 0005 + constitution v4.0.0
- **Closes:** Q7 (written rule), P3 · **Depends on:** T9, T10.
- **Steps:**
  - ADR 0005 (`docs/decisions/0005-every-change-through-a-pull-request.md`).
  - Constitution sections 1 (`httpx2`), 3 (benchmarks outside the Definition of Done), 4 (no direct commits to `main`), version v4.0.0 (plan section 2.12). Section 2 waits for T13.
  - CLAUDE.md: next ADR number is 0007.
- **Done when:** the constitution's version, change log and sections agree; links to both ADRs work.
- **Commit:** `docs: route every change through a pull request (ADR 0005)`
- **Done 2026-12-14.** ADR 0005 written. Constitution v4.0.0: section 1 testing row `httpx2 2.18.1` (closes AC-7.1's constitution half, ADR 0006); section 3 defines "the whole suite" as the default run and leaves benchmarks out of the Definition of Done, and the CI gate names the ruleset; section 4 drops the direct-to-`main` exception (every change through a pull request). Section 2 waits for T13. ADR 0001 marked as superseded in part. No other spec named the old rule.

### T12. Ruleset on `main` (by hand)
- **Closes:** AC-1.4, AC-2.1, AC-2.3 (AC-2.2 at the merge) · **Depends on:** T1-T11, CI green on the PR.
- **Steps:**
  - Create the ruleset as in plan section 2.2 (bypass list empty).
  - AC-1.4 and AC-2.1: a throwaway branch with one failing test and a draft PR to `main`: CI red, the PR says merging is blocked. Close the PR and delete the branch (local and remote).
  - AC-2.3: a local throwaway commit on `main`, `git push` → rejected; then drop it (`git reset --hard origin/main` on `main` only, after checking nothing else is there).
  - `docs/architecture.md`: new CI section with the workflow and the ruleset settings.
- **Done when:** the three checks above behave as described; screenshots or notes in the "Done" line.
- **Commit:** `docs: record the CI workflow and the main ruleset`
- **Done 2026-12-14.** Ruleset created as in plan section 2.2 (GitHub's rules API confirms deletion, non-fast-forward, required check `test` from GitHub Actions, pull request with 0 approvals; bypass list empty). AC-1.4 and AC-2.1: throwaway branch `ci-gate-check` with one failing test, draft PR #7 to `main`: `test` failed, the PR said "Merging is blocked due to failing merging requirements"; branch deleted locally and on GitHub, which closed #7 unmerged. AC-2.3: an empty commit pushed directly to `main` was rejected (`GH013: Repository rule violations`: required status check `test` expected, changes must be made through a pull request), then dropped with `git reset --hard origin/main` after checking it was the only commit ahead. Force push and deletion were not tried on the real `main` (a wrong ruleset would have rewritten or deleted it); they rely on the ruleset settings. `docs/architecture.md` section 9 added. AC-2.2 closes at the merge of this PR.

## Block E: measure and close

### T13. Memory measurement
- **Closes:** AC-8.1, R8 · **Depends on:** T3.
- **Steps:** plan section 2.11 (compose up, `/upload` with `vanilla.wav`, `memory.peak` and `docker stats`; exit code 137 means it doesn't fit). Record value, date and method in `docs/architecture.md` and constitution section 2 (PATCH bump).
- **Done when:** the value is recorded in both places; CLAUDE.md "Open risk" updated.
- **Commit:** `docs: record the API memory peak with Whisper tiny`
- **Done 2026-12-14.** **Doesn't fit.** With no swap, `PUT /upload` of `vanilla.wav` gets the API killed for lack of memory: with `--reload` the worker is killed (`oom_kill 1`, peak anonymous memory 488 MiB or more), with the production command the container exits with 137 (`OOMKilled`, 481 MiB or more; 375 MiB idle). A first run had looked like it fit (375 MiB, no kill), but Docker gives a container as much swap as RAM by default and 185 MiB were in swap; caught before committing, when explaining the terms to Marco (`docs/architecture.md` section 10, "How the first result was caught"). The plan's measure was extended: `memory.peak` counts reclaimable file cache (it read 512 MiB at idle), so the runs also read `memory.stat`, `memory.events`, the swap files and a 0.2 s sampling loop, and turned swap off with a temporary override (`memswap_limit: 512m`). The dev database had never been migrated (startup failed on `iwords`); `alembic upgrade head` fixed it. Recorded in `docs/architecture.md` section 10 and constitution section 2 (v4.0.1); theory notes in `docs/theory/containers-and-memory.md`. What to do about it is open (before spec 005).

### T14. Close spec 004
- **Closes:** the spec · **Depends on:** T1-T13.
- **Steps:**
  - Run every check in spec section 5, fill "Passes today?" with the date; mark each gap resolved with its task and commit; Status → Implemented.
  - `tests/test_fastapi.py`: every remaining skip names spec 005 and says why.
  - CLAUDE.md (state, next steps, httpx line), cheat sheet.
  - PR description: summary, ruleset settings, test counts; mark the PR ready for review.
- **Done when:** CI green on the PR; every skip has a reason; the PR merges with a merge commit (AC-2.2).
- **Commit:** `docs(spec): close spec 004`
- **Done 2026-12-14.** Every check in spec section 5 run and filled; G1-G3 marked resolved; Status → Implemented. Full suite locally: 124 passed, 6 skipped (all name spec 005 with a reason), 5 deselected (benchmarks), 5 warnings (no `httpx`). CI run 49379717245 on `c8b4bfe` green. The Render check that follows T13 is planned as a spike outside this spec (`docs/spikes/render-memory-check.md`). The cheat sheet is not on this computer (git-ignored); its new commands (the `memswap_limit` override, reading `/sys/fs/cgroup/` with `docker exec`, `docker inspect` for `OOMKilled`) are added by hand where it lives. AC-2.2 closes when PR #6 merges with a merge commit.
