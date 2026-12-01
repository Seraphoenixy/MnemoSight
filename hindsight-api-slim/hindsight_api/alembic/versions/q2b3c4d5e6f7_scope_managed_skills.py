"""Persist the owning project of Dream-managed skills.

Revision ID: q2b3c4d5e6f7
Revises: n1a2b3c4d5e6
"""

from alembic import op

from hindsight_api.alembic._dialect import run_for_dialect

revision = "q2b3c4d5e6f7"
down_revision = "n1a2b3c4d5e6"
branch_labels = None
depends_on = None


def _pg_upgrade() -> None:
    # Legacy project skills keep their content without acquiring an inferred owner.
    op.execute("ALTER TABLE managed_skills ADD COLUMN project_id text")
    op.execute("ALTER TABLE managed_skills DROP CONSTRAINT uq_managed_skills_bank_slug")
    op.execute(
        "CREATE UNIQUE INDEX uq_managed_skills_bank_scope_slug "
        "ON managed_skills (bank_id, COALESCE(project_id, ''), slug)"
    )


def _pg_downgrade() -> None:
    op.execute("ALTER TABLE managed_skills ADD CONSTRAINT uq_managed_skills_bank_slug UNIQUE (bank_id, slug)")
    op.execute("DROP INDEX uq_managed_skills_bank_scope_slug")
    op.execute("ALTER TABLE managed_skills DROP COLUMN project_id")


def upgrade() -> None:
    run_for_dialect(pg=_pg_upgrade)


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade)
