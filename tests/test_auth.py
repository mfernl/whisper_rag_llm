import importlib
import io
import subprocess
import sys

import hashlib

import bcrypt
import pytest

import time
import wave
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from jose import jwt

from app import config
from app.auth import create_access_token, decode_access_token
from app.models import RefreshToken
from app.security import hash_password, verify_password


@pytest.fixture
def no_cached_key(monkeypatch):
    """Supports spec 003 R2: forget any key cached by get_secret_key(), so each test
    reads SECRET_KEY again (monkeypatch puts the old value back afterwards)."""
    monkeypatch.setattr(config, "_secret_key", None)


@pytest.fixture
def signing_key(monkeypatch, no_cached_key):
    """Supports spec 003 R1: a known SECRET_KEY for tests that create and decode tokens
    without the database, so they don't depend on which key another test cached."""
    key = "t" * 64
    monkeypatch.setenv("SECRET_KEY", key)
    return key


def make_token(key, **claims):
    """Builds a token by hand, signed with key, with exactly the given claims: lets a test
    create tokens the app would never issue (expired, signed with another key)."""
    return jwt.encode(claims, key, algorithm="HS256")


THIRTY_MINUTES = 30 * 60


def login(api_client, username="articuno", password="12345"):
    """Supports spec 003 AC-3.3: logs in the way OAuth2PasswordRequestForm expects, with the
    credentials as a form body (data=), never as query parameters (params=)."""
    return api_client.post("/login", data={"username": username, "password": password})

def refresh(api_client, token):
    """Supports spec 003 AC-1.7: sends a refresh token to /refresh in a JSON body
    (plan section 2.4), the way a client renews its access token."""
    return api_client.post("/refresh", json={"refresh_token": token})


def sha256(token):
    """Supports spec 003 AC-1.11: the hash the app is expected to store for a refresh token."""
    return hashlib.sha256(token.encode()).hexdigest()


def stored_row(db_session, token):
    """Supports spec 003 AC-1.7-AC-1.11: the refresh_token row of a raw token, looked up the
    way the app does it (by hash), or None."""
    return db_session.query(RefreshToken).filter_by(token_hash=sha256(token)).first()

def bearer(token):
    """Supports spec 003 AC-3.1: the Authorization header of RFC 6750 section 2.1."""
    return {"Authorization": f"Bearer {token}"}


# An endpoint any logged-in user may call (require_user), for tests that need a 200 from a
# normal user's token. /appstatus can't be used since T13: it is admin only (R7).
USER_ENDPOINT = "/crearRTsession"


@pytest.fixture
def rt_sessions_isolated(monkeypatch):
    """Supports spec 003 AC-3.1: USER_ENDPOINT creates a real-time session in the global
    sesiones dict; the test gets an empty dict, and monkeypatch puts the real one back."""
    import app.main as main
    monkeypatch.setattr(main, "sesiones", {})


class TestSecretKey:

    def test_missing_secret_key(self, monkeypatch, no_cached_key):
        """Spec 003 AC-2.1: without SECRET_KEY, get_secret_key() raises a RuntimeError
        that names the variable, so the app (which calls it in lifespan) refuses to start."""
        monkeypatch.delenv("SECRET_KEY", raising=False)

        with pytest.raises(RuntimeError, match="SECRET_KEY"):
            config.get_secret_key()

    def test_short_secret_key(self, monkeypatch, no_cached_key):
        """Spec 003 AC-2.1: a SECRET_KEY shorter than 32 characters is refused too:
        HS256 needs a key at least as long as its 256-bit hash (RFC 7518 section 3.2)."""
        monkeypatch.setenv("SECRET_KEY", "tooshort")

        with pytest.raises(RuntimeError, match="SECRET_KEY"):
            config.get_secret_key()

    def test_secret_key_from_env(self, monkeypatch, no_cached_key):
        """Spec 003 AC-2.1 / AC-2.2: the key is the SECRET_KEY value, and the same value
        is returned on later calls (read once, then cached)."""
        monkeypatch.setenv("SECRET_KEY", "k" * 64)
        assert config.get_secret_key() == "k" * 64

        monkeypatch.setenv("SECRET_KEY", "x" * 64)     # changed after the first read
        assert config.get_secret_key() == "k" * 64

    def test_import_runs_no_commands(self, monkeypatch):
        """Spec 003 AC-2.3: importing app.main runs no external command (no openssl),
        so it works where openssl isn't installed. subprocess.run is replaced by a
        function that fails, and app.main is imported again from scratch."""
        def fail(*args, **kwargs):
            raise AssertionError(f"app.main ran a command at import: {args}")

        monkeypatch.setattr(subprocess, "run", fail)
        import app as app_package
        monkeypatch.delitem(sys.modules, "app.main", raising=False)   # put back afterwards
        # Importing again also points the package attribute app.main at the new copy;
        # record it so monkeypatch puts the original back, or a later "import app.main"
        # gets a copy the FastAPI app doesn't use.
        monkeypatch.setattr(app_package, "main", app_package.main)

        importlib.import_module("app.main")


