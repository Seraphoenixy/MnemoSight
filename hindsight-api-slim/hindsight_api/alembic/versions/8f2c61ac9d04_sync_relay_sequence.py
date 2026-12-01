"""Track the last confirmed relay sequence per object.

Revision ID: 8f2c61ac9d04
Revises: q2b3c4d5e6f7
"""

from alembic import op

from hindsight_api.alembic._dialect import run_for_dialect

revision = "8f2c61ac9d04"
down_revision = "q2b3c4d5e6f7"
branch_labels = None
depends_on = None


def _pg_upgrade() -> None:
    op.execute("ALTER TABLE sync_object_state ADD COLUMN last_relay_seq bigint NOT NULL DEFAULT 0")
    # Existing object versions cannot be converted to global relay sequences.
    op.execute("UPDATE sync_cursors SET relay_epoch = ''")


def _pg_downgrade() -> None:
    op.execute("ALTER TABLE sync_object_state DROP COLUMN last_relay_seq")


def upgrade() -> None:
    run_for_dialect(pg=_pg_upgrade)


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade)
