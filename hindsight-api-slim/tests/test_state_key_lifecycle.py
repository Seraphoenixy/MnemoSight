"""Tests for Retain state_key normalization, Consolidation state-key recall/invalidation, and Dream state bridging."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hindsight_api.engine.consolidation.consolidator import (
    _augment_recalls_with_state_key,
    _invalidate_superseded_state_facts,
)
from hindsight_api.engine.dream.models import ScannedUnit
from hindsight_api.engine.dream.scanner import DreamScanner
from hindsight_api.engine.memories import StoredMemory
from hindsight_api.engine.response_models import MemoryFact, RecallResult
from hindsight_api.engine.retain.fact_extraction import (
    Fact,
    _merged_fact_metadata,
    _normalize_state_key,
)


def test_normalize_state_key_and_metadata_merge():
    assert _normalize_state_key("  Repo:MnemoSight:Workspace Status  ") == "repo:mnemosight:workspace_status"
    assert _normalize_state_key("N/A") is None
    assert _normalize_state_key("null") is None
    assert _normalize_state_key("") is None
    assert _normalize_state_key(None) is None

    fact_with_state = Fact(
        fact="Workspace has uncommitted changes",
        fact_type="world",
        state_key="repo:mnemosight:workspace_status",
    )
    base_meta = {"source": "agent"}
    merged = _merged_fact_metadata(base_meta, fact_with_state)
    assert merged == {"source": "agent", "state_key": "repo:mnemosight:workspace_status"}
    assert base_meta == {"source": "agent"}

    fact_without_state = Fact(fact="Deployed to cn", fact_type="world")
    assert _merged_fact_metadata(base_meta, fact_without_state) == {"source": "agent"}


@pytest.mark.asyncio
async def test_augment_recalls_with_state_key_promotes_matching_observation(monkeypatch):
    obs_other = MemoryFact(id="00000000-0000-0000-0000-000000000001", text="Other obs", fact_type="observation")
    obs_state = StoredMemory(
        unit_id="00000000-0000-0000-0000-000000000002",
        text="Workspace changes are uncommitted",
        fact_type="observation",
        context=None,
        occurred_start=None,
        occurred_end=None,
        mentioned_at=datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
        document_id=None,
        chunk_id=None,
        tags=["project:mnemosight"],
        metadata={},
        source_memory_ids=["00000000-0000-0000-0000-000000000010"],
        proof_count=1,
    )

    fake_store = SimpleNamespace(find_observations_by_state_key=AsyncMock(return_value=[obs_state]))
    monkeypatch.setattr("hindsight_api.engine.consolidation.consolidator.get_memories", lambda: fake_store)

    class _DummyConnCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(
        "hindsight_api.engine.consolidation.consolidator.acquire_with_retry", lambda pool: _DummyConnCtx()
    )

    recall_res = RecallResult(results=[obs_other])
    memories = [
        {
            "id": "00000000-0000-0000-0000-000000000020",
            "text": "Fix code is committed",
            "tags": ["project:mnemosight"],
            "metadata": {"state_key": "repo:mnemosight:workspace_status"},
        }
    ]
    await _augment_recalls_with_state_key(
        pool=object(),
        bank_id="bank-1",
        memories=memories,
        per_fact_recalls=[recall_res],
        observation_scope_tags=None,
    )
    assert [o.id for o in recall_res.results] == [
        "00000000-0000-0000-0000-000000000002",
        "00000000-0000-0000-0000-000000000001",
    ]


@pytest.mark.asyncio
async def test_invalidate_superseded_state_facts_archives_older_facts():
    old_id = "00000000-0000-0000-0000-000000000010"
    new_id = "00000000-0000-0000-0000-000000000020"
    fake_store = SimpleNamespace(
        find_superseded_state_facts=AsyncMock(return_value=[old_id]),
        invalidate_memory=AsyncMock(return_value=True),
    )
    invalidated = await _invalidate_superseded_state_facts(
        conn=object(),
        store=fake_store,
        bank_id="bank-1",
        source_mems=[{"id": new_id, "metadata": {"state_key": "repo:mnemosight:workspace_status"}}],
        older_than=datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        scope_tags=["project:mnemosight"],
    )
    assert invalidated == {old_id}
    fake_store.invalidate_memory.assert_awaited_once()


def test_dream_scanner_bridges_entity_state_updates_at_lower_similarity():
    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    # Cosine similarity between [1, 0, 0] and [0.55, 0.835, 0] is 0.55 (between 0.45 and 0.70)
    u1 = ScannedUnit(
        id="00000000-0000-0000-0000-000000000001",
        bank_id="bank-1",
        fact_type="world",
        text="MnemoSight cn deployment has uncommitted code in workspace",
        context=None,
        tags=["project:mnemosight"],
        proof_count=1,
        recall_count=0,
        source_memory_ids=[],
        occurred_start=None,
        occurred_end=None,
        mentioned_at=t0,
        created_at=t0,
        last_recalled_at=None,
        embedding=[1.0, 0.0, 0.0],
        entity_names=["MnemoSight", "cn"],
    )
    u2 = ScannedUnit(
        id="00000000-0000-0000-0000-000000000002",
        bank_id="bank-1",
        fact_type="world",
        text="MnemoSight cn workspace code committed",
        context=None,
        tags=["project:mnemosight"],
        proof_count=1,
        recall_count=0,
        source_memory_ids=[],
        occurred_start=None,
        occurred_end=None,
        mentioned_at=t1,
        created_at=t1,
        last_recalled_at=None,
        embedding=[0.55, 0.83516465, 0.0],
        entity_names=["MnemoSight", "cn"],
    )
    assert DreamScanner().scan_redundant_clusters([u1, u2]) == []
    u1.state_key = u2.state_key = "repo:mnemosight:workspace_status"
    clusters = DreamScanner().scan_redundant_clusters([u1, u2])
    assert len(clusters) == 1
    assert {u.id for u in clusters[0].units} == {u1.id, u2.id}
