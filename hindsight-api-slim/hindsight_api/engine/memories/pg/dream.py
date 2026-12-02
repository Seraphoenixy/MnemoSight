"""Postgres memories store helpers for the Dream engine."""

from collections import defaultdict
from typing import Any

from ....config import get_config
from ...dream.models import DreamNeighborhood, DreamScanCursor
from ...schema import fq_store_table as fq_table
from .consolidation import _search_vector_clause


async def load_dream_units(
    conn,
    *,
    bank_id: str,
    limit: int = 800,
    project_id: str | None = None,
    cursor: DreamScanCursor | None = None,
    prune: bool = False,
    unit_ids: list[str] | None = None,
    phase: str | None = None,
) -> list[dict[str, Any]]:
    """Load active memory units with entity names and recall stats for Dream scanning."""
    mu = fq_table("memory_units")
    ue = fq_table("unit_entities")
    ent = fq_table("entities")
    direction = "ASC" if prune or phase else "DESC"
    cursor_operator = ">" if prune or phase else "<"
    cursor_column = "updated_at" if phase else "created_at"
    prune_filter = (
        """AND fact_type <> 'observation' AND recall_count = 0 AND last_recalled_at IS NULL
           AND COALESCE(proof_count, 1) <= 1 AND created_at <= now() - interval '45 days'"""
        if prune
        else ""
    )
    phase_filter = (
        "AND fact_type IN ('observation', 'world') AND (proof_count >= 2 OR recall_count >= 2) AND char_length(text) <= 500"
        if phase == "promote_rules"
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
            document_id,
            source_memory_ids,
            observation_scopes,
            occurred_start,
            occurred_end,
            mentioned_at,
            created_at,
            updated_at,
            last_recalled_at,
            embedding::text AS embedding_text
        FROM {mu}
        WHERE bank_id = $1
          AND ($3::text IS NULL
               OR ('project:' || $3) = ANY(tags)
               OR metadata->>'project_id' = $3
               OR observation_scopes @> jsonb_build_array(jsonb_build_array('project:' || $3)))
          AND ($4::timestamptz IS NULL OR ({cursor_column}, id) {cursor_operator} ($4, $5::uuid))
          AND ($6::uuid[] IS NULL OR id = ANY($6))
          {prune_filter}
          {phase_filter}
        ORDER BY {cursor_column} {direction}, id {direction}
        LIMIT $2
        """,
        bank_id,
        limit,
        project_id,
        cursor.created_at if cursor else None,
        cursor.id if cursor else None,
        unit_ids,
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


async def load_dream_neighborhood(
    conn,
    *,
    bank_id: str,
    project_id: str | None,
    cursor: DreamScanCursor | None,
    limit: int,
    fact_type: str | None = None,
) -> DreamNeighborhood:
    """Find bounded direct neighbors for each changed memory before loading any candidate text."""
    mu = fq_table("memory_units")
    ml = fq_table("memory_links")
    rows = await conn.fetch(
        f"""
        WITH seeds AS MATERIALIZED (
            SELECT id, fact_type, tags, metadata, source_memory_ids, embedding, updated_at
            FROM {mu} WHERE bank_id = $1
              AND ($2::text IS NULL OR ('project:' || $2) = ANY(tags) OR metadata->>'project_id' = $2
                   OR observation_scopes @> jsonb_build_array(jsonb_build_array('project:' || $2)))
              AND ($3::timestamptz IS NULL OR (updated_at, id) > ($3, $4::uuid))
              AND ($6::text IS NULL OR fact_type = $6)
            ORDER BY updated_at, id LIMIT $5
        )
        SELECT s.id::text AS seed_id, s.updated_at, edge.id::text AS neighbor_id, edge.kind
        FROM seeds s LEFT JOIN LATERAL (
            (SELECT m.id, 'vector' AS kind FROM {mu} m
             WHERE m.bank_id = $1 AND m.fact_type = s.fact_type AND m.id <> s.id
               AND m.embedding IS NOT NULL AND s.embedding IS NOT NULL
               AND (m.embedding <=> s.embedding) <= 0.38
               AND ($2::text IS NULL OR ('project:' || $2) = ANY(m.tags) OR m.metadata->>'project_id' = $2
                    OR m.observation_scopes @> jsonb_build_array(jsonb_build_array('project:' || $2)))
             ORDER BY m.embedding <=> s.embedding LIMIT 8)
            UNION ALL
            (SELECT m.id, 'state' FROM {mu} m
             WHERE m.bank_id = $1 AND m.fact_type = s.fact_type AND m.id <> s.id
               AND m.metadata->>'state_key' = s.metadata->>'state_key'
               AND NULLIF(s.metadata->>'state_key', '') IS NOT NULL
             ORDER BY m.updated_at DESC, m.id LIMIT 8)
            UNION ALL
            (SELECT m.id, 'source' FROM {mu} m
             WHERE s.fact_type = 'observation' AND m.bank_id = $1 AND m.fact_type = s.fact_type
               AND m.id <> s.id AND m.source_memory_ids && s.source_memory_ids
             ORDER BY m.updated_at DESC, m.id LIMIT 8)
            UNION ALL
            (SELECT link.peer, 'link' FROM (
                (SELECT to_unit_id AS peer, weight FROM {ml}
                 WHERE bank_id = $1 AND from_unit_id = s.id AND link_type IN ('semantic', 'entity')
                 ORDER BY weight DESC, to_unit_id LIMIT 8)
                UNION ALL
                (SELECT from_unit_id AS peer, weight FROM {ml}
                 WHERE bank_id = $1 AND to_unit_id = s.id AND link_type IN ('semantic', 'entity')
                 ORDER BY weight DESC, from_unit_id LIMIT 8)
             ) link JOIN {mu} m ON m.id = link.peer AND m.bank_id = $1 AND m.fact_type = s.fact_type
             ORDER BY link.weight DESC, link.peer LIMIT 8)
        ) edge ON true
        ORDER BY s.updated_at, s.id
        """,
        bank_id,
        project_id,
        cursor.created_at if cursor else None,
        cursor.id if cursor else None,
        limit,
        fact_type,
    )
    result = DreamNeighborhood()
    for row in rows:
        seed_id = row["seed_id"]
        if seed_id not in result.neighbors:
            result.seeds.append(DreamScanCursor(created_at=row["updated_at"], id=seed_id))
            result.neighbors[seed_id] = {}
        if row["neighbor_id"]:
            result.neighbors[seed_id].setdefault(row["neighbor_id"], []).append(row["kind"])
    return result


async def lock_dream_sources(conn, *, bank_id: str, unit_ids: list[str]) -> list[Any]:
    """Lock reviewed rows in ID order until the proposal transaction completes."""
    mu = fq_table("memory_units")
    return await conn.fetch(
        f"""
        SELECT id::text AS id, text, context, tags, fact_type, observation_scopes,
               metadata->>'project_id' AS project_id, metadata->>'state_key' AS state_key,
               source_memory_ids, updated_at, proof_count, recall_count, last_recalled_at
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
    absorbed_ids: list[str] | None = None,
) -> None:
    """Rewrite the survivor and transfer the absorbed observations' provenance."""
    mu = fq_table("memory_units")
    if absorbed_ids:
        config = get_config()
        if config.enable_observation_history:
            history = fq_table("observation_history")
            await conn.execute(
                f"""
                INSERT INTO {history} (observation_id, bank_id, content, changed_at)
                SELECT s.id, s.bank_id, jsonb_build_object(
                    'previous_text', s.text, 'previous_tags', s.tags,
                    'previous_occurred_start', s.occurred_start, 'previous_occurred_end', s.occurred_end,
                    'previous_mentioned_at', s.mentioned_at,
                    'new_source_memory_ids', ARRAY(
                        SELECT DISTINCT source_id FROM {mu} a CROSS JOIN LATERAL unnest(a.source_memory_ids) source_id
                        WHERE a.bank_id = $2 AND a.id = ANY($3::uuid[])
                          AND NOT (source_id = ANY(COALESCE(s.source_memory_ids, '{{}}'::uuid[])))
                    ), 'absorbed_observation_ids', to_jsonb($3::uuid[])
                ), now() FROM {mu} s WHERE s.id = $1::uuid AND s.bank_id = $2
                """,
                unit_id,
                bank_id,
                absorbed_ids,
            )
            if config.observation_history_max_entries > 0:
                await conn.execute(
                    f"""
                    DELETE FROM {history} WHERE id IN (
                        SELECT id FROM {history} WHERE observation_id = $1::uuid AND bank_id = $2
                        ORDER BY changed_at DESC, id DESC OFFSET $3
                    )
                    """,
                    unit_id,
                    bank_id,
                    config.observation_history_max_entries,
                )
        await conn.execute(
            f"""
            WITH evidence AS (
                SELECT ARRAY(
                    SELECT DISTINCT source_id FROM {mu} a CROSS JOIN LATERAL unnest(a.source_memory_ids) source_id
                    WHERE a.bank_id = $2 AND (a.id = $1::uuid OR a.id = ANY($3::uuid[]))
                    ORDER BY source_id
                ) AS sources,
                min(event_date) AS event_date, min(occurred_start) AS occurred_start,
                max(occurred_end) AS occurred_end, max(mentioned_at) AS mentioned_at
                FROM {mu} WHERE bank_id = $2 AND (id = $1::uuid OR id = ANY($3::uuid[]))
            )
            UPDATE {mu} s SET source_memory_ids = evidence.sources,
                proof_count = cardinality(evidence.sources), event_date = evidence.event_date,
                occurred_start = evidence.occurred_start, occurred_end = evidence.occurred_end,
                mentioned_at = evidence.mentioned_at
            FROM evidence WHERE s.id = $1::uuid AND s.bank_id = $2
            """,
            unit_id,
            bank_id,
            absorbed_ids,
        )
    emb_str = "[" + ",".join(str(float(x)) for x in embedding) + "]" if embedding is not None else None
    await conn.execute(
        f"""
        UPDATE {mu} SET text = $3, embedding = COALESCE($4::vector, embedding),
            updated_at = now(){_search_vector_clause("$3")}
        WHERE id = $1::uuid AND bank_id = $2
        """,
        unit_id,
        bank_id,
        new_text,
        emb_str,
    )
