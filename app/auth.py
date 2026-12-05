"""Access tokens and the auth dependencies (spec 003 R1, plan sections 2.2, 2.4 and 2.5).

Three steps, kept apart on purpose:
- decode_access_token() checks the token itself (signature, expiry). No database, so the
  tests can check every bad token without one.
- get_current_principal() is a FastAPI dependency: it reads the token from the
  "Authorization: Bearer" header (oauth2_scheme), decodes it and loads the user it names,
  so a token for a deleted user is refused (AC-1.6). Its session comes from Depends(get_db),
  so it is closed after the request and tests can override it.
- Refresh tokens (plan section 2.3) are not JWTs: random strings stored as SHA-256 hashes in
  refresh_token, one family per login (create_refresh_token, check_refresh_token, check_logout,
  revoke_family).
- require_user() is what endpoints depend on. It only answers "who are you" for now; it is
  the one place to add rules for every user endpoint later. require_admin() sits next to
  it and adds the is_admin check, read from the database on every request.
"""
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.config import get_secret_key
from app.database import get_db
from app.models import RefreshToken, User

ACCESS_TOKEN_EXPIRE = timedelta(minutes=30)   # spec 003 Q3
REFRESH_TOKEN_EXPIRE = timedelta(hours=24)    # spec 003 Q8, AC-1.1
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


async def require_admin(current_user: User = Depends(get_current_principal)) -> User:
    """Dependency for the six admin endpoints (plan section 2.5, AC-7.1, AC-7.2): a valid
    token of a non-admin gets 403 (no token or a bad one already got 401 from
    get_current_principal). is_admin comes from the user row loaded for this request, not
    from the token, so removing the flag takes effect on the next request (ADR 0004, Q13)."""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin privileges required")
    return current_user

def hash_rtoken(tk: str) -> str:
    """SHA-256 hex digest of a refresh token (64 characters, the size of token_hash).
    Plain SHA-256 is enough: the token is 256 random bits, so a slow hash like bcrypt adds
    nothing, and the same token always gives the same hash, so its row can be looked up by
    it (AC-1.11, plan section 2.3)."""
    return hashlib.sha256(tk.encode()).hexdigest()


def create_refresh_token(uid: int, family: str | None = None,
                         expires: datetime | None = None) -> tuple[str, RefreshToken]:
    """Returns the raw token (the only time it exists outside the client) and an unsaved
    row holding its hash; the caller adds the row and commits once. A login passes only
    uid: new family, expires in 24 h. A rotation also passes the old row's family and
    expiry, so the 24 h always count from the login (AC-1.7)."""
    string_rtoken = secrets.token_urlsafe(32)   # 32 random bytes = 256 bits, URL-safe text
    refresh_token = RefreshToken(
        token_hash=hash_rtoken(string_rtoken),
        family_id=family or str(uuid.uuid4()),
        user_id=uid,
        expires_at=expires or datetime.now(timezone.utc) + REFRESH_TOKEN_EXPIRE,
    )
    return string_rtoken, refresh_token


def check_refresh_token(rtoken: str, db: Session) -> RefreshToken:
    """Returns the row of a usable refresh token, or raises the same 401 for an unknown
    (or access) token, an expired one and a revoked one (AC-1.8, AC-1.12). A revoked token
    used again means it may have been stolen: every active token of its login is revoked
    and committed before the 401, or the error would throw the revocation away (AC-1.10,
    RFC 9700 section 4.14.2). Expired is checked first: a family shares one expires_at, so
    an expired family has nothing left to revoke."""
    refresh_token = db.query(RefreshToken).filter_by(token_hash=hash_rtoken(rtoken)).first()
    if refresh_token is None:
        raise unauthorized()

    now = datetime.now(timezone.utc)
    if now > refresh_token.expires_at:
        raise unauthorized()

    if refresh_token.revoked_at is not None:
        revoke_family(db, refresh_token.family_id)
        raise unauthorized()

    return refresh_token

def check_logout(rtoken: str, db: Session, user: User) -> RefreshToken:
    """Returns the row of a refresh token the logged-in user owns, or the same 401 for an
    unknown token and another user's token, so the answer doesn't reveal that a token
    exists (AC-1.5). Expired and revoked tokens are accepted: the client wants that
    session ended, and logging out of it again does no harm."""
    refresh_token = db.query(RefreshToken).filter_by(token_hash=hash_rtoken(rtoken)).first()
    if refresh_token is None or refresh_token.user_id != user.id:
        raise unauthorized()
    return refresh_token


def revoke_family(db: Session, family_id: str) -> None:
    """Revokes every still-active refresh token of one login and commits (RFC 9700
    section 4.14.2). It commits by itself so the revocation is saved even when the caller
    raises a 401 right after; callers must not need a second commit. Rows already revoked
    keep their first revoked_at; other logins of the same user are untouched."""
    now = datetime.now(timezone.utc)
    db.query(RefreshToken).filter(
        RefreshToken.family_id == family_id,
        RefreshToken.revoked_at.is_(None),
    ).update({RefreshToken.revoked_at: now}, synchronize_session=False)
    db.commit()
