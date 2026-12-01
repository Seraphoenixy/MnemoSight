"""Tests for link quality guards: no semantic self-loops, label-entity exclusion, and project-scope isolation."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from hindsight_api.engine.db.ops_postgresql import PostgreSQLOps
from hindsight_api.engine.memories.pg import links as pg_links
from hindsight_api.engine.search.tags import are_project_scopes_compatible


def test_are_project_scopes_compatible():
    assert are_project_scopes_compatible(["project:a"], ["project:a"]) is True
    assert are_project_scopes_compatible(["project:a"], ["project:b"]) is False
    assert are_project_scopes_compatible(["project:a"], ["project:b", "scope:shared"]) is True
    assert are_project_scopes_compatible(["project:a"], []) is True
    assert are_project_scopes_compatible([], []) is True


def test_are_temporal_scopes_compatible():
    assert pg_links.are_temporal_scopes_compatible(["project:a"], ["project:a"]) is True
    assert pg_links.are_temporal_scopes_compatible(["project:a"], ["project:b"]) is False
    assert pg_links.are_temporal_scopes_compatible(["project:a"], ["project:b", "scope:shared"]) is False
    assert pg_links.are_temporal_scopes_compatible(["project:a"], ["scope:shared"]) is False
    assert pg_links.are_temporal_scopes_compatible(["scope:shared"], ["scope:shared"]) is True


def test_within_batch_temporal_links_isolates_disjoint_projects():
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    new_units = {
        "u1": (now, "world"),
        "u2": (now, "world"),
        "u3": (now, "world"),
    }
    unit_tags = {
        "u1": ["project:hindsight"],
        "u2": ["project:clash-halo"],
        "u3": ["project:hindsight"],
    }
    links = pg_links._within_batch_temporal_links(new_units, time_window_hours=24, unit_tags=unit_tags)
    pairs = {(lnk[0], lnk[1]) for lnk in links}
    assert ("u1", "u3") in pairs
    assert ("u3", "u1") in pairs
    assert ("u1", "u2") not in pairs
    assert ("u2", "u3") not in pairs


@pytest.mark.asyncio
async def test_compute_semantic_links_ann_filters_self_loops():
    uid = "11111111-1111-1111-1111-111111111111"
    other = "22222222-2222-2222-2222-222222222222"
    fake_rows = [
        {"from_id": uid, "to_id": uid, "similarity": 1.0},
        {"from_id": uid, "to_id": other, "similarity": 0.91},
    ]
    with patch.object(pg_links, "_ann_rows_pg", new=AsyncMock(return_value=fake_rows)):
        links = await pg_links.compute_semantic_links_ann(
            conn=object(),
            bank_id="bank-1",
            unit_ids=[uid],
            embeddings=[[0.1, 0.2]],
            threshold=0.7,
        )
    assert links == [(uid, other, "semantic", pytest.approx(0.91), None)]


def test_entity_expansion_cte_excludes_label_entities():
    ops = PostgreSQLOps()
    cte = ops.build_entity_expansion_cte(
        "memory_units",
        "unit_entities",
        per_entity_limit=20,
        window=SimpleNamespace(clause=lambda _alias: ""),
    )
    assert "COALESCE(e.entity_kind, 'regular') != 'label'" in cte


@pytest.mark.asyncio
async def test_create_temporal_links_batch_per_fact_enforces_window_and_cap():
    now = datetime(2026, 11, 29, 1, 0, tzinfo=timezone.utc)
    u0 = "00000000-0000-0000-0000-000000000000"
    u_in = "00000000-0000-0000-0000-000000000001"
    u_far = "00000000-0000-0000-0000-000000000002"

    ops = SimpleNamespace(
        fetch_unit_dates=AsyncMock(return_value=[{"id": u0, "event_date": now, "fact_type": "world"}]),
        fetch_temporal_neighbors=AsyncMock(
            return_value=[
                {"from_id": u0, "id": u_in, "time_diff_hours": 1.5},
                {"from_id": u0, "id": u_far, "time_diff_hours": 12.0},
            ]
        ),
    )

    inserted: list[tuple] = []

    async def fake_bulk_insert(_conn, links, bank_id="", ops=None):
        inserted.extend(links)

    with (
        patch.object(pg_links, "fetch_unit_tags_map", new=AsyncMock(return_value={u0: [], u_in: [], u_far: []})),
        patch.object(pg_links, "_bulk_insert_links", side_effect=fake_bulk_insert),
    ):
        count = await pg_links.create_temporal_links_batch_per_fact(
            conn=object(),
            bank_id="bank-1",
            unit_ids=[u0],
            ops=ops,
        )

    assert pg_links.MAX_TEMPORAL_LINKS_PER_UNIT == 4
    assert pg_links.DEFAULT_TEMPORAL_WINDOW_HOURS == 4
    assert count == 1
    assert len(inserted) == 1
    assert str(inserted[0][1]) == u_in


@pytest.mark.asyncio
async def test_ann_rows_pg_cross_links_world_and_experience_only():
    from contextlib import asynccontextmanager

    queries: list[tuple[str, str]] = []

    class FakeConn:
        @asynccontextmanager
        async def transaction(self):
            yield

        async def execute(self, *_args, **_kwargs):
            return None

        async def copy_records_to_table(self, *_args, **_kwargs):
            return None

        async def fetch(self, _sql, _bank_id, seed_type, target_type, _top_k):
            queries.append((seed_type, target_type))
            return []

    await pg_links._ann_rows_pg(
        FakeConn(),
        bank_id="bank-1",
        unit_ids=["u1", "u2"],
        embeddings=[[0.1, 0.2], [0.2, 0.3]],
        fact_types=["experience", "observation"],
        top_k=10,
    )
    assert ("experience", "experience") in queries
    assert ("experience", "world") in queries
    assert ("observation", "observation") in queries
    assert ("observation", "world") not in queries
    assert ("observation", "experience") not in queries
