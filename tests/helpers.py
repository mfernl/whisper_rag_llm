"""Plain helper functions shared by several test files (not fixtures: those live in
conftest.py, where pytest finds them without an import). The name does not start with
test_, so pytest does not collect this module."""


def login(client, username="articuno", password="12345"):
    """Supports spec 003 AC-3.3: logs in the way OAuth2PasswordRequestForm expects, with the
    credentials as a form body (data=), never as query parameters (params=)."""
    return client.post("/login", data={"username": username, "password": password})


def bearer(token):
    """Supports spec 003 AC-3.1: the Authorization header of RFC 6750 section 2.1."""
    return {"Authorization": f"Bearer {token}"}
