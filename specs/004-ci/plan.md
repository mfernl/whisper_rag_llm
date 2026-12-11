# 004 — Plan: continuous integration with GitHub Actions

- **Status:** Approved 2026-12-08 (section 6 answered). Tasks: `tasks.md`
- **Spec:** `specs/004-ci/spec.md` (section 7 answered 2026-12-07). This file is the **how**; it can change without changing the spec.
- **Last updated:** 2026-12-08 (approved; P1-P3 answered; 2.1 and 2.9 updated in T1 and T2)

---

## 1. Target structure

```
.github/workflows/ci.yml   NEW  the CI workflow, one job "test" (R1)
pytest.ini                 NEW  benchmark marker, default options (-rs, not benchmark) (R6, AC-1.5)
app/config.py              + get_whisper_cache_dir() (AC-3.2)
app/main.py                load_whisper_model() uses it; /hoststatus without CUDA (R5)
conftest.py                + REPO_ROOT, + whisper_model (session) and transcribing_client fixtures (R3, R4)
tests/test_fastapi.py      14 "spec 004" tests rewritten or marked benchmark; module-level client removed
requirements-dev.txt       httpx==0.28.1 -> httpx2==<pin> (R7)
docs/decisions/0005-every-change-through-a-pull-request.md  NEW (Q7)
docs/decisions/0006-httpx2-for-tests.md                     NEW (R7)
specs/constitution.md      section 1 (httpx2), 2 (memory measured), 3 (benchmarks), 4 (no direct pushes) -> v4.0.0
docs/architecture.md       + CI section, + memory measurement (R8)
```

The Dockerfile and `compose.yaml` don't change: `WHISPER_CACHE_DIR` defaults to the path the image already uses.

## 2. Design

### 2.1 The workflow (R1)

