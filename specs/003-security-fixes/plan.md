# 003 — Plan: security fixes and session handling

- **Status:** Approved 2026-12-01 (drafted by Claude, section 6 answered by Marco). Next: `tasks.md`
- **Spec:** `specs/003-security-fixes/spec.md` (approved 2026-12-01). This file is the **how**; it can change without changing the spec.

---

## 1. Target structure

```
app/
  config.py        NEW  get_secret_key(): reads SECRET_KEY lazily, like get_engine() (R2)
  auth.py          NEW  token logic and auth dependencies (R1, R3, R7)
  create_admin.py  NEW  python -m app.create_admin (AC-7.3)
  database.py      get_engine(), SessionLocal, get_db()  (unchanged)
  models.py        + RefreshToken
  security.py      hash_password (new salt per call, R8), verify_password, + hash_refresh_token
  main.py          endpoints only; no token code, no SessionLocal() in endpoints
alembic/versions/  + "add admin username prefix checks"  + "add refresh_token table"
tests/test_auth.py NEW  R1-R4, R7 tests (fast: no audio, no GPU)
tests/test_fastapi.py   keeps the audio/GPU tests (skipped → 004/005)
conftest.py        + SECRET_KEY in pg_engine, + api_client fixture
```

Why a new `tests/test_auth.py` instead of reviving `test_fastapi.py`: the auth tests need nothing from Whisper, and `test_fastapi.py` mixes them with audio and GPU tests that stay skipped. *(Claude's judgment.)* The auth tests there are moved, rewritten for headers, and deleted from the old file.

## 2. Design

### 2.1 Settings (R2)
- `get_secret_key()` in `app/config.py`: reads `SECRET_KEY` on first call, raises `RuntimeError` naming it if missing, caches it. Same shape as `get_engine()` so there's one pattern for settings.
- `lifespan` calls `get_engine()` and `get_secret_key()` first, so the app refuses to start without either (AC-2.1).
- Nothing runs at import time: `subprocess`/`openssl` removed (AC-2.3).
- `.env` gets `SECRET_KEY` (generate once: `python -c "import secrets; print(secrets.token_hex(32))"`), and loses `ADMIN_*`/`USER_*` (Q6).

### 2.2 Access tokens (R1)
- JWT, HS256, python-jose. Claims: `sub` (username), `role` (`"user"` or `"admin"`), `iat`, `exp`.
- `exp` passed as a timezone-aware `datetime` (`datetime.now(timezone.utc) + timedelta(minutes=30)`); python-jose converts it to a NumericDate when encoding (AC-1.1). FastAPI's tutorial does the same with PyJWT ([FastAPI, OAuth2 with Password and JWT](https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/)).
- Decoding uses the library's checks (no `options`), so `ExpiredSignatureError` / `JWTError` → 401 (AC-1.2, AC-1.3, AC-1.4). `"soyadmin"` simply fails to decode.
- After decoding, the dependency loads the user (or admin) from the database; missing → 401 (AC-1.6).
- No `print` of tokens, payloads or expiry (AC-4.1).

### 2.3 Refresh tokens (R1, Q8 a2)
- **Opaque random string**, not a JWT: `secrets.token_urlsafe(32)`. It can't be decoded as a JWT, so using it on a protected endpoint fails (AC-1.12), and it has no claims to leak.
- **Stored hashed with SHA-256**, not bcrypt (AC-1.11): the token is already 256 bits of randomness, so a slow hash adds nothing, and SHA-256 is deterministic, so the row can be looked up by hash. bcrypt salts every hash, so lookup would mean checking every row. *(Claude's reasoning; OWASP's password-storage advice is for low-entropy passwords: [Password Storage Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html).)*
- **Table `refresh_token`** (model `RefreshToken`):

  | Column | Type | Why |
  |---|---|---|
  | `id` | Integer PK | |
  | `token_hash` | String(64), unique, not null | lookup key |
  | `family_id` | String (UUID), indexed, not null | one per login; reuse detection revokes the whole family (AC-1.10) |
  | `user_id` | FK `users.id`, nullable, `ON DELETE CASCADE` | owner if a user |
  | `admin_id` | FK `admins.id`, nullable, `ON DELETE CASCADE` | owner if an admin |
  | `expires_at` | `DateTime(timezone=True)`, not null | login + 24 h, copied unchanged on rotation (AC-1.7) |
  | `revoked_at` | `DateTime(timezone=True)`, nullable | set on rotation, logout or reuse detection |
  | `created_at` | `DateTime(timezone=True)`, not null | debugging |

  `CHECK ((user_id IS NULL) != (admin_id IS NULL))`, the same pattern as `check_one_source` (spec 001), so every token has exactly one owner and real foreign keys.
- **Rotation (`POST /refresh`)**: find the row by hash. Unknown, expired → 401. Already revoked → **reuse**: revoke every row of its `family_id`, 401 (AC-1.10). Otherwise set `revoked_at`, insert a new row (same `family_id`, same `expires_at`), return a new pair. All in one transaction.
- **Logout (`POST /logout`)**: body has the refresh token; set `revoked_at` on its row (AC-1.5). No in-memory list; `revoked_tokens` is deleted.
- **Clean-up of old rows**: not in this spec (rows are tiny). Note for later.

### 2.4 Requests and responses (R3)
- `OAuth2PasswordBearer(tokenUrl="login")` reads `Authorization: Bearer <token>` (AC-3.1); a token in the query string is ignored, so the request gets 401 (AC-3.2) ([FastAPI, Simple OAuth2](https://fastapi.tiangolo.com/tutorial/security/simple-oauth2/)). It also gives Swagger UI its "Authorize" button.
- `/login` reads `OAuth2PasswordRequestForm` (form body, needs `python-multipart`, already pinned) (AC-3.3). A username starting with `admin_` is checked against `admins`, any other against `users` (AC-3.4, Q10).
- Login response: `{"access_token", "refresh_token", "token_type": "bearer"}`. `/refresh` returns the same shape. `/logout` and `/refresh` take the refresh token in a JSON body.
- Login failure: one `HTTPException(401, "Incorrect username or password")` for both cases (AC-1.9). Note: the unknown-user branch should still run `verify_password` against a dummy hash, or the response time tells the two cases apart (OWASP Authentication Cheat Sheet, same section as Q4).
- `/register` and the IWords endpoints lose `adminuname`/`adminpswd`; `comprueboadmin()` is deleted. `/register` rejects `admin_` names with 400 before touching the database (AC-7.4).

### 2.4b Admin prefix and salt (AC-7.4, R8)
- Migration "add admin username prefix checks": first `UPDATE admins SET username = 'admin_' || username WHERE username NOT LIKE 'admin\_%'` (renames the existing dev admin), then two CHECK constraints: `users.username NOT LIKE 'admin\_%'` and `admins.username LIKE 'admin\_%'`. The `\_` escapes `_`, which is a one-character wildcard in `LIKE` ([PostgreSQL, Pattern Matching](https://www.postgresql.org/docs/current/functions-matching.html#FUNCTIONS-LIKE)). `downgrade()` drops the constraints (the rename stays: harmless).
- The same constraints are declared in `models.py` (`__table_args__`), so `alembic check` stays clean (spec 002 AC-2.3).
- `hash_password()`: `bcrypt.gensalt()` inside the function. Old hashes keep verifying, because each bcrypt hash stores its own salt.

### 2.5 Auth dependencies (R1, R7)
```
get_db ──► get_current_principal(token, db) ──► require_user   (user endpoints)
                                           └──► require_admin  (6 admin endpoints, AC-7.1/7.2)
```
- `get_current_principal`: decode → load user or admin by `role` + `sub` → return it, or 401.
- `require_admin`: role is not admin → 403.
- Endpoints take `current = Depends(require_user)` and use `current.username`, instead of decoding the token again (spec G10).

### 2.6 Database sessions (R5)
- Rule: **`Depends(get_db)` in endpoints and dependencies; `with SessionLocal() as db:` outside a request** ([SQLAlchemy, Session Basics](https://docs.sqlalchemy.org/en/20/orm/session_basics.html#when-do-i-construct-a-session-when-do-i-commit-it-and-when-do-i-close-it); `docs/architecture.md` section 7).
- `compruebo_token`'s and `comprueboadmin`'s `next(get_db())` disappear with 2.5.
- Word detection in `/broadcast` and `/upload`: use the request's `db` (one session per request, one `commit()` after the loop) instead of one `SessionLocal()` per segment.
- IWords endpoints: delete the `db.close()` calls (`get_db` closes), then `load_iwords(db)`.
- `lifespan`: `get_engine()`, `get_secret_key()`, then `with SessionLocal() as db: load_iwords(db)`. No seeding (AC-5.2).

### 2.7 Tests (R6)
- `conftest.py`: `pg_engine` also sets `SECRET_KEY`. New `api_client` fixture: `app.dependency_overrides[get_db] = lambda: db_session`-style override yielding the test's `db_session`, so the API sees the fixture's rows and everything is rolled back ([FastAPI, Testing Dependencies with Overrides](https://fastapi.tiangolo.com/advanced/testing-dependencies/)). Cleared after the test.
- `TestClient(app)` **without** `with`, so `lifespan` doesn't run (no Whisper model load per test). AC-5.2 tests call `lifespan` directly.
- AC-5.1 uses no override (real `get_db` against `pg_engine`), then checks `pg_engine.pool.checkedout() == 0`.
- AC-2.2 ("restart"): clear the cached key, keep the same env value, verify a token issued before.

### 2.8 Whisper in `lifespan` (AC-6.2, Q12)
- `lifespan` (before `yield`): load the model, then start the worker thread with it. The model is kept on `app.state.model` instead of a module-level `MODEL` ([FastAPI, Lifespan Events](https://fastapi.tiangolo.com/advanced/events/); `app.state`: [Starlette, Applications](https://www.starlette.io/applications/#storing-state-on-the-app-instance)).
- `lifespan` (after `yield`): `transcription_queue.put(None)` (the worker already exits on `None`, `:396-397`) and `thread.join(timeout=...)`.
- Tests: `TestClient(app)` without `with` never runs `lifespan`, so no model is loaded. The audio tests in `004-ci` will use `with TestClient(app) as client:` to get it.

## 3. Design patterns

| Pattern | Where | Why it fits | Source |
|---|---|---|---|
| **Dependency Injection** (FastAPI `Depends`) | `get_db`, `get_current_principal`, `require_admin` | Endpoints declare what they need instead of building it; tests swap `get_db` with `dependency_overrides`. This replaces the copy-pasted `compruebo_token` + manual `next(get_db())` | [FastAPI, Dependencies](https://fastapi.tiangolo.com/tutorial/dependencies/), [Testing Dependencies](https://fastapi.tiangolo.com/advanced/testing-dependencies/) |
| **Service module** (light Service Layer) | `app/auth.py` | Token creation, rotation and revocation live in one module that endpoints call; `main.py` stops knowing how tokens work | [Fowler, Service Layer](https://martinfowler.com/eaaCatalog/serviceLayer.html) |
| **Unit of Work** (already provided by SQLAlchemy's `Session`) | rotation in `/refresh` | Revoke old + insert new must succeed or fail together: one session, one `commit()` | [SQLAlchemy, Session Basics](https://docs.sqlalchemy.org/en/20/orm/session_basics.html) |
| **Lazy initialisation** (like `get_engine()`) | `get_secret_key()` | Settings read on first use, not at import, so tests and missing-variable errors behave the same as for the database | `docs/architecture.md` section 7 |

**Not needed:** a Repository layer. SQLAlchemy's `Session` already plays that role here, and a wrapper per table would be code without a second implementation to justify it. No Factory or Strategy: there's only one token format per kind. *(Claude's judgment.)*

## 4. SOLID check

- **S (Single Responsibility):** `main.py` today does settings, token crypto, auth, DB sessions and endpoints. After this plan: settings in `config.py`, tokens in `auth.py`, sessions in `database.py`, endpoints in `main.py`. *Matters most here.*
- **O (Open/Closed):** a new protected endpoint needs only `Depends(require_user)` or `Depends(require_admin)`, without editing the auth code.
- **D (Dependency Inversion):** endpoints depend on the injected `db` and principal, not on `SessionLocal` or `jwt` directly; that's what makes the overrides in 2.7 possible.
- **L, I:** not relevant for this feature (no class hierarchies, no large interfaces).

## 5. Order of work (becomes `tasks.md`)

Owner follows CLAUDE.md section 1: **M** = Marco implements (Claude mentors), **C** = Claude does it, Marco reviews.

| # | Task | Criteria | Owner |
|---|---|---|---|
| 0 | New salt per hash in `hash_password()` | AC-8.1 | C (one line) |
| 1 | `get_secret_key()` + `SECRET_KEY` in `.env`, compose and `pg_engine`; remove `openssl` | AC-2.1, AC-2.3 | C (same pattern as `get_engine`) |
| 2 | `api_client` fixture with `dependency_overrides`; `tests/test_auth.py` skeleton | AC-6.1 | M (test DB setup) |
| 3 | `lifespan`: no seeding, `with SessionLocal()`; delete `ADMIN_*`/`USER_*`; Whisper model + worker thread moved in, stopped on shutdown | AC-5.2, AC-6.2 | C |
| 3b | Migration "add admin username prefix checks" + constraints in `models.py` + spec 001 update | AC-7.4 (database half) | M (migration), C (spec 001) |
| 4 | `app/create_admin.py` (requires the `admin_` prefix) | AC-7.3 | M |
| 5 | Access token: `create_access_token`, decode without `verify_exp: False`, remove `soyadmin` and prints | AC-1.1 (access part), 1.2-1.4, 1.6, 2.2, 4.1 | M |
| 6 | `OAuth2PasswordBearer` + `get_current_principal`/`require_user` on every user endpoint; form login with one 401 | AC-3.1-3.3, 1.9 | M |
| 7 | Session clean-up: word detection on the request `db`, IWords `close()` bugs | AC-5.1 | C |
| 8 | `RefreshToken` model + migration "add refresh_token table" (reviewed by hand) + update spec 001 | AC-1.11 (storage) | M (model), C (spec 001 update) |
| 9 | Login returns a refresh token; `/refresh` with rotation and reuse detection | AC-1.1, 1.7, 1.8, 1.10-1.12 | M |
| 10 | `/logout` revokes the refresh token; delete `revoked_tokens` | AC-1.5 | M |
| 11 | `/login` routes `admin_` names to `admins`; `require_admin` on the six endpoints; `/register` rejects `admin_`; remove `comprueboadmin` | AC-3.4, 7.1, 7.2, 7.4 (API half) | M |
| 12 | Close: traceability table filled, `docs/architecture.md`, cheat sheet, move/delete old tests from `test_fastapi.py` | all | C |

Why this order: settings and the test client first, because every later test needs them; access tokens before refresh tokens, because refresh returns an access token; admin last, because it reuses everything before it.

## 6. Open points for Marco

- **P1. Shared bcrypt salt.** `app/security.py` called `bcrypt.gensalt()` once at import ([bcrypt on PyPI, usage](https://pypi.org/project/bcrypt/): a new salt per hash). **Answered 2026-12-01:** fix it here → spec R8, G13, task 0.
- **P2. Admin login.** **Answered 2026-12-01 (Marco):** one `/login`; admin usernames start with `admin_` → spec Q10, AC-7.4, section 2.4b, tasks 3b and 11.
- **P3. Whisper model load.** **Answered 2026-12-01:** move it into `lifespan` here → spec AC-6.2, G15, section 2.8, task 3.
