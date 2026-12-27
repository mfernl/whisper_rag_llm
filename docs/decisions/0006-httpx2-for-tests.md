# 0006 — `httpx2` instead of `httpx` for the tests

- Status: Accepted
- Date: 2026-12-11
- Constitution: section 1, testing row: `httpx 0.28.1` → `httpx2 2.18.1` (written in the v4.0.0 amendment, spec 004 T11)
- Changes: `requirements-dev.txt`; spec 004 R7 (AC-7.1, AC-7.2)

## Context
- The tests use FastAPI's `TestClient`, which is Starlette's. It is built on an HTTP client library: it subclasses that library's `Client` and plugs in its own transport, which calls the app directly instead of opening a socket.
- The installed Starlette (1.10.0) imports `httpx2` first and only falls back to `httpx`. When it falls back, it warns: *"Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead."* (`StarletteDeprecationWarning`, in `starlette/testclient.py`). Every run of the suite showed this warning.
- Starlette added `httpx2` support to the test client in 1.2.0 (28 May 2026, [#3291](https://github.com/Kludex/starlette/releases/tag/1.2.0)), made it the type-checking target in 1.2.1 ([#3304](https://github.com/Kludex/starlette/releases/tag/1.2.1)) and put it in its `full` extra in 1.3.0 ([#3323](https://github.com/Kludex/starlette/releases/tag/1.3.0)). The release notes read do not announce when `httpx` support will be removed.
- `httpx2` is the continuation of `httpx` under the Pydantic organisation: *"With HTTPX itself seeing limited activity recently, Pydantic is picking up stewardship under the HTTPX2 name"* ([PyPI: httpx2](https://pypi.org/project/httpx2/)). Same original author (Tom Christie), BSD-3-Clause, Python 3.11 or newer.
- The decision to switch was taken on 2026-12-04 and assigned to spec 004 (spec 004 section 1).

## Decision
`requirements-dev.txt` pins `httpx2==2.18.1` (the newest release, 7 December 2026) instead of `httpx==0.28.1`. `httpx` is no longer installed for the tests.

Reasons:
- **The warning goes away**, so a new warning in the summary is easier to notice (constitution section 3: a clean run is part of the quality gate).
- **We follow the library Starlette now targets.** The fallback to `httpx` is marked deprecated, so a later Starlette release may drop it; switching now is a one-line change, switching then would happen in a hurry when an update breaks the suite (Claude's judgment).
- **Nothing else needs `httpx`.** `pip show httpx` listed no package that requires it, and no test imports it directly since spec 004 T9 (the benchmarks use `TestClient` with threads).
- `httpx2` is a test-only dependency: the Dockerfile installs `requirements.txt` only, so the image doesn't change.

## Consequences
- **Update 2026-12-22 (spec 006 T5):** `httpx` 0.28.1 is installed again, because `langchain-core` requires it, and `httpx2` is now also in the image (the Anthropic SDK requires it). The decision doesn't change: Starlette still uses `httpx2` first. Don't uninstall `httpx` any more: LangChain needs it.
- **An existing venv keeps the old packages** until removed by hand: `pip uninstall -y httpx httpcore`, then `pip install -r requirements-dev.txt`. A new venv (and CI, which builds one per run) gets only `httpx2` and `httpcore2`.
- If a future test needs an HTTP client directly (e.g. an `AsyncClient`), it imports `httpx2`, not `httpx`.
- If Starlette ever requires a different version of `httpx2`, the pin changes here and in constitution section 1 together.
- `httpx2` is young as a project name (its 2.x line started in 2026). If it were abandoned, going back to `httpx` would be a one-line change while Starlette still accepts it.