class TestPasswordHashing:

    def test_same_password_diff_hash(self):
        """Spec 003 AC-8.1: hashing the same password twice gives two different hashes
        (a new salt each time), and both verify against the password; a wrong password doesn't."""
        psswd = "testpsswd"
        p1 = hash_password(psswd)
        p2 = hash_password(psswd)

        assert p1 != p2
        assert verify_password(psswd, p1)
        assert verify_password(psswd, p2)
        assert not verify_password("wrongpsswd", p1)

    def test_old_hash_still_verifies(self):
        """Spec 003 AC-8.1: a hash made the old way (one salt created up front and reused)
        still verifies, because every bcrypt hash stores its own salt. Existing users keep
        their passwords after the fix."""
        psswd = "testpsswd"
        shared_salt = bcrypt.gensalt()
        old_hash = bcrypt.hashpw(psswd.encode("utf-8"), shared_salt).decode("utf-8")

        assert old_hash.startswith(shared_salt.decode("utf-8"))   # the salt is inside the hash
        assert verify_password(psswd, old_hash)


class TestApiClient:

    def test_api_sees_fixture_user(self, user, api_client):
        """Spec 003 AC-6.1: the API runs on the test database. The user fixture creates
        "articuno" inside the test's transaction, and /login finds it (without the
        get_db override, the app looks in another database and the login fails).
        Only the status code is checked: the response body changes again in T11."""
        response = login(api_client)

        assert response.status_code == 200

class TestAccessTokens:

    def test_access_token_exp_is_numeric_30_min(self, user, api_client):
        """
        Spec 003 AC-1.1: /login returns an access token with exactly the claims sub, iat and
        exp (no role, Q13); exp is a NumericDate (an int) 30 minutes after the login.
        """
        before = time.time()
        response = login(api_client)
        after = time.time()

        assert response.status_code == 200
        token = response.json()["access_token"]
        claims = jwt.decode(token, config.get_secret_key(), algorithms=["HS256"])

        assert set(claims) == {"sub", "iat", "exp"}
        assert claims["sub"] == "articuno"
        assert isinstance(claims["exp"], int)
        # NumericDate drops the fraction of a second, so exp can be up to 1 s below before + 30 min.
        assert before + THIRTY_MINUTES - 1 <= claims["exp"] <= after + THIRTY_MINUTES

    def test_valid_token_decodes(self, signing_key):
        """
        Spec 003 AC-1.2, AC-1.3 (control case): a token just created by create_access_token
        decodes, and its sub is the username. Without this test, a decode_access_token that
        rejects every token would pass all the rejection tests below.
        """
        claims = decode_access_token(create_access_token("articuno"))

        assert claims["sub"] == "articuno"

    def test_expired_token_rejected(self, signing_key):
        """
        Spec 003 AC-1.2: a token whose exp is in the past is rejected with 401. The token is
        built by hand with exp 30 minutes ago, so the test doesn't have to wait.
        """
        now = int(time.time())
        token = make_token(signing_key, sub="articuno", iat=now - 2 * THIRTY_MINUTES, exp=now - THIRTY_MINUTES)

        with pytest.raises(HTTPException) as excinfo:
            decode_access_token(token)
        assert excinfo.value.status_code == 401

    def test_wrong_signature_rejected(self, signing_key):
        """
        Spec 003 AC-1.3: a token with valid claims but signed with another key is rejected
        with 401 (someone who doesn't know SECRET_KEY can't make a token the app accepts).
        """
        now = int(time.time())
        token = make_token("w" * 64, sub="articuno", iat=now, exp=now + THIRTY_MINUTES)

        with pytest.raises(HTTPException) as excinfo:
            decode_access_token(token)
        assert excinfo.value.status_code == 401

    @pytest.mark.parametrize("token", ["not-a-jwt", "a.b.c", ""])
    def test_not_a_jwt_rejected(self, signing_key, token):
        """
        Spec 003 AC-1.3: a value that is not a JWT at all is rejected with 401, not a 500.
        """
        with pytest.raises(HTTPException) as excinfo:
            decode_access_token(token)
        assert excinfo.value.status_code == 401

    def test_soyadmin_rejected(self, api_client):
        """
        Spec 003 AC-1.4: the string "soyadmin" sent as the token to a protected endpoint is
        rejected with 401. Checked through an endpoint, not decode_access_token(), because the
        bypass used to live in the endpoint's token check: a decode-only test would miss it.
        """
        response = api_client.get("/crearRTsession", headers=bearer("soyadmin"))

        assert response.status_code == 401

    def test_token_for_unknown_user_rejected(self, api_client):
        """
        Spec 003 AC-1.6: a correctly signed, unexpired token whose user doesn't exist in the
        database is rejected with 401 by a protected endpoint.
        """
        token = create_access_token("ghost")   # signed with the app's key; no user "ghost"

        response = api_client.get("/crearRTsession", headers=bearer(token))

        assert response.status_code == 401

    def test_token_for_existing_user_accepted(self, user, api_client):
        """
        Spec 003 AC-1.6 (control case): a valid token for a user that exists is accepted by a
        protected endpoint. Without it, an endpoint that refuses every token would pass the
        test above. It works because the endpoint gets its session from Depends(get_db),
        which api_client replaces with the test's session, where the user fixture lives.
        """
        from app.main import sesiones   # /crearRTsession keeps its sessions in this dict

        token = create_access_token(user.username)

        response = api_client.get("/crearRTsession", headers=bearer(token))

        assert response.status_code == 200
        sesiones.pop(response.json()["session_id"])   # don't leave the session for other tests

    def test_token_survives_restart(self, signing_key, monkeypatch):
        """
        Spec 003 AC-2.2: a token issued before a restart is accepted after it, if SECRET_KEY
        is the same. The "restart" is simulated by forgetting the cached key, so the next
        call reads SECRET_KEY from the environment again, as a new process would.
        """
        token = create_access_token("articuno")

        monkeypatch.setattr(config, "_secret_key", None)   # restart: cache empty, same env value

        assert decode_access_token(token)["sub"] == "articuno"

    def test_no_token_or_payload_printed(self, user, api_client, capsys, rt_sessions_isolated):
        """
        Spec 003 AC-4.1: logging in and calling a protected endpoint writes neither the token
        nor its payload to stdout. capsys captures everything printed during the test.
        """
        token = login(api_client).json()["access_token"]
        assert api_client.get(USER_ENDPOINT, headers=bearer(token)).status_code == 200

        printed = capsys.readouterr().out
        assert token not in printed
        assert "articuno" not in printed   # the payload's sub; also covers the password-free login


