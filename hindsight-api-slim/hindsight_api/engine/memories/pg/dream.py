"""Postgres memories store helpers for the Dream engine."""

from collections import defaultdict
from typing import Any

from ...dream.models import DreamScanCursor
from ...schema import fq_store_table as fq_table


async def load_dream_units(
    conn,
    *,
    bank_id: str,
    limit: int = 800,
    project_id: str | None = None,
    cursor: DreamScanCursor | None = None,
    prune: bool = False,
) -> list[dict[str, Any]]:
    """Load active memory units with entity names and recall stats for Dream scanning."""
    mu = fq_table("memory_units")
    ue = fq_table("unit_entities")
    ent = fq_table("entities")
    direction = "ASC" if prune else "DESC"
    cursor_operator = ">" if prune else "<"
    prune_filter = (
        """AND fact_type <> 'observation' AND recall_count = 0 AND last_recalled_at IS NULL
           AND COALESCE(proof_count, 1) <= 1 AND created_at <= now() - interval '45 days'"""
        if prune
        else ""
    )

    rows = await conn.fetch(
        f"""
        SELECT
            id::text AS id,
            bank_id,
            fact_type,
            text,
            context,
            tags,
            COALESCE(proof_count, 1) AS proof_count,
            COALESCE(recall_count, 0) AS recall_count,
            metadata,
            observation_scopes,
            occurred_start,
            occurred_end,
            mentioned_at,
            created_at,
            last_recalled_at,
            embedding::text AS embedding_text
        FROM {mu}
        WHERE bank_id = $1
          AND ($3::text IS NULL
               OR ('project:' || $3) = ANY(tags)
               OR metadata->>'project_id' = $3
               OR observation_scopes @> jsonb_build_array(jsonb_build_array('project:' || $3)))
          AND ($4::timestamptz IS NULL OR (created_at, id) {cursor_operator} ($4, $5::uuid))
          {prune_filter}
        ORDER BY created_at {direction}, id {direction}
        LIMIT $2
        """,
        bank_id,
        limit,
        project_id,
        cursor.created_at if cursor else None,
        cursor.id if cursor else None,
    )
    if not rows:
        return []

    unit_ids = [r["id"] for r in rows]
    ent_rows = (
        []
        if prune
        else await conn.fetch(
            f"""
        SELECT ue.unit_id::text AS unit_id, e.canonical_name AS name
        FROM {ue} ue
        JOIN {ent} e ON e.id = ue.entity_id
        WHERE ue.unit_id = ANY($1::uuid[])
        """,
            unit_ids,
        )
    )
    entities_by_unit: dict[str, list[str]] = defaultdict(list)
    for er in ent_rows:
        entities_by_unit[er["unit_id"]].append(er["name"])

    result: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["entity_names"] = entities_by_unit.get(r["id"], [])
        result.append(d)
    return result


async def lock_dream_sources(conn, *, bank_id: str, unit_ids: list[str]) -> list[Any]:
    """Lock reviewed rows in ID order until the proposal transaction completes."""
    mu = fq_table("memory_units")
    return await conn.fetch(
        f"""
        SELECT id::text AS id, text, context, tags, fact_type, observation_scopes,
               metadata->>'project_id' AS project_id, proof_count, recall_count, last_recalled_at
        FROM {mu}
        WHERE bank_id = $1 AND id = ANY($2::uuid[])
        ORDER BY id FOR UPDATE
        """,
        bank_id,
        unit_ids,
    )


async def rewrite_dream_unit_text(
    conn,
    *,
    bank_id: str,
    unit_id: str,
    new_text: str,
    embedding: list[float] | None = None,
) -> None:
    """Update a memory unit's text and optional embedding in place."""
    mu = fq_table("memory_units")
    if embedding is not None:
        emb_str = "[" + ",".join(str(float(x)) for x in embedding) + "]"
        await conn.execute(
            f"""
            UPDATE {mu}
            SET text = $3,
                embedding = $4::vector,
                updated_at = now()
            WHERE id = $1::uuid AND bank_id = $2
            """,
            unit_id,
            bank_id,
            new_text,
            emb_str,
        )
    else:
        await conn.execute(
            f"""
            UPDATE {mu}
            SET text = $3,
                updated_at = now()
            WHERE id = $1::uuid AND bank_id = $2
            """,
            unit_id,
            bank_id,
            new_text,
        )
