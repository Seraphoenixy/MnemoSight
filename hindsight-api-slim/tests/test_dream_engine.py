"""Unit tests for the Dream engine (scanner, adjudicator, models)."""

import json
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import asyncpg
import numpy as np
import pytest

from hindsight_api.engine.dream import _pairwise, executor, orchestrator
from hindsight_api.engine.dream.adjudicator import DreamAdjudicator
from hindsight_api.engine.dream.models import (
    DecayBatchDecision,
    DecayDecisionItem,
    DreamMode,
    DreamScanCursor,
    ManagedSkillRecord,
    MergeDecision,
    RulePromotionCandidate,
    ScannedUnit,
    SkillEvidence,
    SkillEvidenceQuote,
    SkillEvolutionDecision,
    SupersessionEvidence,
    compute_proposal_fingerprint,
)
from hindsight_api.engine.dream.queries import list_dream_proposals, list_dream_runs
from hindsight_api.engine.dream.scanner import DreamScanner, load_managed_skills
from hindsight_api.engine.dream.skills import get_managed_skill_bundle, list_managed_skills
from hindsight_api.engine.memories import postgres
from hindsight_api.engine.memories.pg.dream import load_dream_neighborhood, load_dream_units
from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.models import RequestContext


@pytest.mark.parametrize("sources", ['["source-1"]', ["source-1"]])
async def test_load_managed_skills_reads_source_memory_ids(sources):
    now = datetime.now(UTC)
    row = {
        "id": "skill-1",
        "bank_id": "bank",
        "slug": "example",
        "title": "Example",
        "trigger_description": "Example trigger",
        "description_embedding": None,
        "content_markdown": "Example content",
        "target_scope": "project",
        "project_id": "project",
        "version": 1,
        "source_memory_ids": sources,
        "created_at": now,
        "updated_at": now,
    }
    conn = SimpleNamespace(fetch=AsyncMock(return_value=[row]))

    skills = await load_managed_skills(conn, "bank")

    assert skills[0].source_memory_ids == ["source-1"]
    assert conn.fetch.await_args.args[1] == "bank"


async def test_record_recall_hits_reaches_postgres_write(monkeypatch):
    conn = SimpleNamespace(execute=AsyncMock())
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    monkeypatch.setattr("hindsight_api.engine.memories.get_memories", lambda: postgres.PostgresMemories({}))
    memory_id = uuid4()

    await MemoryEngine._record_recall_hits_quietly(SimpleNamespace(_pool=pool), "bank", [str(memory_id)])

    conn.execute.assert_awaited_once()
    sql, bank_id, ids = conn.execute.await_args.args
    assert "recall_count = recall_count + 1" in sql
    assert "last_recalled_at = now()" in sql
    assert "WHERE bank_id = $1" in sql
    assert (bank_id, ids) == ("bank", [memory_id])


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
        execute=AsyncMock(), fetch=AsyncMock(return_value=[]), fetchval=AsyncMock(return_value=None)
    )
    engine = SimpleNamespace(_pool=pool, _llm_config=None)
    monkeypatch.setattr(orchestrator, "gc_expired_dream_proposals", AsyncMock())
    monkeypatch.setattr(orchestrator, "load_bank_units", AsyncMock(return_value=[]))
    monkeypatch.setattr(orchestrator, "load_managed_skills", AsyncMock(return_value=[]))
    monkeypatch.setattr(DreamScanner, "scan_linked_redundant_clusters", scan_redundant)
    monkeypatch.setattr(DreamScanner, "scan_procedural_clusters", scan_procedural)

    await orchestrator.run_dream_job(
        engine, "test-bank", modes=[DreamMode.COMPACT.value, DreamMode.PROMOTE_SKILLS.value], dry_run=True
    )

    assert scans == ["redundant", "procedural"]


