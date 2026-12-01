import bcrypt
from app.security import hash_password, verify_password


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