class TestBearerHeader:

    def test_header_token_accepted(self, user, api_client, rt_sessions_isolated):
        """
        Spec 003 AC-3.1: a protected endpoint accepts the token from the
        "Authorization: Bearer <token>" header. Control case for the rejections below.
        """
        token = create_access_token(user.username)

        response = api_client.get(USER_ENDPOINT, headers=bearer(token))

        assert response.status_code == 200

    def test_query_token_rejected(self, user, api_client):
        """
        Spec 003 AC-3.2: the same valid token sent only as a query parameter is rejected with
        401. The endpoint no longer reads the query string, so for it the request carries no
        token at all.
        """
        token = create_access_token(user.username)

        response = api_client.get("/appstatus", params={"access_token": token})

        assert response.status_code == 401

    @pytest.mark.parametrize("headers", [{}, {"Authorization": "Token abc"}, {"Authorization": "Bearer"}],
                             ids=["no-header", "wrong-scheme", "no-token"])
    def test_missing_or_malformed_header_rejected(self, api_client, headers):
        """
        Spec 003 AC-3.1: without a well-formed "Bearer <token>" header the request is rejected
        with 401 (not 403 or 422), and the 401 carries "WWW-Authenticate: Bearer", as RFC 6750
        section 3 asks.
        """
        response = api_client.get("/appstatus", headers=headers)

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    def test_expired_token_rejected_by_endpoint(self, api_client):
        """
        Spec 003 AC-1.2 (through the API; moved from test_fastapi.py test_expired_token): an
        expired token in the header is rejected with 401 by a protected endpoint. The token is
        signed with the app's key, so the expiry is the only thing wrong with it.
        """
        now = int(time.time())
        token = make_token(config.get_secret_key(), sub="articuno",
                           iat=now - 2 * THIRTY_MINUTES, exp=now - THIRTY_MINUTES)

        response = api_client.get("/appstatus", headers=bearer(token))

        assert response.status_code == 401