async def test_pending_rule_source_is_deduplicated_before_model_call(monkeypatch: pytest.MonkeyPatch) -> None:
    unit = _make_unit("a", "A global behavior from project evidence", proof_count=3, recall_count=4)
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = SimpleNamespace(
        execute=AsyncMock(),
        fetchval=AsyncMock(return_value=None),
        fetch=AsyncMock(
            return_value=[
                {
                    "proposal_fingerprint": "legacy-fingerprint-with-different-wording",
                    "status": "pending",
                    "action_type": "PROMOTE_RULE",
                    "source_memory_ids": ["a"],
                    "payload": {"rule_content": "Existing recommendation"},
                }
            ]
        ),
    )
    model_call = AsyncMock()
    engine = SimpleNamespace(_pool=pool, _llm_config=SimpleNamespace(call=model_call))
    monkeypatch.setattr(orchestrator, "load_bank_units", AsyncMock(return_value=[unit]))
    result = await orchestrator.run_dream_job(engine, "test-bank", modes=["promote_rules"], dry_run=True)
    assert result["stats"]["proposals_created"] == 0
    model_call.assert_not_awaited()


async def test_compact_reuses_unchanged_judgment_and_finds_old_state(pg0_db_url: str) -> None:
    conn = await asyncpg.connect(pg0_db_url)
    transaction = conn.transaction()
    await transaction.start()
    try:
        bank = f"dream-{uuid4()}"
        await conn.execute("INSERT INTO banks (bank_id) VALUES ($1)", bank)
        old, new = [
            await conn.fetchval(
                """
                INSERT INTO memory_units (bank_id, text, fact_type, tags, metadata, updated_at, mentioned_at)
                VALUES ($1, $2, 'world', ARRAY['project:alpha'], '{"state_key":"app:prod:port"}'::jsonb,
                            now() + ($3::int * interval '1 day'), now() + ($3::int * interval '1 day')) RETURNING id::text
                """,
                bank,
                text,
                days,
            )
            for text, days in (("Production port was 8080", -60), ("Production port is 443", 0))
        ]
        neighbor = await load_dream_neighborhood(conn, bank_id=bank, project_id=None, cursor=None, limit=3)
        assert neighbor.neighbors[new][old] == ["state"]
        pool = MagicMock()
        pool.acquire.return_value.__aenter__.return_value = conn
        model_call = AsyncMock(
            return_value=SimpleNamespace(
                content=MergeDecision(action="keep_separate", confidence=0.9, rationale="Different conditions"),
            )
        )
        engine = SimpleNamespace(_pool=pool, _llm_config=SimpleNamespace(call=model_call), embeddings=None)
        first = await orchestrator.run_dream_job(engine, bank, modes=["compact"])
        assert first["stats"]["llm_calls"] == 1
        second = await orchestrator.run_dream_job(engine, bank, modes=["compact"])
        assert second["stats"]["compact_seeds"] == second["stats"]["llm_calls"] == 0
        # Force a repeat scan to exercise the decision cache separately from the cursor.
        await conn.execute(
            "UPDATE dream_runs SET stats = stats #- '{phase_progress,compact,cursor}' WHERE bank_id = $1 AND id = $2::uuid",
            bank,
            second["run_id"],
        )
        repeat = await orchestrator.run_dream_job(engine, bank, modes=["compact"])
        assert repeat["stats"]["compact_cache_hits"] == 1
        await conn.execute(
            "UPDATE memory_units SET text = 'Confirmed 443', updated_at = now() + interval '1 second' WHERE id = $1::uuid",
            new,
        )
        model_call.return_value = SimpleNamespace(
            content=MergeDecision(
                action="supersede",
                confidence=0.91,
                survivor_id=new,
                absorb_or_purge_ids=[old],
                merged_text="Production port changed from 8080 to 443.",
                rationale="Confirmed replacement",
                supersession_evidence=[
                    SupersessionEvidence(
                        old_id=old,
                        old_quote="Production port was 8080",
                        replacement_quote="Confirmed 443",
                    )
                ],
            )
        )
        after_edit = await orchestrator.run_dream_job(engine, bank, modes=["compact"])
        assert after_edit["stats"]["compact_seeds"] == after_edit["stats"]["llm_calls"] == 1
        assert old in model_call.await_args.kwargs["messages"][1]["content"]
        outcome = await executor.apply_dream_proposals(engine, bank, after_edit["proposals"])
        assert outcome["archived_memories"] == 1 and outcome["purged_memories"] == 0
        assert await conn.fetchval("SELECT text FROM invalidated_memory_units WHERE id = $1::uuid", old)
        assert await conn.fetchval("SELECT text FROM memory_units WHERE id = $1::uuid", old) is None
    finally:
        await transaction.rollback()
        await conn.close()