One file, one job. Sketch (the exact versions of the actions are checked when the task is done; each one's README gives its current major version):

```yaml
name: CI
on:
  push:
    branches: [main]
  pull_request:
    branches: [main]

permissions:
  contents: read                      # AC-1.6: the token can only read the repo

concurrency:                          # a new push to the same PR cancels the old run
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}   # never on main (T1)

jobs:
  test:                               # this name is the required status check (2.2)
    runs-on: ubuntu-24.04
    timeout-minutes: 30
    env:
      WHISPER_CACHE_DIR: /home/runner/.cache/whisper
    steps:
      - uses: actions/checkout@vN
      - uses: actions/setup-python@vN
        with:
          python-version: "3.11"
          cache: pip
          cache-dependency-path: requirements*.txt
      - run: sudo apt-get update && sudo apt-get install -y ffmpeg
      - run: python -m pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
      - run: python -m pip install -r requirements-dev.txt
      - uses: actions/cache@vN
        with:
          path: /home/runner/.cache/whisper
          key: whisper-tiny-v1
      - run: python -m pytest -v
```

Why each choice:
- **Triggers** (Q1): a PR runs once per push; `main` runs after every merge, so a broken `main` is seen at once ([Events that trigger workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)).
- **`permissions: contents: read`**: the default `GITHUB_TOKEN` can write to the repo; this job only reads ([Controlling permissions for GITHUB_TOKEN](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/control-jobs-and-workflow-permissions)).
- **`ubuntu-24.04`, not `ubuntu-latest`**: `latest` moves to a new Ubuntu without warning; a fixed label changes only when we change it. *(Claude's judgment, same idea as pinning versions in constitution section 1.)*
- **Torch first from the CPU index, then `requirements-dev.txt`**: same order as the Dockerfile. `torch==2.15.0` in `requirements.txt` is then already satisfied by `2.15.0+cpu` (a specifier without a local label matches local versions, [PEP 440, local version identifiers](https://peps.python.org/pep-0440/#local-version-identifiers)), so pip doesn't download the CUDA build (several GB).
- **`ffmpeg` from apt**: Whisper and pydub call the `ffmpeg` program ([openai-whisper Setup](https://github.com/openai/whisper#setup)).
- **pip cache** (`setup-python`) and **model cache** (`actions/cache`): skip downloading the wheels and the 75 MB model on every run (spec G3). The key `whisper-tiny-v1` changes by hand if the model changes.
- **Docker**: nothing to install. The Ubuntu runner image ships Docker, so testcontainers works as locally ([Ubuntu 24.04 runner image](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md)).
- **No secrets**: `conftest.py` already sets `POSTGRES_*` and a test `SECRET_KEY` (AC-1.6).
- **Action versions**: official `actions/*` pinned by major tag (`@v5`). GitHub recommends a full commit SHA for **third-party** actions ([Secure use reference, using third-party actions](https://docs.github.com/en/actions/reference/security/secure-use#using-third-party-actions)); this workflow uses none.

### 2.2 The ruleset on `main` (R2)

Set by hand in GitHub, *Settings → Rules → Rulesets → New branch ruleset*, after the workflow has run once (GitHub only offers a check name it has already seen):
- Target: the default branch. Enforcement: Active. **Bypass list: empty** (Q7).
- Rules: *Restrict deletions*, *Block force pushes*, *Require status checks to pass* with the check `test`, *Require a pull request before merging* with 0 approvals.
- Renaming the job `test` later breaks the rule (the check it waits for never appears); the workflow file says so in a comment.

The ruleset isn't code, so the PR description lists its settings, and `docs/architecture.md` records them.

### 2.3 Whisper model folder (AC-3.2)

`app/config.py` gets `get_whisper_cache_dir()`: returns `os.environ.get("WHISPER_CACHE_DIR", "/user_home/.cache/whisper")`. `load_whisper_model()` passes it as `download_root`. A default is fine here, unlike `SECRET_KEY`: the folder isn't a secret, and the default is the one the image uses ([The Twelve-Factor App, Config](https://12factor.net/config)). Locally on Windows, set it in `.env` or the shell (cheat sheet).

### 2.4 Audio paths (AC-3.1)

`conftest.py` defines `REPO_ROOT = Path(__file__).resolve().parent` (it already lives in the root, see its header). The tests build `REPO_ROOT / "test_audio" / "vanilla.wav"` and `REPO_ROOT / "audio_chopeado"`. `pytest` puts the root on `sys.path` through `conftest.py`, so the tests import it with `from conftest import REPO_ROOT`; if that turns out awkward, a session fixture `repo_root` does the same.

### 2.5 A client that transcribes (R4, spec G1, G2)

The `api_client` fixture never runs `lifespan`, so it has no model and no worker. The audio tests need both. Two new fixtures in `conftest.py`:

- **`whisper_model`** (scope `session`): loads Whisper tiny **once per run** with `get_whisper_cache_dir()`. Loading per test would add seconds to each one.
- **`transcribing_client(db_session, whisper_model, monkeypatch)`**: replaces `main.load_whisper_model` with `lambda: whisper_model` (the same trick `tests/test_app_startup.py` uses with a fake), overrides `get_db` like `api_client`, and yields `with TestClient(app) as client:`. The `with` runs `lifespan`: IWords cache, model, worker thread; at the end it stops the worker. Teardown also empties `main.sesiones`, the in-memory real-time sessions, so no session leaks into the next test.

How G2 is answered: these tests call `/upload` and `/broadcast` with `iWordDetection=false`, so nothing writes to the database outside `db_session`, which rolls back. Word detection writes are tested in spec 005, once the `IWord.lastDetectedBy` bug is fixed. `load_iwords()` only reads.

The module-level `client = TestClient(app)` (`tests/test_fastapi.py:19`) goes away; `test_get_openapi` uses `api_client`. The `logging.basicConfig(filename='pruebas.log')` line goes too: it writes a file on every import, and pytest already captures logs ([pytest, logging](https://docs.pytest.org/en/stable/how-to/logging.html)).

### 2.6 The 14 tests (R4, R5, R6)

| Old test | New test (all with header tokens) | Criterion |
|---|---|---|
| `test_subir_archivo_real`, `test_transmision` | `test_upload_wav_returns_transcription`: 200, `status` success, non-empty `transcription`, `filename` | AC-4.1 |
| `test_upload_notWavFile`, `test_broadcastnotWavFile` | `test_upload_rejects_non_wav`, `test_broadcast_rejects_non_wav`: 400 "Solo se permiten archivos .wav" (`app/main.py:164`, `:248`), worker never called | AC-4.2 |
| `test_subir_archivos_RT`, `test_transmision_w_session_closed` | `test_realtime_session_flow` (create, send the chunks, close: 200 each, `full_transcription` non-empty); `test_broadcast_after_close_rejected` (404, the session no longer exists, spec 003 AC-3.5) | AC-4.3 |
| `test_word_error_rate` | `test_word_error_rate_below_threshold` (one run, CI) + `test_word_error_rate_average` (`benchmark`) | AC-4.4, AC-6.1 |
| `test_appstatus`, `test_appstatistics` | Same names: 200 and the keys `uptime`, `whisper_version`, `connected_clients` / `/appstatistics` keys `total_queries` (int), `file_transcriptions` (int), `transcribing_time` (text `H:MM:SS`). Renamed from the Spanish keys at T8 (spec Q8); `test_appstatistics` changes with them | AC-4.5 |
| `test_hoststatus` | `test_hoststatus_without_gpu`: `torch.cuda.is_available` patched to `False`, 200, CPU and RAM numbers, GPU keys `null` | AC-5.1 |
| `test_subir_archivo_async`, `test_subir_archivos_varias_sesiones_RT`, `test_battlefield`, `test_subir_archivo_async_word_detection` | Same names, `@pytest.mark.benchmark`, `torch.cuda` lines removed, header tokens, timings printed instead of GPU memory asserts | AC-6.1, AC-6.2 |

Patching `torch.cuda.is_available` makes `test_hoststatus_without_gpu` give the same result on a machine with a GPU. The GPU branch itself (AC-5.2) is checked by hand only.

The async benchmarks use `AsyncClient` with `ASGITransport`, which doesn't run `lifespan`. They wrap the client in `async with app.router.lifespan_context(app):` (Starlette's lifespan handler); check at that task that this still works with the installed Starlette, or use the sync `transcribing_client` with threads.

**Decided at T9 (2026-12-11): threads.** The benchmarks use `transcribing_client` and a `ThreadPoolExecutor` (helper `run_concurrently`). Why: the fixture already starts `lifespan` with the session's model, overrides `get_db`, resets `sesiones` and `IWORDS_CACHE`, and stops the worker; `lifespan_context` with `AsyncClient` would need a second fixture repeating all of that. `TestClient` accepts calls from several threads: each call is run on the client's event loop through its anyio blocking portal ([AnyIO: blocking portals](https://anyio.readthedocs.io/en/stable/threads.html#calling-asynchronous-code-from-an-external-thread)). The app has one transcription worker, so concurrent requests queue there either way; the timings measure that queue. Side effect: `tests/test_fastapi.py` no longer imports `httpx` directly (T10). *(Claude's judgment.)*

### 2.7 Word error rate threshold (AC-4.4, Q4)

1. Normalise both texts before `wer()`: lower case, no punctuation, single spaces (jiwer transforms: `ToLowerCase`, `RemovePunctuation`, `RemoveMultipleSpaces`, `Strip`, [jiwer usage](https://jitsi.github.io/jiwer/usage/)). Without this, "probando," vs "probando" counts as a wrong word, and the threshold would measure punctuation.
2. Run the CI test once locally on CPU, read the WER, and run it 5 more times to check it is the same each time (Q4's assumption).
3. Threshold = measured WER + 0.10, written in the test with a comment giving the date and the measured value. A change that breaks transcription gives a WER near 1.0, far above it.
4. **Measured 2026-12-11** (CPU, Whisper tiny): WER 0.419, the same in 100 runs (the benchmark average is also 0.419). **Threshold: 0.52** (`0.42 + 0.10`). jiwer 4.0.0 also needs `ReduceToListOfListOfWords()` as the last transform, or `wer()` raises.
5. Why the WER is that high: `/upload` forces `language="es"` (`app/main.py:333`), so Whisper tiny drops the English sentence at the end of `vanilla.wav` (it returns only `" F"`). That is 18 of the 62 reference words (deletions); the other 8 errors are tiny's Spanish mistakes (`idalo`, `delanza`, `adargan tigua`) and missing accents (`rocin`). `language="es"` is on purpose: the app's audio is in Spanish, and larger Whisper models still transcribed the English part well with it. The loss comes from `tiny` (constitution section 2). The test pins today's behaviour with `tiny`; if the model changes, measure again and update the threshold.

### 2.8 `/hoststatus` without a GPU (R5, Q3, Q8)

```python
cpu = psutil.cpu_percent()
ram = psutil.virtual_memory().percent
if torch.cuda.is_available():
    ...  # today's code: memory from torch.cuda, temperature from nvidia-smi; rounding here
else:
    device = total_mem = reserved_mem = allocated_mem = free_mem = temperature = None
return {...}  # one return, so both cases have the same keys (Q3)
```

The rounding (`round(x / 1e9, 2)`) moves into the `if`, since `None / 1e9` fails. One `return` after the `if`/`else`, so both cases give the same keys by construction (Q3).

Keys (spec Q8, 2026-12-11; before: Spanish names, kept out of scope):

| Key | Value with a GPU | Without |
|---|---|---|
| `cpu_percent` | `psutil.cpu_percent()` (float) | same |
| `ram_percent` | `psutil.virtual_memory().percent` (float) | same |
| `gpu_device` | `torch.cuda.current_device()` (int) | `null` |
| `gpu_total_mem_gb` | total GPU memory, GB, 2 decimals | `null` |
| `gpu_reserved_mem_gb` | memory reserved by PyTorch | `null` |
| `gpu_torch_mem_gb` | memory allocated by PyTorch | `null` |
| `gpu_free_mem_gb` | reserved minus allocated | `null` |
| `gpu_temp_c` | `nvidia-smi` temperature as a number (int) | `null` |

### 2.9 pytest options (R6, AC-1.5)

New `pytest.ini` in the repo root (there is no pytest config file today):

```ini
[pytest]
addopts = -rs -m "not benchmark" --strict-markers
markers =
    benchmark: slow load tests and benchmarks, machine-dependent; run with -m benchmark (spec 004 R6)
asyncio_default_fixture_loop_scope = function
```

- `-rs` locally and in CI, so every run lists the skip reasons (constitution section 3).
- `-m "not benchmark"` deselects them; `python -m pytest -m benchmark` runs only them, because the last `-m` on the command line wins. Check this at that task.
- `--strict-markers`: a typo like `@pytest.mark.benchmrk` becomes an error instead of a silently unmarked test ([pytest, markers](https://docs.pytest.org/en/stable/how-to/mark.html)).
- `asyncio_default_fixture_loop_scope = function` (added in T2): pytest-asyncio warns while it is unset; `function` is its current default, so writing it down changes nothing ([pytest-asyncio, configuration](https://pytest-asyncio.readthedocs.io/en/stable/reference/configuration.html)).
- Deselected tests are not "skipped", so they don't appear in the `-rs` summary; the pytest summary line shows "N deselected". Constitution section 3 gets one line saying benchmarks are outside the Definition of Done.

### 2.10 `httpx` → `httpx2` (R7)

- `requirements-dev.txt`: `httpx2==<version>`. The version is chosen at that task: the newest that Starlette's `TestClient` accepts without the warning (2.18.0 is the latest on PyPI, checked 2026-12-07).
- `tests/test_fastapi.py:5` changes its import.
- After installing, `pip show httpx` says whether another package still needs the old `httpx` (then it stays as an indirect dependency, but is no longer pinned by us).
- ADR 0006 records why, citing Starlette's warning and changelog, and constitution section 1 is updated in the same change (constitution section 6).
- **Done at T10 (2026-12-11):** `httpx2==2.18.1` (newest on PyPI, 7 December 2026). `pip show httpx`: no package requires it, so it is uninstalled (with its `httpcore`), not kept as an indirect dependency. `tests/test_fastapi.py` had no `httpx` import left after T9. Constitution section 1 changes in T11's v4.0.0 amendment (tasks T10, one bump); both commits reach `main` in the same pull request.

### 2.11 Memory measurement (R8)

1. `docker compose up --build` (the compose file already limits the API to 512 MB).
2. Log in and `PUT /upload` with `test_audio/vanilla.wav`.
3. Read the peak memory of the container: `docker exec whisper_rag_service cat /sys/fs/cgroup/memory.peak` (cgroup v2, [kernel docs, memory.peak](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory-interface-files)), and `docker stats --no-stream` for comparison.
4. If the container is killed instead (exit code 137 in `docker compose ps`), that is the result: it doesn't fit.
5. Record the value, the date and the method in `docs/architecture.md` and constitution section 2.

### 2.12 Constitution amendment (v3.4.0 → v4.0.0)

One `docs:` commit with ADR 0005 and ADR 0006:
- Section 1: `httpx 0.28.1` → `httpx2 <version>` (ADR 0006).
- Section 2: the memory measurement (R8), when known; it can be a second commit (PATCH) at the end.
- Section 3: benchmarks (marker `benchmark`) are outside the Definition of Done.
- Section 4: drop "Trivial changes that belong to no spec ... may be committed directly to `main`"; every change reaches `main` through a pull request (ADR 0005).
- MAJOR, because a rule in section 4 is redefined, as ADR 0001 did; MAJOR also needs an ADR (constitution section 6), which ADR 0005 covers.

## 3. Design patterns

| Pattern | Where | Why it fits | Source |
|---|---|---|---|
| **Shared Fixture** | `whisper_model` (session scope) | Loading Whisper is slow and the tests only read the model, so one copy for the whole run is safe | [xUnit Patterns, Shared Fixture](http://xunitpatterns.com/Shared%20Fixture.html) |
| **Test Stub** | `torch.cuda.is_available` patched to `False`; `load_whisper_model` patched to return the shared model | Controls an input the test can't set otherwise (the hardware), so the result is the same on any machine | [xUnit Patterns, Test Stub](http://xunitpatterns.com/Test%20Stub.html) |
| **Config from the environment** | `get_whisper_cache_dir()` | The same code runs in the image, in CI and on Windows; only the environment changes | [Twelve-Factor App, Config](https://12factor.net/config) |

**Not needed:** no new patterns in the application code. The `/hoststatus` change is an `if`; a Strategy class for "GPU or no GPU" would be two classes for one branch. *(Claude's judgment.)*

## 4. SOLID check

- **S (Single Responsibility):** the fixtures split "load the model" (`whisper_model`) from "run the app around it" (`transcribing_client`), so the benchmarks and the CI tests share the first without the second.
- **D (Dependency Inversion):** `load_whisper_model()` gets its folder from `config`, not from a hard-coded path; that is what lets CI and Windows use other folders.
- **O, L, I:** not relevant here (no new classes or interfaces).

## 5. Order of work (becomes `tasks.md`)

| # | Task | Criteria |
|---|---|---|
| 1 | Workflow `ci.yml` with today's suite (no test changes yet); push, open the PR, see it run | AC-1.1-1.6 |
| 2 | `pytest.ini` (`-rs`, `benchmark` marker, `--strict-markers`) | AC-1.5, AC-6.1 |
| 3 | `get_whisper_cache_dir()` + test; `WHISPER_CACHE_DIR` in the workflow and the cheat sheet | AC-3.2 |
| 4 | `REPO_ROOT`, `whisper_model`, `transcribing_client` fixtures; remove the module-level client and `basicConfig` | AC-3.1, spec G1, G2 |
| 5 | Upload, non-wav and real-time tests rewritten | AC-4.1-4.3 |
| 6 | WER: measure, threshold, split into CI test + benchmark | AC-4.4 |
| 7 | `/appstatus`, `/appstatistics` body tests | AC-4.5 |
| 8 | `/hoststatus` without a GPU (test first: today it answers 500) | AC-5.1 |
| 9 | The 4 benchmarks: marker, CPU, header tokens | AC-3.3, AC-6.1, AC-6.2 |
| 10 | `httpx2` + ADR 0006 | AC-7.1, AC-7.2 |
| 11 | ADR 0005 + constitution v4.0.0 (sections 1, 3, 4) | Q7 |
| 12 | Ruleset on `main` (by hand, after CI is green on the PR) | AC-2.1-2.3 |
| 13 | Memory measurement + constitution section 2 + `docs/architecture.md` | AC-8.1 |
| 14 | Close: traceability table, CLAUDE.md, cheat sheet, PR with the ruleset settings | all |

Why this order: the workflow comes first, so every later commit already runs in CI and a problem on the runner (Docker, ffmpeg, a path) shows up early, on a small change. Fixtures come before the tests that use them. The ruleset comes after CI is green on the PR, because GitHub needs to have seen the check first, and before the merge, so the 004 PR is the first one it gates (AC-2.2).

## 6. Open points

All answered 2026-12-08 (Claude's suggestions accepted).

- **P1. Normalise the texts before computing WER (2.7)?** **Answered: yes**; otherwise punctuation counts as errors, and the CI test would fail on a harmless change in how Whisper punctuates. *(Claude's judgment.)*
- **P2. Threshold margin: +0.10 over the measured WER (2.7)?** **Answered: yes.** Big enough for small differences between Windows and the Linux runner, small enough that a broken pipeline (WER near 1.0) still fails. To revisit if CI fails without a real bug. *(Claude's judgment.)*
- **P3. Constitution v4.0.0 (MAJOR) for the section 4 change (2.12)?** **Answered: yes**, following ADR 0001's precedent for the same section.
