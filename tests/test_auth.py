import importlib
import subprocess
import sys

import bcrypt
import pytest

import time

from fastapi import HTTPException
from jose import jwt

from app import config
from app.auth import create_access_token, decode_access_token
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
        monkeypatch.delitem(sys.modules, "app.main", raising=False)   # put back afterwards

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
        get_db override, the app looks in another database and answers 404 "User not found").
        Only the status code is checked: the response body changes in T8."""
        response = api_client.post("/login", params={"username": "articuno", "password": "12345"})

        assert response.status_code == 200

class TestAccessTokens:

    def test_access_token_exp_is_numeric_30_min(self, user, api_client):
        """
        Spec 003 AC-1.1: /login returns an access token with exactly the claims sub, iat and
        exp (no role, Q13); exp is a NumericDate (an int) 30 minutes after the login.
        """
        before = time.time()
        response = api_client.post("/login", params={"username": "articuno", "password": "12345"})
        after = time.time()

        assert response.status_code == 200
        token = response.json()   # the bare token today; a JSON object from T11 on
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
        rejected with 401. Checked through an endpoint, not decode_access_token(), because
        the bypass lives in compruebo_token(): a decode-only test would pass with it still there.
        """
        response = api_client.get("/crearRTsession", params={"access_token": "soyadmin"})

        assert response.status_code == 401

    def test_token_for_unknown_user_rejected(self, api_client):
        """
        Spec 003 AC-1.6: a correctly signed, unexpired token whose user doesn't exist in the
        database is rejected with 401 by a protected endpoint.
        """
        token = create_access_token("ghost")   # signed with the app's key; no user "ghost"

        response = api_client.get("/crearRTsession", params={"access_token": token})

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

        response = api_client.get("/crearRTsession", params={"access_token": token})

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

    def test_no_token_or_payload_printed(self, user, api_client, capsys):
        """
        Spec 003 AC-4.1: logging in and calling a protected endpoint writes neither the token
        nor its payload to stdout. capsys captures everything printed during the test.
        """
        token = api_client.post("/login", params={"username": "articuno", "password": "12345"}).json()
        api_client.get("/crearRTsession", params={"access_token": token})

        printed = capsys.readouterr().out
        assert token not in printed
        assert "articuno" not in printed   # the payload's sub; also covers the password-free login