class TestLogin:

    def test_login_form_body(self, user, api_client):
        """
        Spec 003 AC-3.3: /login reads the credentials from a form body and answers with
        {"access_token": ..., "token_type": "bearer"}, the shape OAuth2 clients such as
        Swagger's "Authorize" button expect (RFC 6749 section 5.1). The token names the user.
        """
        response = login(api_client)

        assert response.status_code == 200
        body = response.json()
        assert body["token_type"] == "bearer"
        assert decode_access_token(body["access_token"])["sub"] == "articuno"

    def test_swagger_logs_in_at_login(self, api_client):
        """
        Spec 003 AC-3.3: the OpenAPI schema tells Swagger's "Authorize" button to post to the
        absolute path /login. A relative "login" was resolved from the page /docs/ to
        /docs/login, which answers 405.
        """
        schema = api_client.get("/openapi.json").json()

        flow = schema["components"]["securitySchemes"]["OAuth2PasswordBearer"]["flows"]["password"]
        assert flow["tokenUrl"] == "/login"

    def test_login_query_params_rejected(self, user, api_client):
        """
        Spec 003 AC-3.3: correct credentials sent as query parameters are not read. The form
        fields are missing, so FastAPI answers 422 before the endpoint runs.
        """
        response = api_client.post("/login", params={"username": "articuno", "password": "12345"})

        assert response.status_code == 422

    @pytest.mark.parametrize("username, password", [("articuno", ""), ("", "12345")],
                             ids=["no-password", "no-username"])
    def test_login_empty_field_rejected(self, user, api_client, username, password):
        """
        Spec 003 AC-3.3 (rewrites test_login_no_username and test_login_no_password): an empty
        form field counts as missing for FastAPI, so the request is refused with 422 and never
        reaches the password check.
        """
        response = login(api_client, username, password)

        assert response.status_code == 422

    def test_login_failures_look_the_same(self, user, api_client):
        """
        Spec 003 AC-1.9 (rewrites test_login_wrong_username and test_login_wrong_password): an
        unknown user and a wrong password get the same 401 and the same body, so a caller
        can't tell which usernames exist (OWASP Authentication Cheat Sheet).
        """
        unknown_user = login(api_client, "moltres", "12345")
        wrong_password = login(api_client, "articuno", "125")

        assert unknown_user.status_code == wrong_password.status_code == 401
        assert unknown_user.json() == wrong_password.json() == {"detail": "Incorrect username or password"}

    def test_unknown_user_still_checks_a_password(self, api_client, monkeypatch):
        """
        Spec 003 AC-1.9 (plan section 2.4): for an unknown user, /login still runs
        verify_password once, against a dummy hash, so the answer takes about as long as for
        a wrong password and the timing doesn't reveal which usernames exist. verify_password
        is replaced by a spy that counts its calls; it patches the name app.main uses, so
        change the target if the login logic moves to another module.
        """
        import app.main

        calls = []

        def spy(password, hashed):
            calls.append(password)
            return False

        monkeypatch.setattr(app.main, "verify_password", spy)

        response = login(api_client, "moltres", "12345")

        assert response.status_code == 401
        assert calls == ["12345"]


class TestRefreshTokens:

    def test_login_returns_refresh_token(self, user, api_client, db_session):
        """
        Spec 003 AC-1.1 (refresh half): /login returns access_token, refresh_token and
        token_type "bearer", and the refresh token's row expires 24 hours after the login.
        """
        before = datetime.now(timezone.utc)
        response = login(api_client)
        after = datetime.now(timezone.utc)

        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"access_token", "token_type", "refresh_token"}
        assert body["token_type"] == "bearer"

        row = stored_row(db_session, body["refresh_token"])
        assert row is not None
        assert row.user_id == user.id
        assert row.revoked_at is None
        assert before + timedelta(hours=24) <= row.expires_at <= after + timedelta(hours=24)

    def test_only_hash_is_stored(self, user, api_client, db_session):
        """
        Spec 003 AC-1.11: the database stores the SHA-256 hash of the refresh token,
        never the token itself, so a leaked table holds no usable tokens.
        """
        token = login(api_client).json()["refresh_token"]

        assert db_session.query(RefreshToken).filter_by(token_hash=token).count() == 0
        assert stored_row(db_session, token) is not None

    def test_refresh_rotates(self, user, api_client, db_session, rt_sessions_isolated):
        """
        Spec 003 AC-1.7: /refresh returns a new access token that works and a new refresh
        token with the same expiry as the old one (same login, same family); the old refresh
        token is revoked, so using it again is refused.
        """
        old = login(api_client).json()["refresh_token"]
        old_row = stored_row(db_session, old)

        response = refresh(api_client, old)

        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"access_token", "refresh_token", "token_type"}
        assert api_client.get(USER_ENDPOINT, headers=bearer(body["access_token"])).status_code == 200

        new_row = stored_row(db_session, body["refresh_token"])
        assert body["refresh_token"] != old
        assert new_row.expires_at == old_row.expires_at
        assert new_row.family_id == old_row.family_id
        assert old_row.revoked_at is not None
        assert new_row.revoked_at is None

    @pytest.mark.parametrize("case", ["expired", "revoked", "unknown"])
    def test_bad_refresh_token_rejected(self, case, user, api_client, db_session):
        """
        Spec 003 AC-1.8: an expired, revoked or unknown refresh token gets 401 from /refresh,
        so the user has to log in again.
        """
        token = login(api_client).json()["refresh_token"]
        row = stored_row(db_session, token)
        if case == "expired":
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        elif case == "revoked":
            row.revoked_at = datetime.now(timezone.utc)
        else:
            token = "made-up-token"
        db_session.commit()

        response = refresh(api_client, token)

        assert response.status_code == 401

    def test_reuse_revokes_family(self, user, api_client, db_session):
        """
        Spec 003 AC-1.10: reusing a refresh token that was already rotated gets 401 and
        revokes every token of the same login, so the token issued by the rotation stops
        working too (RFC 9700 section 4.14.2).
        """
        first = login(api_client).json()["refresh_token"]
        second = refresh(api_client, first).json()["refresh_token"]

        assert refresh(api_client, first).status_code == 401     # reuse
        assert stored_row(db_session, second).revoked_at is not None
        assert refresh(api_client, second).status_code == 401

    def test_reuse_keeps_other_logins(self, user, api_client, db_session):
        """
        Spec 003 AC-1.10: reuse detection revokes only the family of the reused token; a
        second login of the same user (another device) keeps its refresh token.
        """
        first = login(api_client).json()["refresh_token"]
        other_device = login(api_client).json()["refresh_token"]
        refresh(api_client, first)

        refresh(api_client, first)     # reuse

        assert stored_row(db_session, other_device).revoked_at is None
        assert refresh(api_client, other_device).status_code == 200

    def test_refresh_token_on_endpoint_rejected(self, user, api_client):
        """
        Spec 003 AC-1.12: a refresh token sent as a Bearer token to a protected endpoint gets
        401: it is an opaque string, not a JWT, so it can't pass as an access token.
        """
        token = login(api_client).json()["refresh_token"]

        response = api_client.get("/appstatus", headers=bearer(token))

        assert response.status_code == 401

    def test_access_token_on_refresh_rejected(self, user, api_client):
        """
        Spec 003 AC-1.12: an access token sent to /refresh gets 401: its hash matches no
        stored refresh token.
        """
        token = login(api_client).json()["access_token"]

        response = refresh(api_client, token)

        assert response.status_code == 401


