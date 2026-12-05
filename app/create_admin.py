"""Creates an admin account (spec 003 AC-7.3, Q9).

Run it once per database, inside the API container:
    docker compose exec server_fastAPI python -m app.create_admin

The work and the questions are split: create_admin() takes a session and does the work, so
the tests can call it with their own session; main() asks the person at the keyboard and
opens a real session.
"""
from getpass import getpass

from sqlalchemy.orm import Session

from app.database import SessionLocal, get_engine
from app.models import User
from app.security import hash_password


def create_admin(db: Session, username: str, password: str) -> User:
    """Stores a new user with is_admin true and a bcrypt hash of the password.

    Raises ValueError, and changes nothing, if the username already exists,
    whether it belongs to a user or to an admin (one users table, ADR 0004).
    """
    if db.query(User).filter_by(username=username).first() is not None:
        raise ValueError(f"The username '{username}' already exists")

    new_admin = User(
        username=username,
        password=hash_password(password),
        is_admin=True,
    )
    db.add(new_admin)
    db.commit()
    return new_admin


def main() -> None:
    get_engine()  # binds SessionLocal; also stops here with a clear error if POSTGRES_* is missing

    username = input("Admin username: ").strip()
    # getpass reads the password without showing it and without leaving it in the shell history
    # or the process list, as a command-line argument would (constitution section 5).
    password = getpass("Password: ")
    if not username or not password:
        raise SystemExit("The username and the password can't be empty. Nothing was created.")
    if getpass("Repeat the password: ") != password:
        raise SystemExit("The passwords don't match. Nothing was created.")

    with SessionLocal() as db:
        try:
            create_admin(db, username, password)
        except ValueError as e:
            raise SystemExit(f"{e}. Nothing was created.")

    print(f"Admin '{username}' created.")


if __name__ == "__main__":
    main()
