"""Access tokens and the current user (spec 003 R1, plan sections 2.2 and 2.5).

Two steps, kept apart on purpose:
- decode_access_token() checks the token itself (signature, expiry). No database, so the
  tests can check every bad token without one.
- get_current_principal() decodes and then loads the user the token names, so a token for
  a deleted user is refused (AC-1.6). It takes the session as a parameter: endpoints pass
  the one from Depends(get_db), so it is closed after the request and tests can override it.
"""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.config import get_secret_key
from app.models import User

ACCESS_TOKEN_EXPIRE = timedelta(minutes=30)   # spec 003 Q3
ALGORITHM = "HS256"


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


def get_current_principal(token: str, db: Session) -> User:
    """Decodes the token and returns the user its sub names; 401 if that user doesn't exist
    (AC-1.6). In T8 this becomes a FastAPI dependency that reads the token from the
    Authorization header."""
    claims = decode_access_token(token)
    user = db.query(User).filter_by(username=claims.get("sub")).first()
    if user is None:
        raise unauthorized()
    return user