def logout(api_client, refresh_token, access_token=None):
    """Supports spec 003 AC-1.5: calls /logout with the refresh token in a JSON body, like
    /refresh, and the access token in the Authorization header: /logout needs both, so only
    a logged-in user can end a session (require_user)."""
    headers = bearer(access_token) if access_token else {}
    return api_client.post("/logout", json={"refresh_token": refresh_token}, headers=headers)


def login_tokens(api_client, username="articuno", password="12345"):
    """Supports spec 003 AC-1.5: logs in and returns (access_token, refresh_token)."""
    response = login(api_client, username, password)
    assert response.status_code == 200
    body = response.json()
    return body["access_token"], body["refresh_token"]


class TestLogout:

    def test_logout_revokes_refresh_token(self, user, api_client, db_session):
        """
        Spec 003 AC-1.5: /logout marks the refresh token as revoked in the database, so
        /refresh refuses it afterwards. Being a database row, the revocation also survives
        a restart (the old in-memory list didn't), so no separate restart test is needed.
        """
        access, ref = login_tokens(api_client)

        response = logout(api_client, ref, access)

        assert response.status_code == 200
        assert response.json() == {"message": "logout completed"}
        assert stored_row(db_session, ref).revoked_at is not None
        assert refresh(api_client, ref).status_code == 401

    def test_access_token_still_works_after_logout(self, user, api_client, rt_sessions_isolated):
        """
        Spec 003 AC-1.5: logout doesn't revoke the access token; it keeps working until its
        exp (at most 30 minutes). Accepted risk, tested so nobody changes it by accident.
        """
        access, ref = login_tokens(api_client)
        logout(api_client, ref, access)

        response = api_client.get(USER_ENDPOINT, headers=bearer(access))

        assert response.status_code == 200

    def test_logout_unknown_refresh_token(self, user, api_client):
        """
        Spec 003 AC-1.5: a refresh token that doesn't exist gets 401 from /logout.
        """
        access, _ = login_tokens(api_client)

        response = logout(api_client, "made-up-token", access)

        assert response.status_code == 401

    def test_logout_already_revoked_revokes_family(self, user, api_client, db_session):
        """
        Spec 003 AC-1.5, AC-1.10: logging out with a refresh token that is already revoked
        (here, by a rotation, as when a thief refreshed first) counts as reuse: the whole
        family is revoked, so the token the rotation issued stops working too. The client
        still gets 200 (its session is gone), and the old row keeps its first revoked_at.
        """
        access, old = login_tokens(api_client)
        new = refresh(api_client, old).json()["refresh_token"]   # the thief's token
        first_revocation = stored_row(db_session, old).revoked_at

        response = logout(api_client, old, access)

        assert response.status_code == 200
        assert stored_row(db_session, old).revoked_at == first_revocation
        assert stored_row(db_session, new).revoked_at is not None
        assert refresh(api_client, new).status_code == 401

    def test_logout_expired_refresh_token(self, user, api_client, db_session):
        """
        Spec 003 AC-1.5: logging out with an expired refresh token answers 200: the client
        wants that session ended, and it already is. /refresh keeps refusing the token.
        """
        access, ref = login_tokens(api_client)
        stored_row(db_session, ref).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db_session.commit()

        response = logout(api_client, ref, access)

        assert response.status_code == 200
        assert refresh(api_client, ref).status_code == 401

    def test_logout_needs_access_token(self, user, api_client, db_session):
        """
        Spec 003 AC-1.5: /logout without an access token gets 401 and the refresh token
        stays valid.
        """
        _, ref = login_tokens(api_client)

        response = logout(api_client, ref)

        assert response.status_code == 401
        assert stored_row(db_session, ref).revoked_at is None

    def test_logout_other_users_token_rejected(self, user, other_user, api_client, db_session):
        """
        Spec 003 AC-1.5: a user can't revoke another user's refresh token: the answer is the
        same 401 as for an unknown token, so it doesn't reveal that the token exists, and
        the token stays valid.
        """
        _, articuno_ref = login_tokens(api_client)
        zapdos_access, _ = login_tokens(api_client, "zapdos", "54321")

        response = logout(api_client, articuno_ref, zapdos_access)

        assert response.status_code == 401
        assert stored_row(db_session, articuno_ref).revoked_at is None


