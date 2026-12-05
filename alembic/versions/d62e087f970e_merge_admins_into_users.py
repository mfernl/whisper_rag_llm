"""merge admins into users

Revision ID: d62e087f970e
Revises: e6edc15da35a
Create Date: 2026-12-03 11:35:25.890247

Spec 003, ADR 0004: one users table with an is_admin flag; the admins table is dropped.
Autogenerate wrote the schema steps; the data steps (clash check, copies, delete) and
their order are written by hand (plan section 2.4b).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd62e087f970e'
down_revision: Union[str, Sequence[str], None] = 'e6edc15da35a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 1. New column. The server default gives every existing user is_admin = false,
    #    which NOT NULL needs on a table that already has rows.
    op.add_column('users', sa.Column('is_admin', sa.Boolean(), server_default=sa.text('false'), nullable=False))

    # 2. Stop if a username is both an admin and a user: copying it would break
    #    users.username UNIQUE, and nobody is renamed silently (ADR 0004).
    #    The migration runs in one transaction, so the error leaves the database as it was.
    clashes = op.get_bind().execute(sa.text(
        "SELECT a.username FROM admins a JOIN users u ON u.username = a.username"
    )).scalars().all()
    if clashes:
        raise RuntimeError(
            f"Cannot merge admins into users: these usernames exist in both tables: {clashes}. "
            "Rename or delete one of each pair, then run the migration again."
        )

    # 3. Copy every admin (same bcrypt hash). id is left out: users' own sequence gives a new one.
    op.execute("INSERT INTO users (username, password, is_admin) SELECT username, password, true FROM admins")

    # 4. Only now drop the old table.
    op.drop_index(op.f('ix_admins_id'), table_name='admins')
    op.drop_table('admins')


def downgrade() -> None:
    """Downgrade schema."""
    # 1. Recreate the admins table as it was in e6edc15da35a.
    op.create_table('admins',
    sa.Column('id', sa.INTEGER(), autoincrement=True, nullable=False),
    sa.Column('username', sa.VARCHAR(), autoincrement=False, nullable=False),
    sa.Column('password', sa.VARCHAR(), autoincrement=False, nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('admins_pkey')),
    sa.UniqueConstraint('username', name=op.f('admins_username_key'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_index(op.f('ix_admins_id'), 'admins', ['id'], unique=False)

    # 2. Copy the admins back.
    op.execute("INSERT INTO admins (username, password) SELECT username, password FROM users WHERE is_admin")

    # 3. Remove them from users, so nobody ends up in both tables. If an admin owns rows in
    #    other tables (foreign keys to users.username), this fails and the transaction rolls back.
    op.execute("DELETE FROM users WHERE is_admin")

    # 4. Only now drop the column that said who was an admin.
    op.drop_column('users', 'is_admin')
