# 003 — Security fixes and session handling

- **Status:** Implemented 2026-12-05 (T1-T14 done; every check in section 5 passes). Approved 2026-12-01.
- **Phase:** 3
- **Issue / branch:** #3 · `003-security-fixes` (the PR closes #3)
- **Last updated:** 2026-12-03 (ADR 0004: one users table with `is_admin`; Q10, AC-3.4, AC-7.3, AC-7.4, G14 rewritten. Q13: no `role` claim in tokens. T8: AC-3.5 added, real-time session owner checked by username. T9: AC-5.1 verified)
- **Related:** `docs/decisions/0004-one-users-table-with-is-admin.md`, `specs/constitution.md` (section 5 Secrets, Credentials, Tokens; section 3 testing), `specs/002-postgres-pgvector/spec.md` (gap G10), `docs/architecture.md` section 7 (engine and sessions)

> New work, not retroactive: sections 3 and 6 describe the code **as it is now** (line numbers as of `2fcc8b3`),
> and section 4 describes what it must do when this spec is implemented.

---

## 1. Context

Constitution section 5 sets the security rules: tokens always expire and are always verified, there are no hard-coded tokens or bypasses, secrets come from the environment and never appear in logs, and credentials and tokens never travel in URLs. Spec 002 found code in `app/main.py` that breaks these rules (its gap G10) and moved the fixes here.

