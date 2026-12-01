# 0003 — Keep SQLAlchemy as the ORM on PostgreSQL

- Status: Accepted
- Date: 2026-12-01
- Constitution: no change (section 1 already lists SQLAlchemy + Alembic)

## Context
- The project started on SQLite with SQLAlchemy and moved to PostgreSQL + pgvector in spec 002.
- After the move, the question was whether to drop the ORM and write SQL by hand (e.g. with psycopg directly).

## Decision
Keep SQLAlchemy. Use raw SQL (`text("...")`, `op.execute(...)`) only where the ORM doesn't fit, such as `CREATE EXTENSION vector`.

Reasons:
- **All database access stays in Python, not only table creation.** Queries return objects (`db.query(User).filter_by(...)`), and relationships replace hand-written `JOIN`s.
- **Parameters are bound automatically**, so SQL injection is avoided by default ([SQLAlchemy, Using SELECT Statements](https://docs.sqlalchemy.org/en/20/tutorial/data_select.html)).
- **The engine keeps a connection pool**, so connections aren't opened and reused by hand ([SQLAlchemy, Connection Pooling](https://docs.sqlalchemy.org/en/20/core/pooling.html)).
- **Alembic autogenerates migrations** by comparing `app/models.py` with the database, and `alembic check` keeps them in sync (spec 002 AC-2.3).
- **`app/models.py` is the single definition** of the schema. There's no SQL file to keep equal to the Python classes.
- Seen in this project: moving from SQLite to Postgres needed no query changes in `app/main.py`, only the URL, and `Vector(384)` maps to `VECTOR(384)` through pgvector-python.
- The vector search needs no raw SQL either: pgvector-python adds `cosine_distance` and similar methods, which compile to Postgres's `<=>` operator ([pgvector-python, SQLAlchemy](https://github.com/pgvector/pgvector-python#sqlalchemy)).
- Marco already knows how the engine, sessions and connections work (`docs/architecture.md` section 7). Changing the data layer now would slow the project down with no functional gain.

## Consequences
- One more layer to learn, and it hides the SQL that actually runs. Use `echo=True` on the engine when the SQL needs checking.
- For very specific queries, the ORM can be less convenient than hand-written SQL. Those queries use `text(...)`.
- `razonamiento.md` (Spanish, ignored by git) is superseded by this ADR.
