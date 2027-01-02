from contextlib import contextmanager
from sqlalchemy import URL, create_engine, event, text
from sqlalchemy.orm import sessionmaker
import os

_engine = None
SessionLocal = sessionmaker()

def get_engine():
    global _engine
    if _engine is None:

        uname = os.getenv("POSTGRES_USERNAME")
        pssw = os.getenv("POSTGRES_PASSWORD")
        dbn = os.getenv("POSTGRES_DB")

        errores = []
        if not uname:
            errores.append("[ERR]: database username (POSTGRES_USERNAME) not found in .env file")
        if not pssw:
            errores.append("[ERR]: database user password (POSTGRES_PASSWORD) not found in .env file")
        if not dbn:
            errores.append("[ERR]: database name (POSTGRES_DB) not found in .env file")

        if errores:
            raise RuntimeError("\n".join(errores)) # la app no arranca sin la configuración de la BD

        # Host and port are not secrets: they default to the compose service, so an existing .env keeps working.
        # Outside compose (alembic from cmd, testcontainers) override them, e.g. POSTGRES_HOST=127.0.0.1.
        host = os.getenv("POSTGRES_HOST", "db")
        port = int(os.getenv("POSTGRES_PORT", "5432"))

        # URL.create escapes special characters (@ / :) in the password for us.
        pg_uri = URL.create(
            drivername="postgresql+psycopg",
            username=uname,
            password=pssw,
            host=host,
            port=port,
            database=dbn,
        )

        _engine = create_engine(pg_uri)
        SessionLocal.configure(bind=_engine)

    return _engine


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _make_read_only(session, transaction, connection):
    connection.execute(text("SET TRANSACTION READ ONLY"))


@contextmanager
def read_only_session():
    """A new session that can't write: PostgreSQL itself refuses it (spec 007 AC-5.3). For
    the agent's tools, one per tool call, so no two threads share a session and no
    connection is held while the LLM works (AC-4.6). It never commits.

    SET TRANSACTION lasts one transaction, so it runs at the start of each one (after_begin):
    a commit inside the block can't open a second transaction that writes.
    """
    db = SessionLocal()
    event.listen(db, "after_begin", _make_read_only)
    try:
        yield db
    finally:
        db.close()   # also rolls back and gives the connection back to the pool