Reading the code for this spec showed the problem is wider than G10: **every** endpoint receives the access token as a query parameter, and `/login`, `/register` and the IWords endpoints also receive passwords there. Query strings end up in server logs, proxy logs and browser history, which is why RFC 6750 says bearer tokens should not be passed in page URLs ([RFC 6750 section 5.3](https://www.rfc-editor.org/rfc/rfc6750#section-5.3)).

The spec also covers **session handling** (database sessions, not real-time sessions). `app/main.py` opens sessions in three different ways, and two of them can leave a connection open when an error happens. It was decided on 2026-11-22 to fix this together with the security work, because it touches the same functions (2026-12-01: one spec, not two).

Finally, the API tests in `tests/test_fastapi.py` are all skipped today. They are the tests that would check these rules, so making them run is part of this spec.

## 2. Scope

### In scope
- Token creation and verification: standard expiry claim, always verified, no bypass.
- Access tokens (30 minutes) and refresh tokens (24 hours from login, rotated on every use, revocable), with a new `POST /refresh` endpoint and a new table for refresh tokens (one Alembic migration, reviewed by hand, constitution section 3).
- Admin login through the same `/login`; admin-only endpoints (user management, IWords, server information).
- Removing the startup seeding of an admin and a user.
- One `users` table with an `is_admin` column; the `admins` table is removed (ADR 0004).
- A new bcrypt salt for every password hash.
- Loading the Whisper model and starting the transcription worker in `lifespan` instead of at import.
- The JWT signing key read from the environment.
- Moving tokens and credentials out of query strings, for every endpoint.
- Removing secrets (tokens, token payloads) from the output.
- One rule for opening and closing database sessions, applied everywhere in `app/main.py`.
- Making the auth and session tests in `tests/test_fastapi.py` run against the testcontainers database.

### Out of scope
| Item | Where it goes |
|---|---|
| Real-time sessions stored in the database (ADR 0002). *(The in-memory owner check by `username` moved into this spec in T8, AC-3.5: with the token in the header, endpoints no longer see the raw token to compare.)* | `005-ingestion` |
| Upload limits (size, quota) from constitution section 5 | The spec that adds the limits (`005-ingestion` or later) |
| Tests that need audio, Whisper or a GPU (`/upload`, `/broadcast`, `/hoststatus`) | `004-ci` |
| Renaming endpoints and messages from Spanish to English (`/crearRTsession`, error texts) | Not planned; a future clean-up spec if wanted |
| Running the suite on GitHub Actions | `004-ci` |
| Forcing a user out: revoke **all** their refresh tokens (every family, every device), for a stolen or disabled account. Not needed when an admin loses `is_admin`: tokens carry no role and `require_admin` reads the flag from the database on every request, so the admin rights end at once and the person stays a normal user (decided 2026-12-05). Deleting a user already removes their tokens (`ON DELETE CASCADE`). | A future spec with a disable-user feature (script or admin endpoint) |

## 3. Components (current state)

### 3.1 Tokens
- **Created by** `create_token()` (`app/main.py:102`): HS256, payload `{"username", "exp"}`, where `exp` is an **ISO date string**. RFC 7519 defines `exp` as a NumericDate (seconds since the epoch) ([RFC 7519 section 4.1.4](https://www.rfc-editor.org/rfc/rfc7519#section-4.1.4)), so python-jose can't check it. That is why every `jwt.decode` call passes `verify_exp: False` (`:136`, `:165`, `:274`, `:372`), and `compruebo_token()` compares the dates by hand (`:149`). Lifetime: `TOKEN_EXP_SECS = 86400` (24 h).
- **Checked by** `compruebo_token()` (`:129`): skipped entirely when the token is the string `"soyadmin"` (`:131`); rejects tokens in the in-memory `revoked_tokens` set (`:52`, filled by `/logout`); checks the user still exists.
- **Signing key:** `SECRET_KEY` is generated at import time by running `openssl rand -hex 32` (`:30`). A new key on every start means every token dies on restart, and importing `app.main` fails where `openssl` isn't on PATH (which breaks test collection on Windows).

### 3.2 Credentials and tokens in requests
- Every protected endpoint declares `access_token` as a plain function parameter, which FastAPI reads from the query string.
- `/login` takes `username` and `password` as query parameters (`:495`).
- `/register` (`:473`), `/addIWordsCsv` (`:615`) and `/deleteIWordsCsv` (`:647`) take the **admin's username and password** as query parameters on every call; `comprueboadmin()` (`:591`) checks them. There is no admin token.

### 3.3 Output
- `create_token()` prints the expiry (`:106`); `compruebo_token()` prints the whole decoded payload (`:137`).

### 3.4 Database sessions
Three patterns today:
- `Depends(get_db)` in `/register`, `/login`, `/addIWordsCsv`, `/deleteIWordsCsv` (`:473`, `:495`, `:615`, `:647`). Correct, but the IWords endpoints call `db.close()` and then use `db` again (`:637-639`, `:655-658`, `:682-684`).
- `next(get_db())` by hand in `compruebo_token()` (`:142`) and `comprueboadmin()` (`:593`). They close the session themselves, but the generator's `finally` never runs.
- `SessionLocal()` directly in `lifespan` (`:63`) and once **per segment** in the word-detection loops of `/broadcast` (`:265`) and `/upload` (`:363`), with no `try/finally`: an exception leaves the connection checked out. In `lifespan`, `db.close()` (`:70`) is inside the `if` and `db` is used afterwards.
- Background: `docs/architecture.md` section 7 (one session per request, closed at the end).

### 3.5 API tests
- `tests/test_fastapi.py` (32 tests): all skipped. Its `TestClient` imports `app.main` at module level, so it needs `openssl` and the Whisper model at collection time. Its tests use the `user` fixture's data, which lives in the `db_session` transaction, so the API (which opens its own sessions) can't see it.

## 4. Requirements and acceptance criteria

### R1. Tokens always expire and are always verified
**As** a user, **I want** my token to stop working when it expires or I log out, **so that** a stolen or old token can't be used forever.

- **AC-1.1** WHEN a user or admin logs in, THE SYSTEM SHALL return an access token whose `exp` claim is a NumericDate 30 minutes after the login, and a refresh token that expires 24 hours after the login (Q2, Q3, Q8).
- **AC-1.2** IF a request carries an expired token, THEN THE SYSTEM SHALL reject it with 401.
- **AC-1.3** IF a request carries a token with an invalid signature or that is not a valid JWT, THEN THE SYSTEM SHALL reject it with 401.
- **AC-1.4** IF a request carries the string `soyadmin` (or any other non-JWT value) as its token, THEN THE SYSTEM SHALL reject it with 401.
- **AC-1.5** WHEN a client calls `/logout`, THE SYSTEM SHALL revoke its refresh token in the database, so it can't be used again, even after a restart ([RFC 7009](https://www.rfc-editor.org/rfc/rfc7009)). The access token is not revoked: it keeps working until its `exp` (at most 30 minutes), as in common practice; the client discards it. `/logout` takes the refresh token in a JSON body and also needs the access token; it revokes the whole family of that refresh token (the login), so a token a thief got by rotating first stops working too (AC-1.10). An unknown token or another user's token gets the same 401; an expired or already revoked one gets 200, because that session is already over (Q14).
- **AC-1.6** IF a request carries a valid token for a user that no longer exists, THEN THE SYSTEM SHALL reject it with 401.
- **AC-1.7** WHEN a client sends a valid refresh token to `POST /refresh`, THE SYSTEM SHALL return a new access token (30 minutes) and a new refresh token with the **same** 24-hour expiry as the old one, and SHALL invalidate the old refresh token (rotation, [RFC 9700 section 4.14](https://www.rfc-editor.org/rfc/rfc9700#section-4.14); idle and absolute timeouts, [OWASP Session Management, Session Expiration](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html#session-expiration)).
- **AC-1.8** IF a refresh token is expired (24 hours after login, however often it was rotated), revoked, or unknown, THEN THE SYSTEM SHALL reject the refresh with 401, and the user SHALL log in again.
- **AC-1.9** IF a login fails because the username doesn't exist or the password is wrong, THEN THE SYSTEM SHALL answer 401 with the same message in both cases (Q4).
- **AC-1.10** IF a refresh token that was already rotated is used again, THEN THE SYSTEM SHALL reject it with 401 and revoke every refresh token issued from the same login (reuse detection, [RFC 9700 section 4.14.2](https://www.rfc-editor.org/rfc/rfc9700#section-4.14.2)).
- **AC-1.11** WHEN a refresh token is stored, THE SYSTEM SHALL store only a hash of it, never the token itself, so a database leak doesn't expose usable tokens.
- **AC-1.12** IF a refresh token is sent to any endpoint other than `/refresh` (or an access token to `/refresh`), THEN THE SYSTEM SHALL reject it with 401.

### R2. The signing key comes from the environment
**As** the developer, **I want** the signing key to come from an environment variable, **so that** tokens survive a restart, the key is never in git, and the app doesn't depend on `openssl`.

- **AC-2.1** IF `SECRET_KEY` is not set or is shorter than 32 characters, THEN THE SYSTEM SHALL refuse to start and raise an error that names it (HS256 needs a key of at least 256 bits, [RFC 7518 section 3.2](https://www.rfc-editor.org/rfc/rfc7518#section-3.2)).
- **AC-2.2** WHEN the app restarts with the same `SECRET_KEY`, THE SYSTEM SHALL accept a token issued before the restart that hasn't expired.
- **AC-2.3** WHEN `app.main` is imported, THE SYSTEM SHALL NOT run external commands (no `openssl`).

### R3. Credentials and tokens never travel in URLs
**As** a user, **I want** my password and token to stay out of URLs, **so that** they don't end up in logs or browser history.

- **AC-3.1** WHEN a protected endpoint is called, THE SYSTEM SHALL read the access token only from the `Authorization: Bearer <token>` header ([RFC 6750 section 2.1](https://www.rfc-editor.org/rfc/rfc6750#section-2.1)).
- **AC-3.2** IF a protected endpoint is called with the token only in the query string, THEN THE SYSTEM SHALL reject it with 401.
- **AC-3.3** WHEN `/login` is called, THE SYSTEM SHALL read the username and password from the request body, not the query string.
- **AC-3.4** WHEN a user with `is_admin` true logs in through `/login` (credentials in the request body), THE SYSTEM SHALL return an access token like any user's (no role claim, Q13); admin-only endpoints SHALL authenticate the admin with that token in the `Authorization` header and allow the request because `is_admin` is true in the database, never with credentials in the query string (Q1, Q10).
- **AC-3.5** IF a user calls `/cerrarRTsession` or `/broadcast` for a real-time session that another user created, THEN THE SYSTEM SHALL reject it with 403 and leave the session unchanged; IF the session doesn't exist, THEN THE SYSTEM SHALL answer 404. Ownership is checked by `username`, not by comparing tokens (added in T8, 2026-12-03).

### R4. Secrets never appear in the output
**As** the developer, **I want** tokens and their contents kept out of the logs, **so that** anyone who reads the logs can't impersonate a user.

- **AC-4.1** WHEN a user logs in and then calls a protected endpoint, THE SYSTEM SHALL NOT write the token, its payload or the password to stdout or the logs.

### R5. Every database session is closed
**As** the developer, **I want** every database session to be closed when its work ends, even after an error, **so that** connections don't leak and the pool doesn't run out.

- **AC-5.1** WHEN a request finishes, successfully or with an error, THE SYSTEM SHALL have returned every connection it used to the pool (`engine.pool.checkedout() == 0`).
- **AC-5.2** WHEN the app starts, THE SYSTEM SHALL NOT create any user or admin (no seeding, Q6), SHALL still load the IWords cache, and SHALL leave no connection checked out after startup.

### R7. Admin-only endpoints
**As** the admin, **I want** user management, the IWords list and the server information restricted to admins, **so that** a normal user can't change them or see server internals (least privilege).

- **AC-7.1** IF a request without an admin token calls `/register`, `/addIWordsCsv`, `/deleteIWordsCsv`, `/appstatus`, `/hoststatus` or `/appstatistics`, THEN THE SYSTEM SHALL reject it (401 without a valid token, 403 with a valid non-admin token) (Q5).
- **AC-7.2** WHEN an admin token calls one of those endpoints, THE SYSTEM SHALL let the request through.
- **AC-7.3** WHEN the create-admin script runs with a new username and a password, THE SYSTEM SHALL store a user with `is_admin` true and a bcrypt hash of the password; IF the username already exists, THEN it SHALL refuse and change nothing (Q9, Q10).
- **AC-7.4** WHEN a user is stored without a value for `is_admin`, THE SYSTEM SHALL store `false` (database default); WHEN `/register` creates a user, THE SYSTEM SHALL store `is_admin` false, even if the request sends `is_admin=true` (no mass assignment, ADR 0004). Only the create-admin script creates admins (Q10).
- **AC-7.5** WHEN the migration that merges `admins` into `users` runs, THE SYSTEM SHALL copy every admin into `users` with `is_admin` true and the same password hash, and drop `admins`; IF a username exists in both tables, THEN the migration SHALL fail with an error naming the usernames and change nothing (ADR 0004).

### R8. Every password gets its own salt
**As** a user, **I want** my password hash to be unique even if someone else picks the same password, **so that** a leaked hash table doesn't reveal which accounts share a password.

- **AC-8.1** WHEN two passwords are hashed, even equal ones, THE SYSTEM SHALL use a new random salt for each, so the hashes differ; hashes stored before the fix SHALL still verify (Q11).

### R6. The API tests run against the test database
**As** the developer, **I want** the auth tests to run against the throwaway PostgreSQL, **so that** R1-R5 are checked automatically.

- **AC-6.1** WHEN the test suite runs with Docker available, THE SYSTEM SHALL collect `tests/test_fastapi.py` without needing `openssl`, and SHALL run its auth and session tests against the `pg_engine` database instead of skipping them.
- **AC-6.2** WHEN `app.main` is imported, THE SYSTEM SHALL NOT load the Whisper model or start the transcription worker; both SHALL happen when the app starts (`lifespan`), and the worker SHALL stop when the app shuts down (Q12).

## 5. Traceability

| Criterion | How it is checked (test or command) | Passes today? |
|---|---|---|
| AC-1.1 | `test_access_token_exp_is_numeric_30_min`, `test_login_returns_refresh_token` (refresh token row expires 24 h after login); admin: `test_admin_logs_in_through_login` | Yes (2026-12-05, T8, T11, T13) |
| AC-1.2 | `test_expired_token_rejected` (decode) and `test_expired_token_rejected_by_endpoint` (header) in `tests/test_auth.py` | Yes (2026-12-03, T8) |
| AC-1.3 | `test_wrong_signature_rejected`, `test_not_a_jwt_rejected` [not-a-jwt, a.b.c, empty] in `tests/test_auth.py` | Yes (2026-12-05, T7) |
| AC-1.4 | `test_soyadmin_rejected` (the old `soyadmin` uses in `test_fastapi.py` were deleted or are skipped for spec 004 with a reason) | Yes (2026-12-05, T7) |
| AC-1.5 | `TestLogout` in `tests/test_auth.py`: logout revokes the row and `/refresh` → 401 (a DB row survives a restart, so no separate restart test); access token still works; unknown or other user's token → 401, nothing changed; expired → 200; already revoked → 200 and the family is revoked; no access token → 401 | Yes (2026-12-05, T12) |
| AC-1.6 | `test_token_for_unknown_user_rejected`, control `test_token_for_existing_user_accepted` | Yes (2026-12-03, T8; header) |
| AC-1.7 | `test_refresh_rotates`: new access token works, new refresh token has the same expiry and family, old one revoked | Yes (2026-12-05, T11) |
| AC-1.8 | `test_bad_refresh_token_rejected` [expired, revoked, unknown] → 401 | Yes (2026-12-05, T11) |
| AC-1.9 | `test_login_failures_look_the_same` (both 401, same body); `test_unknown_user_still_checks_a_password` (dummy hash) | Yes (2026-12-03, T8) |
| AC-1.10 | `test_reuse_revokes_family`, `test_reuse_keeps_other_logins`; at logout `test_logout_already_revoked_revokes_family` | Yes (2026-12-05, T11, T12) |
| AC-1.11 | `test_only_hash_is_stored` | Yes (2026-12-05, T11) |
| AC-1.12 | `test_refresh_token_on_endpoint_rejected`, `test_access_token_on_refresh_rejected` | Yes (2026-12-05, T11) |
| AC-2.1 | `test_missing_secret_key`, `test_short_secret_key`, `test_secret_key_from_env` in `tests/test_auth.py`; `lifespan` calls `get_secret_key()`. Manual: `docker compose run --rm --no-deps -e SECRET_KEY= server_fastAPI uvicorn app.main:app` | Yes (2026-12-01, T2): tests pass; the container stops with `RuntimeError: [ERR]: JWT signing key (SECRET_KEY) not found` and `Application startup failed` |
| AC-2.2 | `test_token_survives_restart` (cached key forgotten, same `SECRET_KEY` → token accepted) | Yes (2026-12-05, T7) |
| AC-2.3 | `test_import_runs_no_commands`: `subprocess.run` replaced by a failing function, `app.main` imported again | Yes (2026-12-01, T2). Before the fix it failed with `ran a command at import: (['openssl', 'rand', '-hex', '32'],)` |
| AC-3.1, AC-3.2 | `TestBearerHeader` in `tests/test_auth.py`: header → 200; same token as query param only → 401; no or malformed header → 401 with `WWW-Authenticate: Bearer` | Yes (2026-12-03, T8) |
| AC-3.3 | `TestLogin`: form body → 200 with `access_token` and `token_type`; credentials in the query or empty fields → 422 | Yes (2026-12-03, T8) |
| AC-3.5 | `TestSessionOwner`: owner closes → 200; another user closes or broadcasts → 403; unknown session id → 404 | Yes (2026-12-03, T8) |
| AC-3.4 | `test_admin_logs_in_through_login` (claims are only `sub`, `iat`, `exp`; refresh token stored for the admin); `test_admin_endpoint_with_admin_token` (token in the header); `test_register_credentials_not_in_query` (422) | Yes (2026-12-05, T13) |
| AC-4.1 | `test_no_token_or_payload_printed` (`capsys`: neither the token nor `articuno` printed during login and a request) | Yes (2026-12-05, T7) |
| AC-5.1 | `TestDbSessions` in `tests/test_auth.py`: requests that succeed and fail with the real `get_db`, then `pg_engine.pool.checkedout() == 0`; word detection in `/upload` and `/broadcast` writes through the request's session | Yes (2026-12-04, T9) |
| AC-5.2 | `test_startup_creates_no_accounts` in `tests/test_app_startup.py` | Yes (2026-12-05, T4) |
| AC-6.2 | `test_import_loads_no_model_and_starts_no_thread`, `test_startup_loads_model_once_and_shutdown_stops_worker` in `tests/test_app_startup.py` | Yes (2026-12-05, T4) |
| AC-7.1 | `test_admin_endpoint_without_token` (401) and `test_admin_endpoint_with_user_token` (403, `/hoststatus` included: the check runs before the GPU) over the six endpoints; `test_admin_flag_removed_takes_effect` (old token, flag removed → 403) | Yes (2026-12-05, T13) |
| AC-7.2 | `test_admin_endpoint_with_admin_token` over five endpoints (GPU endpoint `/hoststatus` excluded → `004-ci`) | Yes (2026-12-05, T13) |
| AC-7.3 | `test_create_admin`, `test_create_admin_refuses_existing_admin`, `test_create_admin_refuses_existing_user` | Yes (2026-12-05, T6) |
| AC-7.4 | `test_user_is_not_admin`, `test_user_is_admin` in `tests/test_db.py` (stored `False` without a value); `test_register_ignores_is_admin` (`/register` body with `is_admin: true` → stored `False`) | Yes (2026-12-05, T6, T13) |
| AC-7.5 | `test_migration_copies_admins`, `test_migration_refuses_username_clash` in `tests/test_db.py`: downgrade to `e6edc15da35a`, insert rows, upgrade | Yes (2026-12-03, T5) |
| AC-8.1 | `test_same_password_diff_hash`, `test_old_hash_still_verifies` | Yes (2026-12-05, T1) |
| AC-6.1 | `python -m pytest -rs tests\test_fastapi.py` collects without `openssl` (1 passed, 20 skipped); the auth and session tests now live in `tests/test_auth.py` and run on `pg_engine` through `api_client` (`test_api_sees_fixture_user`, `TestSessionOwner`, `TestLogout`, ...); every remaining skip names spec 004 or 005 and says why | Yes (2026-12-05, T3, T14) |

> Fill "Passes today?" by running the check, not from memory, and write the date.

## 6. Known gaps

- **G1. `"soyadmin"` bypass** (`app/main.py:131`). Breaks constitution section 5 Tokens. → AC-1.4
  **Resolved 2026-12-03 (T7, `2e979a8`).**
- **G2. Expiry not verified by the library** (`verify_exp: False` at `:136`, `:165`, `:274`, `:372`; `exp` stored as an ISO string at `:105`). → AC-1.1, AC-1.2
  **Resolved 2026-12-03 (T7, `2e979a8`).**
- **G3. Secrets printed** (payload `:137`, expiry `:106`). Breaks section 5 Secrets. → AC-4.1
  **Resolved 2026-12-03 (T7, `2e979a8`).**
- **G4. Signing key from `openssl` at import time** (`:30`). New key per restart; breaks collection without `openssl`. → R2
  **Resolved 2026-12-01 (T2, `f9fb83b`):** `get_secret_key()` in `app/config.py` reads `SECRET_KEY` lazily; `lifespan` calls it; no command runs at import.
- **G5. Tokens in query strings, on every protected endpoint.** Breaks section 5 Credentials. → AC-3.1, AC-3.2
  **Resolved 2026-12-03 (T8, `c1a8206`).**
- **G6. Passwords in query strings**: `/login` (`:495`), and the admin's credentials on `/register` (`:473`), `/addIWordsCsv` (`:615`), `/deleteIWordsCsv` (`:647`). Breaks section 5 Credentials. → AC-3.3, AC-3.4. Found in T13: `/register` also took the **new** user's password as a query parameter; it now reads `username` and `password` from a JSON body.
  **Resolved 2026-12-03 (T8, `c1a8206`: `/login`) and 2026-12-05 (T13, `2b6239f`: admin credentials, `/register` body).**
- **G7. Three session patterns, two of them unsafe** (section 3.4), plus `db` used after `close()` in `lifespan` and the IWords endpoints. → R5
  **Resolved 2026-12-02 (T4, `bd6b77d`: `lifespan`) and 2026-12-04 (T9, `dc70a2a`: endpoints).**
- **G8. `revoked_tokens` lives in memory** (`:52`). Today it doesn't matter, because a restart changes the key and kills every token. Once the key is stable (R2), a token revoked by `/logout` becomes valid again after a restart. → Q2, Q8: long-lived refresh tokens are stored and revoked in the database (AC-1.5, AC-1.7-AC-1.11). The in-memory `revoked_tokens` list is removed: access tokens are not revoked and run out within 30 minutes (accepted risk).
  **Resolved 2026-12-05 (T12, `e660d7c`; `revoked_tokens` itself was deleted in T8).**
- **G11. Seed admin and user created at startup** (`lifespan`, `:65-76`) from `ADMIN_*`/`USER_*` variables; crashes with an unclear error if `ADMIN_PASSWORD` is missing. → AC-5.2 (seeding removed, Q6). `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `USER_USERNAME`, `USER_PASSWORD` leave the code and `.env`.
  **Resolved 2026-12-02 (T4, `bd6b77d`).**
- **G12. `/appstatus`, `/hoststatus`, `/appstatistics` open to any user.** → R7
  **Resolved 2026-12-05 (T13, `2b6239f`).**
- **G13. One bcrypt salt for every password.** `app/security.py` calls `bcrypt.gensalt()` once at import and reuses it, so equal passwords get equal hashes. Found while writing `plan.md`. → R8
  **Resolved 2026-12-01 (T1, `bb370ca`).**
- **G14. Admins and users live in two tables with the same columns**, so `/login` can't tell which table to check, and the `refresh_token` table would need two owner columns. → ADR 0004: one `users` table with `is_admin`; the migration copies the existing admins into `users` and drops `admins` (AC-7.4, Q10). First answer (2026-12-01, replaced 2026-12-03): an `admin_` username prefix enforced by CHECK constraints.
  **Resolved 2026-12-03 (T5, `8e9547b`).**
- **G15. Whisper is loaded at import** (`MODEL = whisper.load_model(...)`, `:43`) and the worker thread starts at import (`:431-432`), so every test run that imports `app.main` loads the model, and the thread is never stopped. → AC-6.2 (Q12)
  **Resolved 2026-12-02 (T4, `bd6b77d`).**
- **G9. API tests can't run** (section 3.5). → R6
  **Resolved 2026-12-02 (T3, `c17e7c1`).**
- **G10. `/crearRTsession` decodes the token a second time** (`:165`) after `compruebo_token()` already did. Once verification returns the user, endpoints should use that instead of decoding again (same at `:274`, `:372`). Not a rule violation; a design note for `plan.md`.
  **Resolved 2026-12-03 (T8, `c1a8206`).**

## 7. Open questions

- **Q1. How do admins authenticate?** **Answered 2026-12-01: (a)** an admin login that returns a token with `"role": "admin"`; admin endpoints require that role (AC-3.4). **Revised 2026-12-03 (Q13):** the same login and token as users; admin endpoints check `is_admin` in the database. Rejected: admin credentials on every call (the password would travel on every request).
- **Q2. What happens to revoked tokens after a restart (G8)?** **Answered 2026-12-01:** short access tokens (30 minutes); first answer was "in-memory list only", revised the same day by Q8 (a2): refresh tokens live in the database, so logout survives a restart. Access tokens are not revoked at all (in-memory list removed, decided 2026-12-01): they run out within 30 minutes.
- **Q3. Token lifetime.** **Answered 2026-12-01:** access token 30 minutes (idle timeout), refresh token 24 hours from login, never extended by rotation (absolute timeout).
- **Q4. `/login` error messages.** **Answered 2026-12-01:** one 401 with the same message for an unknown user and a wrong password (AC-1.9), as OWASP recommends ([Authentication Cheat Sheet, "Authentication and Error Messages"](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html#authentication-and-error-messages)).
- **Q5. Who may call `/appstatus`, `/hoststatus` and `/appstatistics`?** **Answered 2026-12-01:** admin only, in this spec (R7).
- **Q6. Seed users.** **Answered 2026-12-01:** delete the admin and user seeding from `lifespan` and the `ADMIN_*`/`USER_*` variables. `lifespan` keeps `get_engine()` (spec 002 AC-3.1: the app refuses to start without `POSTGRES_*`) and `load_iwords()` (the IWords cache), inside a `with SessionLocal()` (AC-5.2).
- **Q7. JWT library.** **Answered 2026-12-01:** keep python-jose (constitution section 1 unchanged, no ADR).
- **Q8. How does the client get a renewed token (AC-1.7)?**
  - (a) An explicit `POST /refresh` endpoint: the client sends its valid token in the header and gets a new one.
  - (b) Automatically: every authenticated response carries a new token in a header, and the client swaps it.
  - Suggested: (a). Renewal lives in one endpoint, the tests stay simple, and the other endpoints don't change their responses. (b) touches every endpoint, and a client that forgets to swap the token gets logged out after 30 minutes anyway.
  - (a) split into (a1) `/refresh` with the access token, no table, or (a2) the standard access + refresh token pair, refresh tokens stored in the database and rotated ([RFC 6749 section 1.5](https://www.rfc-editor.org/rfc/rfc6749#section-1.5), [RFC 9700 section 4.14](https://www.rfc-editor.org/rfc/rfc9700#section-4.14)).
  - **Answered 2026-12-01: (a2).** It's the pattern used in real products, and it makes logout survive restarts. The client (not the endpoints) calls `/refresh` when the access token expires.
- **Q9. Without seeding, how is the first admin created?** Without an admin nobody can call `/register`.
  - (a) A small command-line script (e.g. `python -m app.create_admin`) that asks for the username and password and stores the bcrypt hash. Run once per database, inside the API container or from cmd.
  - (b) By hand with `psql`, inserting a bcrypt hash generated separately.
  - Not an Alembic data migration: the password (or its hash) would end up in git.
  - Suggested: (a). It's repeatable, it uses `hash_password()` from `app/security.py`, and it can be tested.
  - **Answered 2026-12-01: (a)**, a command-line script that creates an admin.
- **Q10. One `/login` or a separate admin login?** **Answered 2026-12-01:** one `/login`. First design: admin usernames start with `admin_`, so the prefix says which table to check. **Revised 2026-12-03 (ADR 0004):** one `users` table with `is_admin`, so `/login` does one lookup and the prefix is dropped. Accepted risk: a bug that lets `/register` set `is_admin` would create an admin (mass assignment), covered by AC-7.4.
- **Q11. Fix the shared bcrypt salt (G13) here?** **Answered 2026-12-01:** yes, R8.
- **Q12. Move the Whisper model load into `lifespan` here, or in `004-ci`?** **Answered 2026-12-01:** here (AC-6.2), so the API tests don't load the model.
- **Q13. Do access tokens carry a `role` claim?** **Answered 2026-12-03:** no. Admin endpoints read `is_admin` from the database (plan section 2.5), so the server never uses the claim, and no client in this project reads it (YAGNI, [Fowler, Yagni](https://martinfowler.com/bliki/Yagni.html)). It would also go stale for up to 30 minutes after the flag changes. If a client ever needs it, the `/login` response or a `GET /me` endpoint can return `is_admin`.
- **Q14. What does `/logout` do with a bad, expired or already revoked refresh token?** **Answered 2026-12-05:** an unknown token or another user's token → 401, the same answer, so it doesn't reveal that a token exists; an expired token → 200, the session is already over; an already revoked token → 200 and the whole family is revoked, because a revoked token showing up again may mean a thief rotated it first ([RFC 9700 section 4.14.2](https://www.rfc-editor.org/rfc/rfc9700#section-4.14.2)). `/logout` keeps `require_user` and checks the owner. This doesn't stop a thief, who can already call `/refresh` with the token (a refresh token is a bearer token, [RFC 6750 section 1.2](https://www.rfc-editor.org/rfc/rfc6750#section-1.2)); it keeps an endpoint that knows the caller from changing another user's data.