@pytest.fixture
def admin(db_session):
    """Supports spec 003 AC-3.4, AC-7.1, AC-7.2: an admin, "lugia", stored as the
    create-admin script stores one (a users row with is_admin true, ADR 0004)."""
    from app.models import User

    lugia = User(username="lugia", password=hash_password("admin123"), is_admin=True)
    db_session.add(lugia)
    db_session.commit()
    return lugia


def admin_request(api_client, endpoint, headers):
    """Supports spec 003 AC-7.1, AC-7.2: calls one of the six admin endpoints with a request
    it accepts once the caller is allowed in, so a 200 means "allowed" and nothing else."""
    csv_hola = {"uploaded_file": ("words.csv", b"hola", "text/csv")}
    requests = {
        "/register": lambda: api_client.post(
            "/register", json={"username": "hooh", "password": "secret1"}, headers=headers),
        "/addIWordsCsv": lambda: api_client.post(
            "/addIWordsCsv", files=csv_hola, headers=headers),
        "/deleteIWordsCsv": lambda: api_client.post(
            "/deleteIWordsCsv", params={"deleteAll": 0}, files=csv_hola, headers=headers),
        "/appstatus": lambda: api_client.get("/appstatus", headers=headers),
        "/hoststatus": lambda: api_client.get("/hoststatus", headers=headers),
        "/appstatistics": lambda: api_client.get("/appstatistics", headers=headers),
    }
    return requests[endpoint]()


ADMIN_ENDPOINTS = ["/register", "/addIWordsCsv", "/deleteIWordsCsv",
                   "/appstatus", "/hoststatus", "/appstatistics"]


@pytest.fixture
def iwords_cache_restored(monkeypatch):
    """Supports spec 003 AC-7.2: the IWords endpoints reload the global IWORDS_CACHE from the
    test's database; monkeypatch puts the old list back afterwards, so no other test sees it."""
    import app.main as main
    monkeypatch.setattr(main, "IWORDS_CACHE", list(main.IWORDS_CACHE))


