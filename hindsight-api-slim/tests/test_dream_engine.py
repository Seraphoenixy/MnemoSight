"""Unit tests for the Dream engine (scanner, adjudicator, models)."""

import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from hindsight_api.engine.dream import _pairwise, orchestrator
from hindsight_api.engine.dream.adjudicator import DreamAdjudicator
from hindsight_api.engine.dream.models import (
    DecayBatchDecision,
    DecayDecisionItem,
    DreamMode,
    ManagedSkillRecord,
    MergeDecision,
    RulePromotionCandidate,
    ScannedUnit,
    SkillEvolutionDecision,
    compute_proposal_fingerprint,
)
from hindsight_api.engine.dream.scanner import DreamScanner


async def test_dream_runs_pairwise_scans_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    loop_thread = threading.get_ident()
    scans: list[str] = []

    def scan_redundant(*args, **kwargs) -> list:
        assert threading.get_ident() != loop_thread
        scans.append("redundant")
        return []

    def scan_procedural(*args, **kwargs) -> list:
        assert threading.get_ident() != loop_thread
        scans.append("procedural")
        return []

    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = SimpleNamespace(
        execute=AsyncMock(), fetch=AsyncMock(return_value=[])
    )
    engine = SimpleNamespace(_pool=pool, _llm_config=None)
    monkeypatch.setattr(orchestrator, "gc_expired_dream_proposals", AsyncMock())
    monkeypatch.setattr(orchestrator, "load_bank_units", AsyncMock(return_value=[]))
    monkeypatch.setattr(orchestrator, "load_managed_skills", AsyncMock(return_value=[]))
    monkeypatch.setattr(DreamScanner, "scan_redundant_clusters", scan_redundant)
    monkeypatch.setattr(DreamScanner, "scan_procedural_clusters", scan_procedural)

    await orchestrator.run_dream_job(
        engine, "test-bank", modes=[DreamMode.COMPACT.value, DreamMode.PROMOTE_SKILLS.value], dry_run=True
    )

    assert scans == ["redundant", "procedural"]


def _make_unit(
    uid: str,
    text: str,
    *,
    fact_type: str = "observation",
    emb: list[float] | None = None,
    proof_count: int = 1,
    recall_count: int = 0,
    age_days: int = 10,
    entities: list[str] | None = None,
) -> ScannedUnit:
    created = datetime.now(UTC) - timedelta(days=age_days)
    return ScannedUnit(
        id=uid,
        bank_id="test-bank",
        fact_type=fact_type,
        text=text,
        context=None,
        tags=[],
        proof_count=proof_count,
        recall_count=recall_count,
        source_memory_ids=[],
        occurred_start=None,
        occurred_end=None,
        mentioned_at=None,
        created_at=created,
        last_recalled_at=None if recall_count == 0 else created,
        embedding=emb,
        entity_names=entities or [],
    )


def test_scanner_redundant_clusters_respects_type_and_similarity():
    scanner = DreamScanner()
    u1 = _make_unit("11111111-1111-1111-1111-111111111111", "Use port 9077 for API", emb=[1.0, 0.0, 0.0])
    u2 = _make_unit("22222222-2222-2222-2222-222222222222", "API runs on port 9077", emb=[0.99, 0.14, 0.0])
    u3 = _make_unit("33333333-3333-3333-3333-333333333333", "Unrelated fact", fact_type="world", emb=[1.0, 0.0, 0.0])
    u4 = _make_unit("44444444-4444-4444-4444-444444444444", "Different topic", emb=[0.0, 0.0, 1.0])

    clusters = scanner.scan_redundant_clusters([u1, u2, u3, u4], min_sim=0.80)
    assert len(clusters) == 1
    assert {u.id for u in clusters[0].units} == {u1.id, u2.id}


def test_scanner_decay_candidates_filters_recalled_and_observations():
    scanner = DreamScanner()
    old_unused = _make_unit(
        "a", "Temporary debug log", fact_type="experience", age_days=60, recall_count=0, proof_count=1
    )
    old_recalled = _make_unit("b", "Useful fix", fact_type="experience", age_days=60, recall_count=2, proof_count=1)
    old_obs = _make_unit("c", "Consolidated rule", fact_type="observation", age_days=60, recall_count=0, proof_count=1)
    recent = _make_unit("d", "Recent fact", fact_type="world", age_days=5, recall_count=0, proof_count=1)

    candidates = scanner.scan_decay_candidates([old_unused, old_recalled, old_obs, recent], min_age_days=45)
    assert [c.id for c in candidates] == ["a"]


def test_scanner_procedural_clusters_matches_existing_and_new_skills():
    scanner = DreamScanner()
    skill = ManagedSkillRecord(
        id="sk-1",
        bank_id="test-bank",
        slug="debug-codex-hooks",
        title="Debug Codex Hooks",
        trigger_description="Troubleshoot Codex Desktop hook failures",
        description_embedding=[1.0, 0.0, 0.0],
        content_markdown="---\nname: debug-codex-hooks\n---\n",
        target_scope="project",
        version=1,
        source_memory_ids=[],
    )
    e_match = _make_unit("e1", "Codex hook failed on Windows", fact_type="experience", emb=[0.98, 0.1, 0.0])
    e_new1 = _make_unit(
        "e2", "Run pg0 migration check", fact_type="experience", emb=[0.0, 1.0, 0.0], entities=["alembic"]
    )
    e_new2 = _make_unit(
        "e3", "Fix alembic oracle dialect", fact_type="experience", emb=[0.0, 0.99, 0.1], entities=["alembic"]
    )

    clusters = scanner.scan_procedural_clusters([e_match, e_new1, e_new2], [skill])
    assert len(clusters) == 2
    refine_cluster = next(c for c in clusters if c.matched_skill is not None)
    create_cluster = next(c for c in clusters if c.matched_skill is None)
    assert refine_cluster.matched_skill.slug == "debug-codex-hooks"
    assert [u.id for u in refine_cluster.units] == ["e1"]
    assert {u.id for u in create_cluster.units} == {"e2", "e3"}


