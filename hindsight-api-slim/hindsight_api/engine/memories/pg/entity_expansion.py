"""Precision-weighted PostgreSQL entity expansion for facts and observations."""

import re

from ...db.base import DatabaseConnection
from ...db.ops import UpdatedWindow, memory_unit_columns
from ...db.result import ResultRow
from ...schema import fq_store_table as fq_table
from ...search.tags import TagGroup, TagsMatch, build_tag_filter_clause


async def expand_weighted_entities(
    conn: DatabaseConnection,
    seed_ids: list,
    fact_type: str,
    budget: int,
    per_entity_limit: int,
    *,
    query: str,
    embedding: str,
    tags: list[str] | None,
    tags_match: TagsMatch,
    tag_groups: list[TagGroup] | None,
    window: UpdatedWindow,
) -> list[ResultRow]:
    memories = fq_table("memory_units")
    associations = fq_table("unit_entities")
    entities = fq_table("entities")
    observation = fact_type == "observation"
    # Pad tokens to match ASCII names at boundaries and preserve phrases and identifiers.
    tokens = re.findall(r"[a-z0-9_]+(?:[./:-][a-z0-9_]+)*", query.lower())
    query_tokens = f" {' '.join(tokens)} "
    tag_filter = build_tag_filter_clause(tags, tags_match, tag_groups, window.first_param_index + len(window.params))
    seed_sources = (
        f"SELECT DISTINCT unnest(source_memory_ids) AS id FROM {memories} WHERE id = ANY($1::uuid[])"
        if observation
        else "SELECT unnest($1::uuid[]) AS id"
    )
    if observation:
        # Probe the source_memory_ids GIN index once per source. Keep the optimization
        # fence from the legacy Observation traversal.
        targets = f"""
            SELECT DISTINCT candidate.id, p.entity_id
            FROM postings p
            CROSS JOIN LATERAL (
                SELECT m.id FROM {memories} m
                WHERE m.source_memory_ids @> ARRAY[p.unit_id]
                OFFSET 0
            ) candidate
            WHERE NOT EXISTS (SELECT 1 FROM seed_sources s WHERE s.id = p.unit_id)
        """
    else:
        targets = "SELECT unit_id AS id, entity_id FROM postings"

    return await conn.fetch(
        f"""
        WITH seed_sources AS ({seed_sources}),
        seed_distance AS (
            SELECT least(0.7, min(embedding <=> $4::vector) + 0.2) AS max_distance
            FROM {memories} WHERE id = ANY($1::uuid[])
        ),
        seed_entities AS (
            SELECT DISTINCT e.id, e.canonical_name
            FROM seed_sources s
            JOIN {memories} seed ON seed.id = s.id
            JOIN {associations} ue ON ue.unit_id = seed.id
            JOIN {entities} e ON e.id = ue.entity_id
            WHERE COALESCE(e.entity_kind, 'regular') != 'label'
              AND e.canonical_name !~* '^(knowledge|scope|project|source|harness):'
              AND NOT ('project:' || lower(e.canonical_name) = ANY(
                  ARRAY(SELECT lower(tag) FROM unnest(seed.tags) AS tag)
              ))
        ),
        postings AS (
            SELECT ue.unit_id, e.id AS entity_id
            FROM seed_entities e
            JOIN {associations} ue ON ue.entity_id = e.id
        ),
        weights AS (
            SELECT e.id,
                   CASE WHEN count(*) <= 12 THEN 1.0
                        WHEN count(*) <= 24 THEN 0.6 ELSE 0.25 END AS weight,
                   CASE WHEN e.canonical_name ~ '^[A-Za-z0-9_./: -]+$'
                        THEN strpos($5::text, ' ' || lower(e.canonical_name) || ' ') > 0
                        ELSE strpos(lower($6::text), lower(e.canonical_name)) > 0
                   END AS explicit
            FROM postings p JOIN seed_entities e ON e.id = p.entity_id
            GROUP BY e.id, e.canonical_name
            HAVING count(*) > 1
        ),
        eligible_targets AS (
            SELECT id, embedding FROM {memories} m
            WHERE fact_type = $2 AND id != ALL($1::uuid[])
              {window.clause("m")}
              {tag_filter.sql}
        ),
        ranked_targets AS (
            SELECT t.id, w.id AS entity_id, w.weight, w.explicit,
                   row_number() OVER (
                       PARTITION BY w.id ORDER BY c.embedding <=> $4::vector NULLS LAST, t.id
                   ) AS rank
            FROM ({targets}) t
            JOIN weights w ON w.id = t.entity_id
            JOIN eligible_targets c ON c.id = t.id
            CROSS JOIN seed_distance sd
            WHERE w.explicit OR c.embedding <=> $4::vector <= sd.max_distance
        ),
        scored AS (
            SELECT id, sum(weight) FILTER (
                WHERE weight = 1.0 OR explicit
                   OR (weight = 0.6 AND shared > 1)
                   OR (weight = 0.25 AND has_specific)
            )::float AS score
            FROM (
                SELECT *, count(*) OVER (PARTITION BY id) AS shared,
                       bool_or(weight = 1.0) OVER (PARTITION BY id) AS has_specific
                FROM ranked_targets WHERE rank <= {per_entity_limit}
            ) evidence
            GROUP BY id
        )
        SELECT {memory_unit_columns("m")}, s.score, 'entity'::text AS source
        FROM scored s JOIN {memories} m ON m.id = s.id
        WHERE s.score IS NOT NULL
        ORDER BY s.score DESC, m.embedding <=> $4::vector NULLS LAST, m.id
        LIMIT $3
        """,
        seed_ids,
        fact_type,
        budget,
        embedding,
        query_tokens,
        query,
        *window.params,
        *tag_filter.params,
    )
