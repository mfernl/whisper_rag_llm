# 003 — Tasks

- **Spec:** `specs/003-security-fixes/spec.md` · **Plan:** `specs/003-security-fixes/plan.md`
- **Issue:** #3 · **Branch:** `003-security-fixes` (the pull request says `Closes #3`)
- **Last updated:** 2026-12-03 (ADR 0004: T5, T6, T10, T13 rewritten for one users table with `is_admin`. Spec Q13: no `role` claim, T7 and T13. T8 done, AC-3.5 added). 2026-12-04: T9 and T10 done)

> Rules (constitution sections 3 and 4): one commit per task, test first (red → green), every test has a docstring `Spec 003 AC-x.y: ...`, and each task names the gaps (G) and criteria (AC) it closes.
> Tests run from the repo root with Docker on: `python -m pytest -rs tests\test_auth.py tests\test_db.py`.

**Format of each task:** Closes · Depends on · Steps · Done when · Commit.

---

## Block A: foundations

### T1. New salt for every password hash
- **Closes:** G13, AC-8.1 · **Depends on:** nothing.
- **Steps:**
  - Test first in `tests/test_auth.py`: two hashes of the same password differ and both verify; a hash made with a fixed salt (the old behaviour) still verifies.
  - `app/security.py`: call `bcrypt.gensalt()` inside `hash_password()`; delete the module-level `salt`.
- **Done when:** the new tests pass; `tests\test_db.py` still 18 passed.
- **Commit:** `fix(security): use a new bcrypt salt for every password hash`
- **Done 2026-12-01**. `test_db.py` + `test_auth.py`: 20 passed. Mutation check: with the old module-level salt, `test_same_password_diff_hash` fails.

### T2. Read `SECRET_KEY` from the environment
- **Closes:** G4, AC-2.1, AC-2.3 · **Depends on:** nothing.
- **Steps:**
  - Tests first: missing `SECRET_KEY` → `RuntimeError` naming it; importing `app.main` with `subprocess.run` patched to raise → no error.
  - New `app/config.py` with `get_secret_key()` (lazy and cached, like `get_engine()`; plan section 2.1).
  - `app/main.py`: delete the `openssl` call and `clave`; use `get_secret_key()` where `SECRET_KEY` was used; call it at the start of `lifespan`.
  - `pg_engine` in `conftest.py` sets a test `SECRET_KEY`.
  - Add `SECRET_KEY` to the local `.env` (command in plan section 2.1). Cheat sheet updated.
- **Done when:** new tests pass; `docker compose up` starts the API; without `SECRET_KEY` in `.env` it refuses to start with a message naming it.
- **Commit:** `fix(auth): read the JWT signing key from the environment`
- **Done 2026-12-01.** `test_auth.py` + `test_db.py`: 24 passed; `test_fastapi.py` collects (32 tests) without `openssl`. Red first: `test_import_runs_no_commands` caught `openssl rand -hex 32`. Also refuses keys shorter than 32 characters (AC-2.1 extended, RFC 7518 section 3.2). Docker: API starts with the key (`Application startup complete`, `/openapi.json` 200); `docker compose run --rm --no-deps -e SECRET_KEY= ...` stops with `Application startup failed`. In `conftest.py` the module is imported as `app_config`, because `pg_engine` already has a local `config` (Alembic).