def test_pairwise_candidates_match_reference_with_mixed_dimensions():
    vectors = [
        [1.0, 0.0],
        [0.8, 0.2],
        [0.0, 1.0],
        [1.0, 0.0, 0.0],
        [0.0, 0.0],
    ]
    groups = [1, 1, 0, 1, 1]
    left, right, similarities = _pairwise.candidate_pairs(vectors, groups, threshold=0.5)

    expected = []
    for i in range(len(vectors)):
        for j in range(i + 1, len(vectors)):
            if groups[i] != groups[j] or len(vectors[i]) != len(vectors[j]) or not vectors[i]:
                continue
            similarity = sum(a * b for a, b in zip(vectors[i], vectors[j]))
            if similarity >= 0.5:
                expected.append((i, j, similarity))

    assert list(zip(left.tolist(), right.tolist())) == [(i, j) for i, j, _ in expected]
    assert similarities.tolist() == pytest.approx([similarity for _, _, similarity in expected])


def test_pairwise_candidates_accept_numpy_rows():
    vectors = [
        np.array([1.0, 0.0]),
        np.array([0.8, 0.2]),
        np.array([0.0, 1.0]),
    ]
    left, right, similarities = _pairwise.candidate_pairs(vectors, [1, 1, 1], threshold=0.5)

    assert list(zip(left.tolist(), right.tolist())) == [(0, 1)]
    assert similarities.tolist() == pytest.approx([0.8])


def test_pairwise_python_fallback_matches_dispatch():
    vectors = [[1.0, 0.0], [0.8, 0.2], [0.0, 1.0]]
    fallback = _pairwise._candidate_pairs_python(vectors, [1, 1, 1], 0.5)
    dispatched = _pairwise.candidate_pairs(vectors, [1, 1, 1], threshold=0.5)

    assert fallback[0].tolist() == dispatched[0].tolist()
    assert fallback[1].tolist() == dispatched[1].tolist()
    assert fallback[2].tolist() == pytest.approx(dispatched[2].tolist())


def test_proposal_fingerprint_is_order_independent():
    fp1 = compute_proposal_fingerprint("MERGE_OBSERVATIONS", ["b", "a"])
    fp2 = compute_proposal_fingerprint("MERGE_OBSERVATIONS", ["a", "b"])
    assert fp1 == fp2


@pytest.mark.asyncio
async def test_adjudicator_respects_budget_and_parses_actions():
    class _FakeLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def call(self, *, messages, response_format, **kwargs):
            self.calls += 1
            if response_format is MergeDecision:
                parsed = MergeDecision(
                    action="merge",
                    confidence=0.95,
                    survivor_id="u1",
                    absorb_or_purge_ids=["u2"],
                    merged_text="Merged constraint",
                    rationale="Same rule",
                )
            elif response_format is DecayBatchDecision:
                parsed = DecayBatchDecision(
                    items=[DecayDecisionItem(unit_id="u3", decision="purge", confidence=0.9, rationale="noise")]
                )
            elif response_format is RulePromotionCandidate:
                parsed = RulePromotionCandidate(
                    should_promote=True,
                    confidence=0.88,
                    scope="project",
                    rule_content="Always run ruff before commit.",
                    rationale="High proof",
                )
            else:
                parsed = SkillEvolutionDecision(
                    action="create_skill",
                    confidence=0.9,
                    slug="run-migrations",
                    title="Run Migrations",
                    trigger_description="When adding Alembic migrations",
                    content_markdown="---\nname: run-migrations\ndescription: x\n---\n# Run",
                    absorb_source_ids=["e1"],
                    rationale="Repeated workflow",
                )
            return SimpleNamespace(content=parsed, usage=SimpleNamespace(input_tokens=10, output_tokens=5))

    llm = _FakeLLM()
    adj = DreamAdjudicator(llm, max_llm_calls=3)

    u1 = _make_unit("u1", "Rule A")
    u2 = _make_unit("u2", "Rule A dup")
    from hindsight_api.engine.dream.models import MemoryCluster

    m_dec = await adj.adjudicate_redundant_cluster(MemoryCluster(cluster_id="c1", kind="redundant", units=[u1, u2]))
    assert m_dec is not None and m_dec.action == "merge"

    d_dec = await adj.adjudicate_decay_batch([_make_unit("u3", "temp typo", fact_type="experience")])
    assert len(d_dec) == 1

    r_dec = await adj.adjudicate_rule_promotion(u1, [])
    assert r_dec is not None and r_dec.should_promote is True

    # Budget of 3 is now exhausted
    assert adj.budget_exhausted() is True
    s_dec = await adj.adjudicate_procedural_cluster(
        MemoryCluster(cluster_id="c2", kind="procedural", units=[_make_unit("e1", "step 1", fact_type="experience")]),
        [],
    )
    assert s_dec is None
    assert llm.calls == 3
