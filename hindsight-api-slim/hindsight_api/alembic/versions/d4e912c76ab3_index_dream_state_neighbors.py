"""Index Dream state-key neighbors in the PostgreSQL store.

Revision ID: d4e912c76ab3
Revises: c0a5f7e2d913
"""

from collections.abc import Sequence

from alembic import context, op

from hindsight_api.alembic._dialect import run_for_dialect

revision: str = "d4e912c76ab3"
down_revision: str | Sequence[str] | None = "c0a5f7e2d913"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _pg_schema_prefix() -> str:
    schema = context.config.get_main_option("target_schema")
    return f'"{schema}".' if schema else ""


def _pg_upgrade() -> None:
    op.execute(
        f"CREATE INDEX idx_memory_units_dream_state ON {_pg_schema_prefix()}memory_units "
        "(bank_id, fact_type, (metadata->>'state_key'), updated_at DESC, id) "
        "WHERE metadata->>'state_key' IS NOT NULL"
    )


def _pg_downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {_pg_schema_prefix()}idx_memory_units_dream_state")


def upgrade() -> None:
    # The Dream neighborhood query belongs to the PostgreSQL store.
    run_for_dialect(pg=_pg_upgrade)


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade)
