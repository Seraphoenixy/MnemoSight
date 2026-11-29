"""Postgres memories store helpers for the Dream engine."""

from collections import defaultdict
from typing import Any

from ...schema import fq_store_table as fq_table


async def load_dream_units(conn, *, bank_id: str, limit: int = 800) -> list[dict[str, Any]]:
    """Load active memory units with entity names and recall stats for Dream scanning."""
    mu = fq_table("memory_units")
    ue = fq_table("unit_entities")
    ent = fq_table("entities")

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
            occurred_start,
            occurred_end,
            mentioned_at,
            created_at,
            last_recalled_at,
            embedding::text AS embedding_text
        FROM {mu}
        WHERE bank_id = $1
        ORDER BY created_at DESC
        LIMIT $2
        """,
        bank_id,
        limit,
    )
    if not rows:
        return []

    unit_ids = [r["id"] for r in rows]
    ent_rows = await conn.fetch(
        f"""
        SELECT ue.unit_id::text AS unit_id, e.canonical_name AS name
        FROM {ue} ue
        JOIN {ent} e ON e.id = ue.entity_id
        WHERE ue.unit_id = ANY($1::uuid[])
        """,
        unit_ids,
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


async def verify_dream_sources(conn, *, bank_id: str, unit_ids: list[str]) -> set[str]:
    """Return the subset of ``unit_ids`` that currently exist in ``memory_units``."""
    if not unit_ids:
        return set()
    mu = fq_table("memory_units")
    rows = await conn.fetch(
        f"SELECT id::text AS id FROM {mu} WHERE bank_id = $1 AND id = ANY($2::uuid[])",
        bank_id,
        unit_ids,
    )
    return {r["id"] for r in rows}


async def get_dream_unit_info(conn, *, bank_id: str, unit_id: str) -> dict[str, Any] | None:
    """Return minimal metadata (fact_type, proof_count) for a Dream survivor unit."""
    mu = fq_table("memory_units")
    row = await conn.fetchrow(
        f"SELECT fact_type, proof_count FROM {mu} WHERE id = $1::uuid AND bank_id = $2",
        unit_id,
        bank_id,
    )
    return dict(row) if row else None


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