class TestAdminEndpoints:

    def test_admin_logs_in_through_login(self, admin, api_client, db_session):
        """
        Spec 003 AC-3.4, AC-1.1 (admin half): an admin logs in through /login like any user
        and gets an access token with only sub, iat and exp (no role claim, Q13) and a
        refresh token stored for the admin.
        """
        response = login(api_client, "lugia", "admin123")

        assert response.status_code == 200
        body = response.json()
        claims = jwt.decode(body["access_token"], config.get_secret_key(), algorithms=["HS256"])
        assert set(claims) == {"sub", "iat", "exp"}
        assert claims["sub"] == "lugia"
        assert stored_row(db_session, body["refresh_token"]).user_id == admin.id

    @pytest.mark.parametrize("endpoint", ADMIN_ENDPOINTS)
    def test_admin_endpoint_without_token(self, endpoint, api_client):
        """
        Spec 003 AC-7.1: an admin endpoint called without a token gets 401.
        """
        response = admin_request(api_client, endpoint, headers={})

        assert response.status_code == 401

    @pytest.mark.parametrize("endpoint", ADMIN_ENDPOINTS)
    def test_admin_endpoint_with_user_token(self, endpoint, user, api_client):
        """
        Spec 003 AC-7.1: an admin endpoint called with a valid token of a user who is not an
        admin gets 403 (/hoststatus too: the check runs before it touches the GPU).
        """
        access, _ = login_tokens(api_client)

        response = admin_request(api_client, endpoint, headers=bearer(access))

        assert response.status_code == 403

    @pytest.mark.parametrize("endpoint", [e for e in ADMIN_ENDPOINTS if e != "/hoststatus"])
    def test_admin_endpoint_with_admin_token(self, endpoint, admin, iword_hola, api_client,
                                             iwords_cache_restored):
        """
        Spec 003 AC-7.2, AC-3.4: an admin endpoint called with an admin's access token in the
        Authorization header lets the request through. /hoststatus is left out: it reads
        the GPU, which CI doesn't have (spec 004).
        """
        access, _ = login_tokens(api_client, "lugia", "admin123")

        response = admin_request(api_client, endpoint, headers=bearer(access))

        assert response.status_code == 200

    def test_admin_flag_removed_takes_effect(self, admin, api_client, db_session):
        """
        Spec 003 AC-7.1, plan section 2.5: require_admin reads is_admin from the database on
        every request, so an admin whose flag is removed gets 403 with the token issued
        before, without waiting for it to expire.
        """
        access, _ = login_tokens(api_client, "lugia", "admin123")
        admin.is_admin = False
        db_session.commit()

        response = api_client.get("/appstatistics", headers=bearer(access))

        assert response.status_code == 403

    def test_register_ignores_is_admin(self, admin, api_client, db_session):
        """
        Spec 003 AC-7.4: /register with an extra is_admin=true in the body stores a normal
        user (no mass assignment, ADR 0004); only the create-admin script makes admins.
        """
        from app.models import User
        access, _ = login_tokens(api_client, "lugia", "admin123")

        response = api_client.post("/register", headers=bearer(access),
                                   json={"username": "hooh", "password": "secret1", "is_admin": True})

        assert response.status_code == 200
        assert db_session.query(User).filter_by(username="hooh").one().is_admin is False

    def test_register_credentials_not_in_query(self, admin, api_client):
        """
        Spec 003 AC-3.4, constitution section 5 (Credentials): /register reads the new
        user's username and password from the JSON body; sent as query parameters they are
        refused with 422 and no user is created.
        """
        access, _ = login_tokens(api_client, "lugia", "admin123")

        response = api_client.post("/register", headers=bearer(access),
                                   params={"name": "hooh", "password": "secret1"})

        assert response.status_code == 422


@pytest.fixture
def other_user(db_session):
    """Supports spec 003 AC-3.5: a second user, "zapdos", to try someone else's session."""
    from app.models import User

    zapdos = User(username="zapdos", password=hash_password("54321"))
    db_session.add(zapdos)
    db_session.commit()
    return zapdos


@pytest.fixture
def rt_session_id(user, api_client):
    """Supports spec 003 AC-3.5: a real-time session created through the API by "articuno".
    Removed from the in-memory dict afterwards, in case the test didn't close it."""
    from app.main import sesiones

    response = api_client.get("/crearRTsession", headers=bearer(create_access_token(user.username)))
    assert response.status_code == 200
    session_id = response.json()["session_id"]
    yield session_id
    sesiones.pop(session_id, None)


def fake_wav():
    """Supports spec 003 AC-3.5: /broadcast needs a file; the owner check runs before the
    file is read, so its content doesn't matter."""
    return {"uploaded_file": ("chunk.wav", b"not really audio", "audio/wav")}


class TestSessionOwner:

    def test_owner_closes_own_session(self, user, api_client, rt_session_id):
        """
        Spec 003 AC-3.5 (control case): the user who created a real-time session can close it.
        """
        response = api_client.get("/cerrarRTsession", params={"RTsession_id": rt_session_id},
                                  headers=bearer(create_access_token(user.username)))

        assert response.status_code == 200
        assert response.json()["session_id"] == rt_session_id

    def test_other_user_cannot_close_session(self, other_user, api_client, rt_session_id):
        """
        Spec 003 AC-3.5: another logged-in user can't close the session: 403 (authenticated,
        but not allowed, RFC 9110 section 15.5.4), and the session is still there.
        """
        from app.main import sesiones

        response = api_client.get("/cerrarRTsession", params={"RTsession_id": rt_session_id},
                                  headers=bearer(create_access_token(other_user.username)))

        assert response.status_code == 403
        assert rt_session_id in sesiones

    def test_other_user_cannot_broadcast(self, other_user, api_client, rt_session_id):
        """
        Spec 003 AC-3.5: another logged-in user can't send audio to the session: 403.
        """
        response = api_client.put("/broadcast",
                                  params={"RTsession_id": rt_session_id, "iWordDetection": False},
                                  files=fake_wav(),
                                  headers=bearer(create_access_token(other_user.username)))

        assert response.status_code == 403

    @pytest.mark.parametrize("method, path", [("get", "/cerrarRTsession"), ("put", "/broadcast")])
    def test_unknown_session_not_found(self, user, api_client, method, path):
        """
        Spec 003 AC-3.5: a session id that doesn't exist gets 404, not a 500 from a KeyError.
        """
        response = api_client.request(method, path,
                                      params={"RTsession_id": "0#nobody", "iWordDetection": False},
                                      files=fake_wav() if method == "put" else None,
                                      headers=bearer(create_access_token(user.username)))

        assert response.status_code == 404


