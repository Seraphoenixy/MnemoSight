"""Drop object-level sync tables and change-capture triggers.

Revision ID: a1b2c3d4e5f6
Revises: 8f2c61ac9d04
"""

from alembic import op

from hindsight_api.alembic._dialect import run_for_dialect

revision = "a1b2c3d4e5f6"
down_revision = "8f2c61ac9d04"
branch_labels = None
depends_on = None


def _pg_upgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS _hindsight_record_sync_change() CASCADE")
    op.execute("DROP TABLE IF EXISTS sync_conflicts, sync_cursors, sync_change_log, sync_object_state CASCADE")


def _pg_downgrade() -> None:
    # Sync layer has been removed; downgrade is intentionally a no-op.
    pass


def upgrade() -> None:
    run_for_dialect(pg=_pg_upgrade)


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade)