### T3. Test client on the test database
- **Closes:** G9, AC-6.1 · **Depends on:** T2.
- **Steps:**
  - In `conftest.py`, an `api_client` fixture (plan section 2.7):
    - Import `app.main` **inside** the fixture, not at the top of `conftest.py`: until T4, importing it loads Whisper (`app/main.py:42`), and `test_db.py` shouldn't pay for that.
    - Override `get_db` so the app uses the test's `db_session`. The override does **not** close the session: the `db_session` fixture owns it and rolls it back.
    - Yield a `TestClient(app)` **without** `with`, so `lifespan` doesn't run (today it seeds accounts with `SessionLocal()` on the dev database, not the test one).
    - Clear the overrides afterwards, in a `finally`, so they don't leak into other tests (T9 needs the real `get_db`).
  - `tests/test_auth.py`: a first test that creates a user with the `user` fixture (`articuno` / `12345`) and checks the API can see it:
    - `/login` takes query parameters today (`app/main.py:495`): send them with `params=`.
    - Assert on the status code, not the body (the body changes in T8).
    - Red first: without the override, the test fails with 404 "User not found".
  > Hint: [FastAPI, Testing Dependencies with Overrides](https://fastapi.tiangolo.com/advanced/testing-dependencies/) and [Testing Events: lifespan](https://fastapi.tiangolo.com/advanced/testing-events/). What must the override function `yield`, and why a generator? Which part of `get_db` should it not copy?
- **Done when:** the test passes; `python -m pytest --collect-only tests\test_fastapi.py` collects without `openssl` errors.
- **Commit:** `test(api): add an API client fixture on the test database`
- **Done 2026-12-02.** `test_auth.py` + `test_db.py`: 25 passed; `test_fastapi.py` collects 32 tests. Red first: without the override, `test_api_sees_fixture_user` gets 404 "User not found". Test modules don't see `conftest.py`'s imports (only its fixtures), so `test_fastapi.py` keeps its own `TestClient` import.

### T4. `lifespan`: no seeding, Whisper and the worker moved in
- **Closes:** G11, G15, part of G7, AC-5.2, AC-6.2 · **Depends on:** T2.
- **Steps:**
  - Tests first: AC-5.2 (run `lifespan` on the test DB with a fake model loader: no `users`/`admins` rows created, IWords cache filled, `pool.checkedout() == 0`) and AC-6.2 (import doesn't load the model; startup loads it once; shutdown stops the worker).
  - `lifespan`: `get_engine()`, `get_secret_key()`, `with SessionLocal() as db: load_iwords(db)`, load the model into `app.state.model`, start the worker; after `yield`, send `None` to the queue and join the thread (plan section 2.8).
  - Delete the seeding and `ADMIN_*`/`USER_*` from `app/main.py`; remove them from the local `.env`.
- **Done when:** new tests pass; `docker compose up` starts the API and `/upload` still transcribes a `.wav` (manual check).
- **Commit:** `refactor(app): load Whisper at startup and stop seeding accounts`
- **Done 2026-12-02** (except removing `ADMIN_*`/`USER_*` from the local `.env`). Manual check: `/upload` (curl) transcribed a `.wav` with the model loaded by `lifespan`. New `tests/test_app_startup.py`; with `test_auth.py` + `test_db.py`: 28 passed; `test_fastapi.py` collects 32 tests. Red first: the import test caught `whisper.load_model` at import, the seeding crashed on `hash_password(None)`. `load_whisper_model()` is a function so tests can swap it; the worker is joined with a 10 s timeout. Docker: `Application startup complete`. Found on the way: `IWord.lastDetectedBy` has `default=0` on a foreign key to `users.username` (`app/models.py:29`), so `IWord(word=...)` (`/addIwords`) fails unless a user `"0"` exists; the test fixture inserts `null()` instead.

## Block B: admins in the users table (ADR 0004)

### T5. Migration "merge admins into users"
- **Closes:** G14, AC-7.4 (database half), AC-7.5 · **Depends on:** T3.
- **Steps:**
  - Tests first in `tests/test_db.py`: a `User` stored without `is_admin` reads back `False`; a `User` with `is_admin=True` reads back `True`.
  - `models.py`: delete `Admin`; add `is_admin` to `User` with a `server_default` (plan section 2.4b).
  - Code that used `Admin`: `comprueboadmin()` (`app/main.py:584`) queries `User` with `is_admin` true until T13 deletes it; the import at `app/main.py:22`; `tests/test_app_startup.py` (counts admins: count `is_admin` users instead).
  - `alembic revision --autogenerate -m "merge admins into users"`, then write the data steps by hand in the order of plan section 2.4b: add column, name clash check, copy admins, drop `admins`. Write `downgrade()` in reverse. Review it by hand (constitution section 3).
  - Spec 001: `User` gets `is_admin` and `Admin` is gone (section 2 "not specified yet" row).
  - `alembic upgrade head` on the dev DB; your admin is now a row of `users` with `is_admin` true.
  > Hint: autogenerate compares tables and columns, not rows. Which steps of the migration will it never write for you? And if the column is added `NOT NULL` without a server default, what happens to the users already in the table?
- **Done when:** new tests pass; `test_check_alembic` and `test_alembic_downgrade` pass; `alembic current` on the dev DB = `alembic heads`; `findstr /n "Admin" app\*.py tests\*.py` finds no use of the model.
- **Commit:** `feat(db): merge the admins table into users with an is_admin flag`
- **Done 2026-12-03.** `test_db.py` + `test_auth.py` + `test_app_startup.py`: 32 passed. Red first not recorded for the `is_admin` tests (model and migration existed before they ran). Mutation check: with the clash check disabled, `test_migration_refuses_username_clash` fails with `UniqueViolation` instead of `RuntimeError`. Dev DB: `alembic current` = `heads` = `d62e087f970e`; the admin is a `users` row with `is_admin` true; `admins` is gone. Added AC-7.5 (the migration's copy and clash check), so the migration tests have a criterion.

### T6. `python -m app.create_admin`
- **Closes:** AC-7.3 · **Depends on:** T1, T5.
- **Steps:**
  - Tests first: call the script's function (not the command line) with the test session: new user stored with `is_admin` true and a verifiable hash; existing username (user or admin) refused; nothing changed in the refused case.
  - `app/create_admin.py`: a function that does the work and takes a session, plus a `main()` that asks for the username and password (`getpass`) and opens `with SessionLocal()`.
  > Hint: why split "do the work" from "ask the user"? Think about which half the test can call.
- **Done when:** tests pass; `docker compose exec server_fastAPI python -m app.create_admin` creates an admin in the dev DB.
- **Commit:** `feat(auth): add a command to create admins`
- **Done 2026-12-03.** `test_db.py` + `test_auth.py` + `test_app_startup.py`: 35 passed. Mutation check: without the existing-username check, both refusal tests fail with `UniqueViolation` instead of `ValueError`. Manual check: `docker compose exec server_fastAPI python -m app.create_admin` created an admin in the dev DB. `main()` also refuses an empty username or password and asks for the password twice. An existing normal user's name is refused too (one users table, ADR 0004).

## Block C: access tokens and headers

### T7. Access tokens with a real expiry
- **Closes:** G1, G2, G3, AC-1.1 (access half), AC-1.2, AC-1.3, AC-1.4, AC-1.6, AC-2.2, AC-4.1 · **Depends on:** T3.
- **Steps:**
  - Tests first (one per criterion; plan section 2.2).
  - New `app/auth.py`: `create_access_token(username)` with `sub`, `iat`, `exp` (a `datetime`, 30 min; no `role`, spec Q13); `decode_access_token()` that lets python-jose check `exp` and turns any `JWTError` into 401.
  - `compruebo_token()` uses it; delete `"soyadmin"`, every `verify_exp: False`, and the `print`s at `:106` and `:137`.
  > Hint: what does `jwt.decode` raise for an expired token, and what is it a subclass of? Check python-jose's docs or source before writing the `except`.
- **Done when:** new tests pass; `findstr /n "soyadmin verify_exp" app\*.py` finds nothing.
- **Commit:** `fix(auth): verify token expiry and remove the admin bypass`
- **Done 2026-12-03.** `test_auth.py` + `test_db.py` + `test_app_startup.py`: 47 passed; `test_fastapi.py` collects 32 tests. Red first: `ModuleNotFoundError: app.auth`; before that, today's token gave `JWTClaimsError: Expiration Time claim (exp) must be an integer`. Moved forward from T8: `compruebo_token()` is deleted; `get_current_principal(token, db)` in `app/auth.py` decodes and loads the user, and every user endpoint gets `db` from `Depends(get_db)` (token still in the query string). That made a control test possible: a valid user's token is accepted (AC-1.6). The word-detection loops in `/broadcast` and `/upload` use the user from `get_current_principal` instead of decoding the token again (spec G10). `/logout` still fills `revoked_tokens`, which nothing reads anymore, until T12.

### T8. Bearer header, auth dependencies and form login
- **Closes:** G5, part of G6, spec G10, AC-3.1, AC-3.2, AC-3.3, AC-3.5, AC-1.9 · **Depends on:** T7.
- **Steps:**
  - Tests first: header → OK, token only in the query → 401; login with a form body; unknown user and wrong password → same 401 and `detail`.
  - `app/auth.py`: `OAuth2PasswordBearer(tokenUrl="login")`; `get_current_principal` (exists since T7) becomes a dependency that takes the token from it and `db` from `Depends(get_db)`; `require_user` (plan section 2.5).
  - Every user endpoint: replace the `access_token` parameter and the `get_current_principal(access_token, db)` call with `Depends(require_user)`. (`compruebo_token()` was deleted in T7.)
  - `/login`: `OAuth2PasswordRequestForm`, one generic 401 (with a dummy `verify_password` for unknown users, plan section 2.4).
  - Rewrite and move the `test_login*`, `test_wrong_user`, `test_expired_token` tests from `test_fastapi.py` to `test_auth.py`.
- **Done when:** new tests pass; in Swagger (`/docs`) the "Authorize" button logs in and a protected endpoint works.
- **Commit:** `fix(auth): read tokens from the Authorization header`
- **Done 2026-12-03** (Swagger "Authorize" checked by hand 2026-12-05, in T14). `test_auth.py` + `test_db.py` + `test_app_startup.py`: 64 passed; `test_fastapi.py` collects 25 tests (its old `test_login*`, `test_wrong_user`, `test_expired_token` were rewritten in `test_auth.py`). Red first: query-only token and `params=` login accepted; a wrong password fell through to `return None` (200 with `null`); an unknown user skipped `verify_password`. `/login` returns `{"access_token", "token_type": "bearer"}` now (the shape Swagger's password flow reads); T11 adds `refresh_token`. `DUMMY_HASH` is built once at import, so a login costs one bcrypt check, not two. Found on the way: with the token in the header, `/cerrarRTsession` and `/broadcast` could no longer compare tokens, so the session owner is now stored and checked by `username` (new AC-3.5: other user → 403, unknown id → 404; before, an unknown id was a 500). `revoked_tokens` deleted (nothing read it; T12 adds the real logout). Test fix: the two tests that import `app.main` again now also restore the package attribute `app.main`, or a later `import app.main` patches a copy the API doesn't use.

### T9. One session pattern everywhere
- **Closes:** G7, AC-5.1 · **Depends on:** T8.
- **Steps:**
  - Test first: call an endpoint that succeeds and one that fails, with the real `get_db` (no override), then `pool.checkedout() == 0`.
  - Word detection in `/broadcast` and `/upload`: use the request's `db` with one `commit()` after the loop.
  - IWords endpoints: delete the `db.close()` calls that come before more use of `db`.
- **Done when:** the test passes; `findstr /n "SessionLocal()" app\main.py` only matches inside `lifespan`.
- **Commit:** `refactor(app): use one database session per request`
- **Done 2026-12-04.** `test_auth.py` + `test_db.py` + `test_app_startup.py`: 68 passed; `test_fastapi.py` collects 25 tests. New `TestDbSessions`: word detection in `/upload` and `/broadcast` writes its log through the request's session (red first: no log row, because the endpoints opened their own `SessionLocal()` and couldn't see the test's uncommitted IWord), and `test_requests_return_connections_to_pool` runs successful and failing requests with the real `get_db`, then `checkedout() == 0`. That last test already passed before the fix: the old loops closed their sessions, except when an exception stopped the loop half-way. The loops use the user from `require_user` (same session, Depends caches `get_db` per request) instead of querying it again. `comprueboadmin()` takes the request's `db` instead of `next(get_db())` (deleted in T13). `grep -n "SessionLocal()" app/main.py` matches only `lifespan`.

## Block D: refresh tokens

### T10. `RefreshToken` model and migration "add refresh_token table"
- **Closes:** AC-1.11 (storage), prepares AC-1.5, AC-1.7-AC-1.10 · **Depends on:** T5.
- **Steps:**
  - Tests first in `tests/test_db.py`: a token row without `user_id` → `IntegrityError` SQLSTATE `23502` (not_null_violation); deleting a user deletes their tokens (`ON DELETE CASCADE`).
  - Model as in plan section 2.3 (columns, FK); autogenerate; review the migration by hand.
  - Spec 001 gets the new table and criteria (constitution section 3: a task that changes another spec's behaviour updates it).
- **Done when:** new tests pass; `test_check_alembic` and `test_alembic_downgrade` pass; `alembic current` on the dev DB = `alembic heads`.
- **Done 2026-12-04.** `test_db.py` + `test_auth.py` + `test_app_startup.py`: 70 passed. Migration `d822794a82e7`; dev DB `alembic current` = `d822794a82e7 (head)`. New tests `test_refresh_token_without_user` (SQLSTATE `23502`) and `test_deleting_user_deletes_refresh_tokens`; spec 001 gets entity 3.4 and R4 (AC-4.1, AC-4.2). Found on the way: the first migration had `user_id` as `String` against `users.id` `Integer` (`DatatypeMismatch`), and a `relationship()` to `User` made the ORM set `user_id` to NULL before the delete (`NotNullViolation`), so the model has no `relationship()` and PostgreSQL's `ON DELETE CASCADE` deletes the tokens. `created_at` defaults to `time_now()` (aware UTC); `default=` takes the function, not `datetime.now()`, which would be evaluated once at import.
- **Commit:** `feat(db): add the refresh_token table`

### T11. Login returns a refresh token; `POST /refresh` rotates it
- **Closes:** AC-1.1 (refresh half), AC-1.7, AC-1.8, AC-1.10, AC-1.11, AC-1.12 · **Depends on:** T8, T10.
- **Steps:**
  - Tests first (one per criterion, spec section 5 traceability rows).
  - `app/auth.py`: issue (random token, SHA-256 hash stored, new `family_id`), rotate (revoke old + insert new in one commit, same `expires_at`), reuse detection (revoke the whole family).
  - `/login` returns `access_token`, `refresh_token`, `token_type`. New `POST /refresh`.
  > Hint: `secrets.token_urlsafe` and `hashlib.sha256`. Why does the hash need to be deterministic here, unlike passwords?
- **Done when:** new tests pass.
- **Done 2026-12-05.** `test_auth.py` + `test_db.py` + `test_app_startup.py`: 80 passed; `test_fastapi.py` collects 25 tests. New `TestRefreshTokens` (10 tests; red first: no `refresh_token` in the login body, `/refresh` 404), with helpers `refresh()`, `sha256()` and `stored_row()` (finds a row by hash, as the app does). `app/auth.py`: `create_refresh_token` returns the raw token and an unsaved row (the caller adds and commits once); a login starts a new `family_id` and expires in 24 h, a rotation passes the old family and `expires_at`. `check_refresh_token`: unknown or expired → 401; already revoked → reuse: revoke the family's active rows, commit, 401 (expired is checked first, which is safe because a family shares one `expires_at`). `/refresh` reads `{"refresh_token"}` with `Body(embed=True)`, revokes the old row and inserts the new one in one commit, and returns the same three fields as `/login`; it needs no access token, because the client calls it when that one has expired. Extra test `test_reuse_keeps_other_logins`: reuse revokes only its own login's family. Found on the way: `/refresh` first depended on `require_user`, so a bad refresh token got 401 from the missing header and the AC-1.8/AC-1.12 tests passed without reaching the check; `random.choices` replaced by `secrets` (not for security, [random module](https://docs.python.org/3/library/random.html)). Not covered: two simultaneous requests with the same token could both rotate it (a row lock, `with_for_update()`, would close it).
- **Commit:** `feat(auth): add refresh tokens with rotation`

### T12. `/logout` revokes the refresh token
- **Closes:** G8, AC-1.5 · **Depends on:** T11.
- **Steps:**
  - Test first: rewrite `test_token_revocado` (after logout, `/refresh` → 401, row revoked; a cleared app state still refuses it).
  - `/logout` takes the refresh token in the body and sets `revoked_at`. Delete `revoked_tokens`.
- **Done when:** the test passes; `findstr /n "revoked_tokens" app\*.py` finds nothing.
- **Done 2026-12-05.** `test_auth.py` + `test_db.py` + `test_app_startup.py`: 87 passed; `test_fastapi.py` collects 25 tests. New `TestLogout` (7 tests) instead of rewriting `test_token_revocado` (T14 deletes it). Red check with `git stash push -- app`: revoke, unknown and other-user failed on the old `/logout`; the other three guard behaviour that was already right. No restart test: the revocation is a database row, so the row check proves it survives a restart. `/logout` takes `{"refresh_token"}` (`Body(embed=True)`) and keeps `require_user`; `check_logout` refuses an unknown token and another user's token with the same 401 and accepts expired and revoked ones; `/logout` then calls `revoke_family`, so one rule covers a normal logout and the theft case. `revoke_family` moved out of `check_refresh_token` and is shared; it commits by itself. Decisions in spec Q14 and AC-1.5. Found on the way: logout with a token a thief had already rotated answered 200 and left the thief's token valid; a refresh token is a bearer token, so the owner check doesn't stop a thief (it can call `/refresh`), only protects other users' data. `revoked_tokens` was already deleted in T8. The `/logout` message is now English (`logout completed`).
- **Commit:** `feat(auth): revoke the refresh token on logout`

## Block E: admin endpoints

### T13. Admins log in through `/login`; admin-only endpoints
- **Closes:** the rest of G6, G12, AC-3.4, AC-7.1, AC-7.2, AC-7.4 (API half) · **Depends on:** T6, T11.
- **Steps:**
  - Tests first: login of an `is_admin` user → access token without a `role` claim (and a refresh token); parametrized test over the six endpoints (no token → 401, user token → 403, admin token → allowed, `/hoststatus` excluded from the "allowed" case); an admin whose `is_admin` is set to false gets 403 with the token issued before; `/register` with an extra `is_admin=true` → stored user is not an admin.
  - `require_admin` (reads `is_admin` from the database, plan section 2.5) on the six endpoints. Remove `adminuname`/`adminpswd` and `comprueboadmin()`.
- **Done when:** new tests pass; `findstr /n "adminpswd comprueboadmin" app\main.py` finds nothing.
- **Done 2026-12-05.** `test_auth.py` + `test_db.py` + `test_app_startup.py`: 108 passed; `test_fastapi.py` collects 25 tests; the `findstr` finds nothing. New `TestAdminEndpoints` (21 tests) with an `admin` fixture ("lugia", `is_admin=True`) and `admin_request()`, which sends each endpoint a request it accepts, so 200 means "allowed". Red first: 14 failed (no 403 for users, old endpoints still asked for `adminuname`/`adminpswd`); 7 already passed (admin login, 401 without a token on the three status endpoints, 422 for query credentials). `require_admin` in `app/auth.py` (403 if `is_admin` is false, read from the request's user row) on the six endpoints; `comprueboadmin()` and the query credentials deleted. Found on the way: `/register` also took the new user's password in the query string (constitution section 5), so it now reads a `RegisterRequest` JSON body; it declares no `is_admin`, and Pydantic ignores undeclared fields, which is what makes AC-7.4 hold. Four older tests used `/appstatus` as "any protected endpoint" with a user's token; they now use `USER_ENDPOINT` (`/crearRTsession`) with the `rt_sessions_isolated` fixture, which swaps the global `sesiones` dict. The IWords tests restore `IWORDS_CACHE` (`iwords_cache_restored`), because the endpoints reload it from the test's database.
- **Commit:** `feat(auth): protect admin endpoints with is_admin`

## Block F: close the spec

### T14. Close spec 003
- **Closes:** the spec · **Depends on:** T1-T13.
- **Steps:**
  - Run every check in spec section 5 and fill "Passes today?" with the date; mark each gap resolved with its task and commit; Status → Implemented.
  - Delete from `tests/test_fastapi.py` the tests moved to `test_auth.py`; the remaining skips name spec 004/005 and say why.
  - Update `docs/architecture.md`, the cheat sheet and CLAUDE.md.
- **Done when:** `python -m pytest -rs tests\test_auth.py tests\test_db.py` all green; every skip has a reason.
- **Done 2026-12-05.** `python -m pytest -rs tests\test_auth.py tests\test_db.py tests\test_app_startup.py tests\test_fastapi.py`: 109 passed, 20 skipped. Every row of spec section 5 ran and passes (rows filled with the tests that check them; several were done in T1-T7 but never updated); every gap in section 6 marked resolved with its task and commit; status Implemented. `tests/test_fastapi.py`: deleted `test_token_revocado`, `test_close_session`, `test_close_session_wrongtoken`, `test_close_session_sessionNotFound` (covered by `TestLogout`, `TestSessionOwner`, `test_soyadmin_rejected`); `test_get_openapi` runs again (AC-6.1); every remaining skip names spec 004 (audio, Whisper, GPU; `test_word_error_rate` moved from 005 because it needs Whisper and the audio) or 005 (IWords default bug, real-time sessions in the DB) and says why; the commented `@pytest.mark.asyncio` is gone. `docs/architecture.md` gets section 8 (authentication and authorization) and the one-session-per-request rule in section 7. Swagger "Authorize" checked by hand 2026-12-05 (T8's last "done when"): login and a protected endpoint work.
- **Commit:** `docs(spec): close spec 003`

Then open the PR (`Closes #3`) and merges with a merge commit.