def real_wav():
    """Supports spec 003 AC-5.1: /upload and /broadcast decode the file before transcribing,
    so word-detection tests need a real WAV: 0.1 s of silence, 16 kHz mono, 16-bit."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)
    return {"uploaded_file": ("audio.wav", buffer.getvalue(), "audio/wav")}


@pytest.fixture
def transcribes_hola(monkeypatch):
    """Supports spec 003 AC-5.1: Whisper is replaced by a function that always "hears"
    "Hola mundo", and the IWords cache holds "hola", so word detection always finds it."""
    import app.main as main

    async def fake_transcription(nombre, input_dir):
        return [{"text": "Hola mundo"}]

    monkeypatch.setattr(main, "generar_transcripcion", fake_transcription)
    monkeypatch.setattr(main, "IWORDS_CACHE", ["hola"])


@pytest.fixture
def iword_hola(db_session, user):
    """Supports spec 003 AC-5.1: the IWord "hola" in the test's session. lastDetectedBy is
    given because its default (0) breaks the foreign key to users (bug owned by spec 005)."""
    from app.models import IWord

    word = IWord(word="hola", lastDetectedBy=user.username)
    db_session.add(word)
    db_session.commit()
    return word


@pytest.fixture
def committed_rows(pg_engine):
    """Supports spec 003 AC-5.1: a user "moltres" and the IWord "hola", COMMITTED, so the
    real get_db (a new session on its own connection) can see them. db_session can't be
    used: its rows are never committed. Everything is deleted afterwards."""
    from app.database import SessionLocal
    from app.models import IWord, User, WordDetectionLog

    with SessionLocal() as db:
        db.add(User(username="moltres", password=hash_password("12345")))
        db.add(IWord(word="hola", lastDetectedBy="moltres"))
        db.commit()
    try:
        yield "moltres"
    finally:
        with SessionLocal() as db:
            db.query(WordDetectionLog).filter_by(detectedBy="moltres").delete()
            db.query(IWord).filter_by(word="hola").delete()
            db.query(User).filter_by(username="moltres").delete()
            db.commit()


class TestDbSessions:

    def test_upload_detection_uses_request_session(self, user, iword_hola, api_client,
                                                   db_session, transcribes_hola):
        """
        Spec 003 AC-5.1: /upload's word detection uses the request's session (Depends(get_db)),
        not one it opens itself, so the connection it uses is the one get_db gives back.
        Checked through the data: only the request's session (here the test's) can see the
        uncommitted IWord "hola" and write the detection log for it.
        """
        from app.models import WordDetectionLog

        response = api_client.put("/upload", params={"iWordDetection": True}, files=real_wav(),
                                  headers=bearer(create_access_token(user.username)))

        assert response.status_code == 200
        assert response.json()["aviso_terminos_detectados"] == ["hola"]
        logs = db_session.query(WordDetectionLog).filter_by(detectedBy=user.username).all()
        assert [log.word for log in logs] == ["hola"]

    def test_broadcast_detection_uses_request_session(self, user, iword_hola, api_client,
                                                      db_session, transcribes_hola, rt_session_id):
        """
        Spec 003 AC-5.1: same as the /upload test, for /broadcast: the detection log is
        written in the request's session and names the real-time session.
        """
        from app.models import WordDetectionLog

        response = api_client.put("/broadcast",
                                  params={"RTsession_id": rt_session_id, "iWordDetection": True},
                                  files=real_wav(),
                                  headers=bearer(create_access_token(user.username)))

        assert response.status_code == 200
        assert response.json()["aviso_terminos_detectados"] == ["hola"]
        logs = db_session.query(WordDetectionLog).filter_by(detectedBy=user.username).all()
        assert [log.transcriptionType for log in logs] == ["broadcast:" + rt_session_id]

    def test_requests_return_connections_to_pool(self, pg_engine, committed_rows, transcribes_hola):
        """
        Spec 003 AC-5.1: after requests that succeed and requests that fail, every connection
        is back in the pool (checkedout() == 0). Uses the real get_db (no api_client, no
        override), because the point is that get_db's "finally: db.close()" runs.
        """
        from fastapi.testclient import TestClient
        from app.main import app

        client = TestClient(app)   # no "with": lifespan (and Whisper) doesn't run
        token = login(client, committed_rows).json()["access_token"]
        headers = bearer(token)

        assert client.put("/upload", params={"iWordDetection": True}, files=real_wav(),
                          headers=headers).status_code == 200
        assert client.put("/upload", params={"iWordDetection": True},
                          files={"uploaded_file": ("a.txt", b"x", "text/plain")},
                          headers=headers).status_code == 400
        assert login(client, committed_rows, "wrong").status_code == 401
        assert login(client, "nobody").status_code == 401

        assert pg_engine.pool.checkedout() == 0
