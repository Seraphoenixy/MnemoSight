"""Add Dream tables (dream_runs, dream_proposals, managed_skills) and recall stats on memory_units.

Revision ID: m1a2b3c4d5e6
Revises: k0f6b8d2e5a4
Create Date: 2026-11-29
"""

from collections.abc import Sequence

from alembic import context, op

from hindsight_api.alembic._dialect import run_for_dialect

revision: str = "m1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "k0f6b8d2e5a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _pg_schema_prefix() -> str:
    """Schema-qualifier for raw SQL on PG (multi-tenant search_path)."""
    schema = context.config.get_main_option("target_schema")
    return f'"{schema}".' if schema else ""


def _pg_upgrade() -> None:
    schema = _pg_schema_prefix()
    op.execute(f"ALTER TABLE {schema}memory_units ADD COLUMN IF NOT EXISTS recall_count INTEGER NOT NULL DEFAULT 0")
    op.execute(f"ALTER TABLE {schema}memory_units ADD COLUMN IF NOT EXISTS last_recalled_at TIMESTAMPTZ")

    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {schema}dream_runs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            bank_id TEXT NOT NULL,
            operation_id UUID,
            status TEXT NOT NULL DEFAULT 'running',
            modes JSONB NOT NULL DEFAULT '[]'::jsonb,
            dry_run BOOLEAN NOT NULL DEFAULT FALSE,
            stats JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            completed_at TIMESTAMPTZ
        )
        """
    )
    op.execute(
        f"CREATE INDEX IF NOT EXISTS idx_dream_runs_bank_created ON {schema}dream_runs (bank_id, created_at DESC)"
    )

    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {schema}dream_proposals (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            bank_id TEXT NOT NULL,
            run_id UUID NOT NULL,
            action_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            confidence DOUBLE PRECISION NOT NULL DEFAULT 0.0,
            source_memory_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            source_snapshot JSONB NOT NULL DEFAULT '[]'::jsonb,
            payload JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            rationale TEXT NOT NULL,
            proposal_fingerprint TEXT NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            resolved_at TIMESTAMPTZ
        )
        """
    )
    op.execute(
        f"CREATE INDEX IF NOT EXISTS idx_dream_proposals_bank_status ON {schema}dream_proposals (bank_id, status)"
    )
    op.execute(
        f"CREATE INDEX IF NOT EXISTS idx_dream_proposals_fingerprint ON {schema}dream_proposals (bank_id, proposal_fingerprint)"
    )
    op.execute(f"CREATE INDEX IF NOT EXISTS idx_dream_proposals_expires ON {schema}dream_proposals (expires_at)")

    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {schema}managed_skills (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            bank_id TEXT NOT NULL,
            slug TEXT NOT NULL,
            title TEXT NOT NULL,
            trigger_description TEXT NOT NULL,
            description_embedding JSONB,
            content_markdown TEXT NOT NULL,
            target_scope TEXT NOT NULL DEFAULT 'project',
            version INTEGER NOT NULL DEFAULT 1,
            source_memory_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_managed_skills_bank_slug UNIQUE (bank_id, slug)
        )
        """
    )
    op.execute(f"CREATE INDEX IF NOT EXISTS idx_managed_skills_bank ON {schema}managed_skills (bank_id)")


def _pg_downgrade() -> None:
    schema = _pg_schema_prefix()
    op.execute(f"DROP TABLE IF EXISTS {schema}managed_skills")
    op.execute(f"DROP TABLE IF EXISTS {schema}dream_proposals")
    op.execute(f"DROP TABLE IF EXISTS {schema}dream_runs")
    op.execute(f"ALTER TABLE {schema}memory_units DROP COLUMN IF EXISTS last_recalled_at")
    op.execute(f"ALTER TABLE {schema}memory_units DROP COLUMN IF EXISTS recall_count")


def _oracle_upgrade() -> None:
    op.execute("ALTER TABLE memory_units ADD (recall_count NUMBER(10) DEFAULT 0 NOT NULL)")
    op.execute("ALTER TABLE memory_units ADD (last_recalled_at TIMESTAMP WITH TIME ZONE)")

    op.execute(
        """
        CREATE TABLE dream_runs (
            id RAW(16) DEFAULT SYS_GUID() PRIMARY KEY,
            bank_id VARCHAR2(512) NOT NULL,
            operation_id RAW(16),
            status VARCHAR2(32) DEFAULT 'running' NOT NULL,
            modes CLOB DEFAULT '[]' NOT NULL,
            dry_run NUMBER(1) DEFAULT 0 NOT NULL,
            stats CLOB DEFAULT '{}' NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            completed_at TIMESTAMP WITH TIME ZONE
        )
        """
    )
    op.execute("CREATE INDEX idx_dream_runs_bank_created ON dream_runs (bank_id, created_at DESC)")

    op.execute(
        """
        CREATE TABLE dream_proposals (
            id RAW(16) DEFAULT SYS_GUID() PRIMARY KEY,
            bank_id VARCHAR2(512) NOT NULL,
            run_id RAW(16) NOT NULL,
            action_type VARCHAR2(64) NOT NULL,
            status VARCHAR2(32) DEFAULT 'pending' NOT NULL,
            confidence BINARY_DOUBLE DEFAULT 0.0 NOT NULL,
            source_memory_ids CLOB DEFAULT '[]' NOT NULL,
            source_snapshot CLOB DEFAULT '[]' NOT NULL,
            payload CLOB DEFAULT '{}' NOT NULL,
            rationale CLOB NOT NULL,
            proposal_fingerprint VARCHAR2(256) NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            resolved_at TIMESTAMP WITH TIME ZONE
        )
        """
    )
    op.execute("CREATE INDEX idx_dream_proposals_bank_status ON dream_proposals (bank_id, status)")
    op.execute("CREATE INDEX idx_dream_proposals_fingerprint ON dream_proposals (bank_id, proposal_fingerprint)")
    op.execute("CREATE INDEX idx_dream_proposals_expires ON dream_proposals (expires_at)")

    op.execute(
        """
        CREATE TABLE managed_skills (
            id RAW(16) DEFAULT SYS_GUID() PRIMARY KEY,
            bank_id VARCHAR2(512) NOT NULL,
            slug VARCHAR2(256) NOT NULL,
            title VARCHAR2(512) NOT NULL,
            trigger_description CLOB NOT NULL,
            description_embedding CLOB,
            content_markdown CLOB NOT NULL,
            target_scope VARCHAR2(32) DEFAULT 'project' NOT NULL,
            version NUMBER(10) DEFAULT 1 NOT NULL,
            source_memory_ids CLOB DEFAULT '[]' NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
            CONSTRAINT uq_managed_skills_bank_slug UNIQUE (bank_id, slug)
        )
        """
    )
    op.execute("CREATE INDEX idx_managed_skills_bank ON managed_skills (bank_id)")


def _oracle_downgrade() -> None:
    op.execute("DROP TABLE managed_skills")
    op.execute("DROP TABLE dream_proposals")
    op.execute("DROP TABLE dream_runs")
    op.execute("ALTER TABLE memory_units DROP COLUMN last_recalled_at")
    op.execute("ALTER TABLE memory_units DROP COLUMN recall_count")


def upgrade() -> None:
    run_for_dialect(pg=_pg_upgrade, oracle=_oracle_upgrade)


def downgrade() -> None:
    run_for_dialect(pg=_pg_downgrade, oracle=_oracle_downgrade)
