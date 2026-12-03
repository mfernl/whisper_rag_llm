"""Access tokens and the auth dependencies (spec 003 R1, plan sections 2.2, 2.4 and 2.5).

Three steps, kept apart on purpose:
- decode_access_token() checks the token itself (signature, expiry). No database, so the
  tests can check every bad token without one.
- get_current_principal() is a FastAPI dependency: it reads the token from the
  "Authorization: Bearer" header (oauth2_scheme), decodes it and loads the user it names,
  so a token for a deleted user is refused (AC-1.6). Its session comes from Depends(get_db),
  so it is closed after the request and tests can override it.
- require_user() is what endpoints depend on. It only answers "who are you" for now; it is
  the one place to add rules for every user endpoint later. require_admin() (T13) sits next
  to it and adds the is_admin check.
"""
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.config import get_secret_key
from app.database import get_db
from app.models import User

ACCESS_TOKEN_EXPIRE = timedelta(minutes=30)   # spec 003 Q3
ALGORITHM = "HS256"

# Reads "Authorization: Bearer <token>" (AC-3.1). With no header, or another scheme, it
# answers 401 itself, so a token in the query string is never read (AC-3.2). tokenUrl tells
# Swagger UI where its "Authorize" button logs in. It must be absolute ("/login"): our
# Swagger page lives at /docs/, so a relative "login" would post to /docs/login (405).
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")


def unauthorized() -> HTTPException:
    """The one 401 for every token problem. The WWW-Authenticate header is what RFC 6750
    section 3 asks a bearer-token API to send with a 401. The detail doesn't say which
    check failed, so a caller learns nothing about the token from it."""
    return HTTPException(
        status_code=401,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def create_access_token(username: str) -> str:
    """Signs a token with the standard claims sub, iat and exp (no role, spec 003 Q13).
    python-jose turns the datetimes into NumericDate (seconds since 1970), which is what
    lets jwt.decode() check exp by itself (AC-1.1)."""
    now = datetime.now(timezone.utc)   # one "now", so iat and exp are exactly 30 min apart
    claims = {"sub": username, "iat": now, "exp": now + ACCESS_TOKEN_EXPIRE}
    return jwt.encode(claims, get_secret_key(), algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict:
    """Returns the token's claims, or raises the 401 if the token is expired (AC-1.2),
    badly signed or not a JWT at all (AC-1.3, AC-1.4). ExpiredSignatureError and
    JWTClaimsError are both subclasses of JWTError, so one except covers every case."""
    try:
        return jwt.decode(token, get_secret_key(), algorithms=[ALGORITHM])
    except JWTError:
        raise unauthorized()


def get_current_principal(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    """Decodes the header's token and returns the user its sub names; 401 if that user
    doesn't exist (AC-1.6)."""
    claims = decode_access_token(token)
    user = db.query(User).filter_by(username=claims.get("sub")).first()
    if user is None:
        raise unauthorized()
    return user


async def require_user(current_user: User = Depends(get_current_principal)) -> User:
    """Dependency for user endpoints (plan section 2.5): receives the user that
    get_current_principal returned (FastAPI resolves token and db for it) and passes it on.
    async: it does no blocking work, so FastAPI needn't run it in a thread (get_current_principal
    stays a plain def because its database query blocks)."""
    return current_user
