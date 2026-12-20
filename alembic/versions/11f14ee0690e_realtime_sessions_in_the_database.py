"""realtime_sessions_in_the_database

Revision ID: 11f14ee0690e
Revises: 21954f26eb32
Create Date: 2026-12-20 12:00:00.000000

Spec 005 T6 (plan section 2.2, ADR 0002): rt_session keeps only its identity and dates,
and each /broadcast request becomes a realtime_transcription row.

Written by hand, in the shape autogenerate gives (the dev database was not running);
`alembic check` (spec 002 AC-2.3, test_db.py) confirms that it matches app/models.py.
No guard against existing rows (plan section 2.2): the table is empty, because no
endpoint wrote rt_session before this spec. If a row existed, PostgreSQL would refuse the
NOT NULL columns and the transaction would undo every step.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '11f14ee0690e'
down_revision: Union[str, Sequence[str], None] = '21954f26eb32'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('rt_session', sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))
    op.add_column('rt_session', sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('rt_session', sa.Column('ingestion_status', sa.String(), nullable=False))
    # Autogenerate does not detect CHECK constraints: added by hand.
    op.create_check_constraint("check_rt_ingestion_status", "rt_session", "ingestion_status IN ('pending', 'done', 'failed')")
    op.add_column('rt_session', sa.Column('ingestion_attempts', sa.Integer(), nullable=False))
    op.alter_column('rt_session', 'username',
               existing_type=sa.VARCHAR(),
               nullable=False)
    op.drop_column('rt_session', 'exp_date')
    op.drop_column('rt_session', 'transcription')

    op.create_table('realtime_transcription',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('session_id', sa.String(), nullable=False),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('audio_duration_ms', sa.Integer(), nullable=False),
    sa.Column('segments', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['rt_session.session_id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_realtime_transcription_session_received', 'realtime_transcription', ['session_id', 'received_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    # Refuse instead of losing data: the old schema has nowhere to keep the requests (as the
    # downgrade of 21954f26eb32 refuses with stored batches). The error rolls everything back.
    has_rows = op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM realtime_transcription)")).scalar()
    if has_rows:
        raise RuntimeError("realtime_transcription has rows; downgrading would delete them")
    op.drop_index('ix_realtime_transcription_session_received', table_name='realtime_transcription')
    op.drop_table('realtime_transcription')

    op.add_column('rt_session', sa.Column('transcription', postgresql.JSON(astext_type=sa.Text()), autoincrement=False, nullable=True))
    op.add_column('rt_session', sa.Column('exp_date', postgresql.TIMESTAMP(), autoincrement=False, nullable=True))
    op.alter_column('rt_session', 'username',
               existing_type=sa.VARCHAR(),
               nullable=True)
    op.drop_constraint("check_rt_ingestion_status", "rt_session", type_="check")
    op.drop_column('rt_session', 'ingestion_attempts')
    op.drop_column('rt_session', 'ingestion_status')
    op.drop_column('rt_session', 'closed_at')
    op.drop_column('rt_session', 'created_at')
