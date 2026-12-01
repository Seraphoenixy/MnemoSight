"""Read scoped Dream-managed skills for review and agent synchronization."""

from typing import Any

from ...models import RequestContext
from ..schema import fq_table
from .json_fields import parse_json_field
from .models import ManagedSkillBundle, ManagedSkillPage, ManagedSkillSummary


async def list_managed_skills(
    engine: Any,
    *,
    bank_id: str,
    project_id: str | None,
    include_all: bool,
    limit: int,
    offset: int,
    request_context: RequestContext,
) -> ManagedSkillPage:
    await engine._authenticate_tenant(request_context)
    population = f"""
        FROM {fq_table("managed_skills")}
        WHERE bank_id = $1 AND (
            $2 OR (target_scope = 'global' AND project_id IS NULL)
            OR (target_scope = 'project' AND project_id = $3)
        )
    """
    async with engine._pool.acquire() as conn:
        total = await conn.fetchval(f"SELECT count(*) {population}", bank_id, include_all, project_id)
        rows = await conn.fetch(
            f"""
            SELECT id::text AS id, bank_id, slug, title, trigger_description, target_scope,
                   project_id, version, source_memory_ids, created_at, updated_at
            {population}
            ORDER BY updated_at DESC, id LIMIT $4 OFFSET $5
            """,
            bank_id,
            include_all,
            project_id,
            limit,
            offset,
        )
    skills = [
        ManagedSkillSummary.model_validate(
            {**dict(row), "source_memory_ids": parse_json_field(row["source_memory_ids"], [])}
        )
        for row in rows
    ]
    return ManagedSkillPage(bank_id=bank_id, skills=skills, total=total, limit=limit, offset=offset)


async def get_managed_skill_bundle(
    engine: Any, *, bank_id: str, slug: str, project_id: str | None, request_context: RequestContext
) -> ManagedSkillBundle | None:
    await engine._authenticate_tenant(request_context)
    async with engine._pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            SELECT bank_id, slug, title, trigger_description, content_markdown,
                   target_scope, project_id, version, updated_at
            FROM {fq_table("managed_skills")}
            WHERE bank_id = $1 AND slug = $2 AND project_id IS NOT DISTINCT FROM $3::text
              AND target_scope = CASE WHEN $3::text IS NULL THEN 'global' ELSE 'project' END
            """,
            bank_id,
            slug,
            project_id,
        )
    if row is None:
        return None
    return ManagedSkillBundle(**dict(row), relative_path=f".agents/skills/{row['slug']}/SKILL.md")
