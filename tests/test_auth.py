import importlib
import subprocess
import sys

import bcrypt
import pytest

from app import config
from app.security import hash_password, verify_password


@pytest.fixture
def no_cached_key(monkeypatch):
    """Supports spec 003 R2: forget any key cached by get_secret_key(), so each test
    reads SECRET_KEY again (monkeypatch puts the old value back afterwards)."""
    monkeypatch.setattr(config, "_secret_key", None)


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