async def test_observation_merge_transfers_live_sources(pg0_db_url: str) -> None:
    conn = await asyncpg.connect(pg0_db_url)
    transaction = conn.transaction()
    await transaction.start()
    try:
        bank = f"dream-{uuid4()}"
        await conn.execute("INSERT INTO banks (bank_id) VALUES ($1)", bank)
        source_ids = [
            await conn.fetchval(
                "INSERT INTO memory_units (bank_id, text, fact_type) VALUES ($1, $2, 'world') RETURNING id",
                bank,
                f"evidence {number}",
            )
            for number in range(3)
        ]
        survivor, absorbed = [
            await conn.fetchval(
                """
            INSERT INTO memory_units (bank_id, text, fact_type, source_memory_ids, proof_count)
            VALUES ($1, $2, 'observation', $3::uuid[], cardinality($3::uuid[])) RETURNING id::text
            """,
                bank,
                f"observation {number}",
                sources,
            )
            for number, sources in enumerate((source_ids[:1], source_ids[1:]))
        ]
        from hindsight_api.engine.memories.pg.dream import rewrite_dream_unit_text

        await rewrite_dream_unit_text(
            conn,
            bank_id=bank,
            unit_id=survivor,
            new_text="Merged observation",
            absorbed_ids=[absorbed],
        )
        row = await conn.fetchrow(
            "SELECT text, source_memory_ids, proof_count FROM memory_units WHERE id = $1::uuid", survivor
        )
        assert row["text"] == "Merged observation"
        assert set(row["source_memory_ids"]) == set(source_ids)
        assert row["proof_count"] == 3
    finally:
        await transaction.rollback()
        await conn.close()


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
    tags: list[str] | None = None,
) -> ScannedUnit:
    created = datetime.now(UTC) - timedelta(days=age_days)
    return ScannedUnit(
        id=uid,
        bank_id="test-bank",
        fact_type=fact_type,
        text=text,
        context=None,
        tags=tags or [],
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


def test_cross_project_evidence_can_form_skill_cluster_but_cannot_form_destructive_cluster():
    scanner = DreamScanner()
    left = _make_unit("a", "Portable procedure", fact_type="experience", emb=[1.0], tags=["project:alpha"])
    right = _make_unit("b", "Portable procedure", fact_type="experience", emb=[1.0], tags=["project:beta"])
    ambiguous = _make_unit(
        "c", "Multiple project tags", fact_type="experience", emb=[1.0], tags=["project:alpha", "project:beta"]
    )
    assert scanner.scan_redundant_clusters([left, right, ambiguous]) == []
    assert scanner.scan_procedural_clusters([left, right, ambiguous], []) == []
    clusters = scanner.scan_procedural_clusters([left, right, ambiguous], [], cross_projects=True)
    assert len(clusters) == 1
    assert {unit.id for unit in clusters[0].units} == {"a", "b"}


async def test_dream_store_prune_window_reaches_old_records_and_project_filter(pg0_db_url: str) -> None:
    conn = await asyncpg.connect(pg0_db_url)
    transaction = conn.transaction()
    await transaction.start()
    try:
        bank = f"dream-{uuid4()}"
        await conn.execute("INSERT INTO banks (bank_id) VALUES ($1)", bank)
        await conn.execute(
            """
            INSERT INTO memory_units (bank_id, text, created_at, tags, observation_scopes)
            VALUES ($1, 'recent', now(), ARRAY['project:alpha'], NULL),
                   ($1, 'old alpha', now() - interval '60 days', ARRAY[]::text[], '[["project:alpha"]]'),
                   ($1, 'old beta', now() - interval '70 days', ARRAY['project:beta'], NULL)
            """,
            bank,
        )
        current = await load_dream_units(conn, bank_id=bank, limit=1)
        assert [row["text"] for row in current] == ["recent"]
        old = await load_dream_units(conn, bank_id=bank, prune=True, limit=1)
        assert [row["text"] for row in old] == ["old beta"]
        cursor = DreamScanCursor(created_at=old[0]["created_at"], id=old[0]["id"])
        rest = await load_dream_units(conn, bank_id=bank, prune=True, cursor=cursor)
        assert [row["text"] for row in rest] == ["old alpha"]
        alpha = await load_dream_units(conn, bank_id=bank, project_id="alpha")
        assert [row["text"] for row in alpha] == ["recent", "old alpha"]
    finally:
        await transaction.rollback()
        await conn.close()


@pytest.mark.parametrize("second_project", ["alpha", "beta"])
async def test_global_skill_requires_distinct_origin_projects(pg0_db_url: str, second_project: str) -> None:
    conn = await asyncpg.connect(pg0_db_url)
    transaction = conn.transaction()
    await transaction.start()
    try:
        bank = f"dream-{uuid4()}"
        await conn.execute("INSERT INTO banks (bank_id) VALUES ($1)", bank)
        await conn.execute("INSERT INTO documents (id, bank_id) VALUES ('case-0', $1), ('case-1', $1)", bank)
        source_ids = [
            await conn.fetchval(
                """
                INSERT INTO memory_units (bank_id, text, tags, fact_type, embedding, document_id)
                VALUES ($1, $2, ARRAY[$3::varchar], 'experience', $4::vector, $5) RETURNING id::text
                """,
                bank,
                f"Collect a reproducible error report in {project}",
                f"project:{project}",
                json.dumps([1.0] + [0.0] * 383),
                f"case-{case_number}",
            )
            for case_number, project in enumerate(("alpha", second_project))
        ]
        decision = SkillEvolutionDecision(
            action="create_skill",
            target_scope="global",
            confidence=0.95,
            slug="collect-error-report",
            content_markdown="---\nname: collect-error-report\n---\nCollect the error and reproduction steps.",
            absorb_source_ids=source_ids,
            cases=[[source_id] for source_id in source_ids],
            evidence=[
                SkillEvidence(
                    claim="Collect the error and reproduction steps.",
                    source_ids=source_ids,
                    quotes=[
                        SkillEvidenceQuote(source_id=source_id, quote="Collect a reproducible error report")
                        for source_id in source_ids
                    ],
                )
            ],
        )
        pool = MagicMock()
        pool.acquire.return_value.__aenter__.return_value = conn
        engine = SimpleNamespace(
            _pool=pool,
            _llm_config=SimpleNamespace(call=AsyncMock(return_value=SimpleNamespace(content=decision))),
            _authenticate_tenant=AsyncMock(),
            _get_backend=AsyncMock(return_value=pool),
            embeddings=None,
        )
        result = await orchestrator.run_dream_job(engine, bank, modes=["promote_skills"])
        assert result["stats"]["skill_proposals_count"] == 1
        rc = RequestContext(internal=True)
        runs = await list_dream_runs(engine, bank_id=bank, limit=20, request_context=rc)
        assert runs["runs"][0]["id"] == result["run_id"]
        for action_type, expected in ((None, result["proposals"]), ("PRUNE", [])):
            proposals = await list_dream_proposals(
                engine,
                bank_id=bank,
                limit=20,
                status="pending",
                action_type=action_type,
                offset=0,
                request_context=rc,
            )
            assert [proposal["id"] for proposal in proposals["proposals"]] == expected
        applied = await executor.apply_dream_proposals(engine, bank, result["proposals"])
        assert applied["applied"] == result["proposals"]
        assert applied["purged_memories"] == 0
        assert await conn.fetchval("SELECT count(*) FROM memory_units WHERE bank_id = $1", bank) == 2
        if second_project == "alpha":
            project_bundle = await get_managed_skill_bundle(
                engine,
                bank_id=bank,
                slug=decision.slug,
                project_id="alpha",
                request_context=rc,
            )
            assert project_bundle and project_bundle.target_scope == "project"
            assert (
                await get_managed_skill_bundle(
                    engine,
                    bank_id=bank,
                    slug=decision.slug,
                    project_id=None,
                    request_context=rc,
                )
                is None
            )
            return

        await conn.execute(
            """
            INSERT INTO managed_skills (bank_id, slug, title, trigger_description, content_markdown,
                                        target_scope, project_id)
            VALUES ($1, $2, 'Project variant', 'Within alpha', 'alpha procedure', 'project', 'alpha'),
                   ($1, 'legacy', 'Unknown owner', 'Legacy', 'legacy procedure', 'project', NULL)
            """,
            bank,
            decision.slug,
        )
        for project, expected_count in (("alpha", 2), ("beta", 1), (None, 1)):
            page = await list_managed_skills(
                engine,
                bank_id=bank,
                project_id=project,
                include_all=False,
                limit=20,
                offset=0,
                request_context=rc,
            )
            assert page.total == expected_count
        bundle = await get_managed_skill_bundle(
            engine,
            bank_id=bank,
            slug=decision.slug,
            project_id=None,
            request_context=rc,
        )
        assert bundle is not None and bundle.target_scope == "global"
        project_bundle = await get_managed_skill_bundle(
            engine,
            bank_id=bank,
            slug=decision.slug,
            project_id="alpha",
            request_context=rc,
        )
        assert project_bundle is not None and project_bundle.content_markdown == "alpha procedure"
    finally:
        await transaction.rollback()
        await conn.close()


@pytest.mark.parametrize(
    ("missing", "edited", "different_project", "reason"),
    [
        (True, False, False, "sources_missing"),
        (False, True, False, "sources_changed"),
        (False, False, True, "scope_changed"),
    ],
)
async def test_apply_checks_all_reviewed_sources_before_rewriting(
    monkeypatch: pytest.MonkeyPatch, missing: bool, edited: bool, different_project: bool, reason: str
) -> None:
    left = _make_unit("a", "Original", tags=["project:alpha"])
    right = _make_unit("b", "Duplicate", tags=["project:beta" if different_project else "project:alpha"])
    snapshots = [left.to_snapshot(), right.to_snapshot()]
    current = [dict(unit.to_snapshot(), project_id=None, observation_scopes=None) for unit in (left, right)]
    if missing:
        current.pop()
    elif edited:
        current[1]["text"] = "Edited after the proposal was generated"
    store = SimpleNamespace(lock_dream_sources=AsyncMock(return_value=current), delete_memories=AsyncMock())
    monkeypatch.setattr(executor, "get_memories", lambda: store)
    pool = MagicMock()
    conn = pool.acquire.return_value.__aenter__.return_value
    conn.transaction = MagicMock()
    conn.fetchrow = AsyncMock(
        return_value={
            "action_type": "MERGE_OBSERVATIONS",
            "status": "pending",
            "source_memory_ids": ["a", "b"],
            "source_snapshot": snapshots,
            "payload": {"survivor_id": "a", "absorb_or_purge_ids": ["b"], "merged_text": "Combined"},
            "expires_at": datetime.now(UTC) + timedelta(days=1),
        }
    )
    conn.execute = AsyncMock()
    result = await executor.apply_dream_proposals(SimpleNamespace(_pool=pool), "test-bank", ["proposal"])
    assert result["applied"] == []
    assert result["skipped"] == [{"id": "proposal", "reason": reason}]
    assert "SET status = 'expired'" in conn.execute.await_args.args[0]
    store.delete_memories.assert_not_awaited()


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


def test_scanner_work_log_candidates_catches_ephemeral_receipts_and_keeps_decisions():
    scanner = DreamScanner()
    work_log_cn = _make_unit(
        "wl1", "今天合并了代码并重启了服务端，测试全部通过", fact_type="experience", age_days=2, recall_count=3, proof_count=1
    )
    work_log_en = _make_unit(
        "wl2", "Deployed build and ran unit tests; tests passed.", fact_type="world", age_days=3, recall_count=1, proof_count=1
    )
    decision_with_deploy = _make_unit(
        "keep1",
        "更新了服务端超时配置；因为默认 60s 触发重试叠加，约定阈值设为 180s",
        fact_type="world",
        age_days=3,
        recall_count=0,
        proof_count=1,
    )
    too_fresh = _make_unit("fresh", "今天合并了代码", fact_type="experience", age_days=0, recall_count=0, proof_count=1)
    obs = _make_unit("obs", "今天更新了服务", fact_type="observation", age_days=5, recall_count=0, proof_count=1)

    candidates = scanner.scan_work_log_candidates(
        [work_log_cn, work_log_en, decision_with_deploy, too_fresh, obs], min_age_days=1
    )
    assert {c.id for c in candidates} == {"wl1", "wl2"}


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
        project_id="repo",
        version=1,
        source_memory_ids=[],
    )
    e_match = _make_unit(
        "e1", "Codex hook failed on Windows", fact_type="experience", emb=[0.98, 0.1, 0.0], tags=["project:repo"]
    )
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
                    scope="global",
                    rule_content="Always run ruff before commit.",
                    source_quote="Rule A",
                    rationale="High proof",
                )
            else:
                parsed = SkillEvolutionDecision(
                    action="create_skill",
                    target_scope="global",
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
