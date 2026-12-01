from datetime import UTC, datetime
from uuid import UUID

import asyncpg
import pytest

from hindsight_api.config import _validate_entity_expansion_mode
from hindsight_api.engine.db.ops import UpdatedWindow
from hindsight_api.engine.db.ops_oracle import OracleOps
from hindsight_api.engine.db.ops_postgresql import PostgreSQLOps
from hindsight_api.engine.memories.pg import entity_expansion
from hindsight_api.engine.retain.entity_labels import parse_entity_labels
from hindsight_api.engine.retain.entity_processing import _prepare_facts_for_entity_processing
from hindsight_api.engine.retain.fact_extraction import _limit_extracted_entities
from hindsight_api.engine.retain.types import EntityRef, ProcessedFact, UserEntities, pack_embedding


def test_extracted_entity_cap_preserves_labels_after_name_hygiene():
    labels = parse_entity_labels({"attributes": [{"key": "region", "type": "text"}]})
    names = ["user", "source:chat", " ", "  pg0  ", "PG0", "recall_async", "QUIC", "DNS", "TUN", "extra", "region:CN"]
    assert _limit_extracted_entities(names, labels) == ["pg0", "recall_async", "QUIC", "DNS", "TUN", "region:CN"]


def test_extracted_entity_cap_excludes_caller_supplied_names():
    selected = _limit_extracted_entities([f"extracted_{index}" for index in range(6)], None)
    fact = ProcessedFact(
        fact_text="Example fact",
        fact_type="world",
        embedding=pack_embedding([1.0]),
        occurred_start=None,
        occurred_end=None,
        mentioned_at=None,
        context="",
        metadata={},
        entities=[EntityRef(name) for name in selected],
    )
    supplied = [{"text": f"supplied_{index}"} for index in range(7)] + [{"text": "extracted_0"}]
    prepared = _prepare_facts_for_entity_processing([fact], {0: UserEntities(entities=supplied, resolve=False)})
    names = prepared.entities_per_fact[0]
    assert [item["text"] for item in names] == [*selected, *(item["text"] for item in supplied[:7])]
    assert not names[0]["resolve"]
    assert all(not item["resolve"] for item in names[5:])


def test_entity_expansion_mode_validation():
    assert _validate_entity_expansion_mode(" weighted ") == "weighted"
    with pytest.raises(ValueError, match="ENTITY_EXPANSION_MODE"):
        _validate_entity_expansion_mode("invalid")


@pytest.mark.parametrize("ops", [PostgreSQLOps(), OracleOps()])
async def test_observation_off_mode_executes_only_direct_links(ops):
    class Connection:
        async def fetch(self, sql, *params):
            assert "seed_sources" not in sql
            assert "observation_entity_expanded" not in sql
            assert "semantic_expanded" in sql and "causal_expanded" in sql
            return [{"source": "semantic"}, {"source": "causal"}]

    rows = await ops.expand_observations(
        Connection(),
        "memory_units",
        "unit_entities",
        "memory_links",
        [],
        10,
        24,
        UpdatedWindow(None, None, 3),
        include_entities=False,
    )
    assert len(rows.semantic) == len(rows.causal) == 1
    assert not rows.entity


async def test_weighted_entities_through_observation_sources_and_before_candidate_cap(pg0_db_url, monkeypatch):
    monkeypatch.setattr(entity_expansion, "fq_table", lambda name: f"pg_temp.{name}")
    conn = await asyncpg.connect(pg0_db_url)
    try:
        await conn.execute("""
            CREATE TEMP TABLE memory_units(
                id uuid PRIMARY KEY, fact_type text, tags varchar[], embedding vector,
                updated_at timestamptz NOT NULL DEFAULT now(), source_memory_ids uuid[],
                text text, context text, event_date timestamptz, occurred_start timestamptz,
                occurred_end timestamptz, mentioned_at timestamptz, document_id text, chunk_id text, proof_count int
            );
            CREATE TEMP TABLE entities(id uuid PRIMARY KEY, canonical_name text, entity_kind text);
            CREATE TEMP TABLE unit_entities(unit_id uuid, entity_id uuid, PRIMARY KEY(unit_id, entity_id));
            """)

        def uid(number: int) -> UUID:
            return UUID(int=number)

        await conn.executemany(
            "INSERT INTO pg_temp.entities VALUES ($1,$2,$3)",
            [
                (uid(100), "Windows", "regular"),
                (uid(101), "pg0", "regular"),
                (uid(102), "project:mnemosight", "regular"),
                (uid(103), "Label", "label"),
                (uid(104), "MnemoSight", "regular"),
                (uid(105), "singleton", "regular"),
            ],
        )
        await conn.executemany(
            "INSERT INTO pg_temp.memory_units(id,fact_type,tags,embedding,source_memory_ids)"
            " VALUES ($1,$2,$3,$4::vector,$5)",
            [
                (
                    uid(i),
                    "world",
                    ["scope:visible", "project:mnemosight"] if i != 2 else ["scope:hidden"],
                    "[0,1]" if i == 3 else "[1,0]",
                    None,
                )
                for i in range(1, 31)
            ]
            + [
                (uid(50), "observation", ["scope:visible"], "[1,0]", [uid(1)]),
                (uid(51), "observation", ["scope:visible"], "[0,1]", [uid(3), uid(4)]),
                (uid(52), "observation", ["scope:hidden"], "[1,0]", [uid(2)]),
                (uid(53), "observation", ["scope:visible"], "[1,0]", [uid(5)]),
            ],
        )
        await conn.executemany(
            "INSERT INTO pg_temp.unit_entities VALUES ($1,$2)",
            [(uid(i), uid(100)) for i in range(1, 31)]
            + [(uid(i), uid(101)) for i in (1, 2, 3, 4)]
            + [(uid(i), uid(e)) for i in (1, 5) for e in (102, 103, 104)]
            + [(uid(1), uid(105))],
        )
        await conn.execute(
            "UPDATE pg_temp.memory_units SET updated_at = '2020-01-01' WHERE id = $1",
            uid(4),
        )

        async def expand(seed, fact_type, query="pg0"):
            return await entity_expansion.expand_weighted_entities(
                conn,
                [uid(seed)],
                fact_type,
                10,
                1,
                query=query,
                embedding="[1,0]",
                tags=["scope:visible"],
                tags_match="any_strict",
                tag_groups=None,
                window=UpdatedWindow(datetime(2025, 1, 1, tzinfo=UTC), None, 7),
            )

        raw = await expand(1, "world")
        assert [(row["id"], row["score"]) for row in raw] == [(uid(3), 1.0)]
        assert not await expand(1, "world", "database")
        observations = await expand(50, "observation")
        assert [(row["id"], row["score"]) for row in observations] == [(uid(51), 1.0)]
        prefixed = await expand(50, "observation", "WindowsServer pg0")
        assert [(row["id"], row["score"]) for row in prefixed] == [(uid(51), 1.0)]
        explicit = await expand(50, "observation", "Windows: pg0")
        assert {row["id"]: row["score"] for row in explicit} == {uid(51): 1.0, uid(53): 0.25}
    finally:
        await conn.close()
