"""Dream orchestrator: coordinates scanning, LLM adjudication, proposal storage, and optional auto-apply."""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Any

from ...models import RequestContext
from ..memories import get_memories
from ..schema import fq_table
from ..working_rules import WorkingRulesService
from .adjudicator import DreamAdjudicator
from .executor import apply_dream_proposals, gc_expired_dream_proposals
from .json_fields import parse_json_field
from .models import (
    DreamActionType,
    DreamMode,
    DreamNeighborhood,
    DreamPhaseProgress,
    DreamRunStats,
    DreamScanCursor,
    ScannedUnit,
    compute_proposal_fingerprint,
)
from .scanner import DreamScanner, load_bank_units, load_managed_skills

logger = logging.getLogger(__name__)

_PRUNE_LIMIT = 40
_COMPACT_SEED_LIMIT = 32
_COMPACT_RESCAN_INTERVAL = timedelta(days=30)
_COMPACT_POLICY = "linked-compact-2"


async def _scan_window(conn: Any, bank_id: str, project_id: str | None, *, phase: str) -> list[ScannedUnit]:
    """Resume a completed window for this scope. One empty window wraps back to the start."""
    prune = phase == DreamMode.PRUNE
    previous = await conn.fetchval(
        f"""
        SELECT stats -> 'phase_windows' -> $3::text FROM {fq_table("dream_runs")}
        WHERE bank_id = $1 AND status = 'completed' AND NOT dry_run AND stats -> 'phase_windows' ? $3::text
          AND (stats ->> 'project_id') IS NOT DISTINCT FROM $2::text
        ORDER BY completed_at DESC, id DESC LIMIT 1
        """,
        bank_id,
        project_id,
        phase,
    )
    position = parse_json_field(previous, None)
    cursor = DreamScanCursor.model_validate(position) if position else None
    limit = _PRUNE_LIMIT + 1
    store = get_memories()
    units = await load_bank_units(store, conn, bank_id, limit, project_id=project_id, cursor=cursor, prune=prune)
    if not units and cursor:
        units = await load_bank_units(store, conn, bank_id, limit, project_id=project_id, prune=prune)
    return units


async def _phase_progress(
    conn: Any,
    bank_id: str,
    project_id: str | None,
    phase: DreamMode,
    policy: str,
) -> DreamPhaseProgress:
    previous = parse_json_field(
        await conn.fetchval(
            f"""
        SELECT stats -> 'phase_progress' -> $3::text FROM {fq_table("dream_runs")}
        WHERE bank_id = $1 AND status = 'completed' AND NOT dry_run AND stats -> 'phase_progress' ? $3::text
          AND (stats ->> 'project_id') IS NOT DISTINCT FROM $2::text
        ORDER BY completed_at DESC, id DESC LIMIT 1
        """,
            bank_id,
            project_id,
            phase,
        ),
        {},
    )
    progress = DreamPhaseProgress.model_validate(previous)
    if progress.policy != policy or (
        progress.last_sweep_at and datetime.now(UTC) >= progress.last_sweep_at + _COMPACT_RESCAN_INTERVAL
    ):
        return DreamPhaseProgress(policy=policy)
    return progress


def _record_progress(progress: DreamPhaseProgress, seeds: list[DreamScanCursor], *, evaluated: bool) -> None:
    if not seeds and progress.last_sweep_at is None:
        progress.last_sweep_at = datetime.now(UTC)
    elif seeds and evaluated:
        progress.cursor = seeds[-1]
        progress.attempts.clear()
        progress.partial_judgments.clear()


async def _hydrate_neighbors(conn: Any, bank_id: str, project_id: str | None, neighborhood: DreamNeighborhood):
    ids = sorted(
        {unit_id for seed_id, edges in neighborhood.neighbors.items() if edges for unit_id in (seed_id, *edges)}
    )
    return (
        await load_bank_units(
            get_memories(),
            conn,
            bank_id,
            len(ids),
            project_id=project_id,
            unit_ids=ids,
        )
        if ids
        else []
    )


def _compact_judgment_key(units: list[ScannedUnit], model: Any) -> str:
    evidence = []
    for unit in sorted(units, key=lambda item: item.id):
        snapshot = unit.to_snapshot()
        snapshot.pop("recall_count")
        snapshot.update(
            {
                "occurred_start": str(unit.occurred_start),
                "occurred_end": str(unit.occurred_end),
                "mentioned_at": str(unit.mentioned_at),
                "entities": sorted(unit.entity_names),
            }
        )
        evidence.append(snapshot)
    return compute_proposal_fingerprint(
        _COMPACT_POLICY,
        [unit.id for unit in units],
        extra=json.dumps(
            {
                "provider": getattr(model, "provider", None),
                "model": getattr(model, "model", None),
                "evidence": evidence,
            },
            sort_keys=True,
        ),
    )


def _touched_sources(action_type: str, payload: dict[str, Any]) -> set[str]:
    if action_type in (DreamActionType.MERGE_OBSERVATIONS, DreamActionType.SUPERSEDE_AND_PURGE):
        return {str(uid) for uid in [payload.get("survivor_id"), *payload.get("absorb_or_purge_ids", [])] if uid}
    if action_type == DreamActionType.DECAY_PURGE:
        return set(payload.get("purge_ids", []))
    if action_type in (DreamActionType.CREATE_SKILL, DreamActionType.REFINE_SKILL):
        return set(payload.get("absorb_source_ids", []))
    return set()


async def run_dream_job(
    memory_engine: Any,
    bank_id: str,
    *,
    operation_id: str | None = None,
    modes: list[str] | None = None,
    dry_run: bool = False,
    auto_apply_high_confidence: bool = False,
    max_llm_calls: int = 30,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Execute a full Dream consolidation pass on a single memory bank."""
    active_modes = set(modes or [m.value for m in DreamMode])
    run_id = str(uuid.uuid4())
    stats = DreamRunStats(project_id=project_id)

    dr = fq_table("dream_runs")
    dp = fq_table("dream_proposals")

    # Garbage-collect expired snapshots first
    if not dry_run:
        await gc_expired_dream_proposals(memory_engine, bank_id=bank_id)
        async with memory_engine._pool.acquire() as conn:
            await conn.execute(
                f"""
                UPDATE {dp} SET status = 'expired', resolved_at = now()
                WHERE bank_id = $1 AND status = 'pending' AND (
                    (action_type = 'SUPERSEDE_AND_PURGE' AND NOT payload ? 'supersession_evidence')
                    OR (action_type IN ('CREATE_SKILL', 'REFINE_SKILL') AND NOT payload ? 'evidence')
                    OR (action_type = 'PROMOTE_RULE' AND NOT payload ? 'source_quote')
                )
                """,
                bank_id,
            )

    async with memory_engine._pool.acquire() as conn:
        await conn.execute(
            f"""
            INSERT INTO {dr} (id, bank_id, operation_id, status, modes, dry_run, stats)
            VALUES ($1::uuid, $2, $3::uuid, 'running', $4::jsonb, $5, $6::jsonb)
            """,
            run_id,
            bank_id,
            operation_id,
            json.dumps(sorted(active_modes)),
            dry_run,
            stats.model_dump_json(),
        )

    try:
        read_started = perf_counter()
        async with memory_engine._pool.acquire() as conn:
            model = memory_engine._llm_config
            model_id = f"{getattr(model, 'provider', '')}:{getattr(model, 'model', '')}"
            for phase, version in (
                (DreamMode.COMPACT, _COMPACT_POLICY),
                (DreamMode.PROMOTE_RULES, "rule-2"),
                (DreamMode.PROMOTE_SKILLS, "skill-2"),
            ):
                if phase in active_modes:
                    stats.phase_progress[phase] = await _phase_progress(
                        conn, bank_id, project_id, phase, f"{version}:{model_id}"
                    )
            store = get_memories()
            neighborhood = DreamNeighborhood()
            compact_units = []
            if progress := stats.phase_progress.get(DreamMode.COMPACT):
                neighborhood = await store.load_dream_neighborhood(
                    conn=conn,
                    bank_id=bank_id,
                    project_id=project_id,
                    cursor=progress.cursor,
                    limit=_COMPACT_SEED_LIMIT,
                )
                compact_units = await _hydrate_neighbors(conn, bank_id, project_id, neighborhood)
                stats.compact_seeds = len(neighborhood.seeds)
                stats.compact_neighbor_pairs = sum(len(edges) for edges in neighborhood.neighbors.values())
            rules_units = []
            if progress := stats.phase_progress.get(DreamMode.PROMOTE_RULES):
                rules_units = await load_bank_units(
                    store,
                    conn,
                    bank_id,
                    max(3, max_llm_calls // len(active_modes)),
                    project_id=project_id,
                    phase=DreamMode.PROMOTE_RULES,
                    cursor=progress.cursor,
                )
            skill_neighborhood = DreamNeighborhood()
            skill_units = []
            if progress := stats.phase_progress.get(DreamMode.PROMOTE_SKILLS):
                skill_neighborhood = await store.load_dream_neighborhood(
                    conn=conn,
                    bank_id=bank_id,
                    project_id=project_id,
                    cursor=progress.cursor,
                    limit=_COMPACT_SEED_LIMIT,
                    fact_type="experience",
                )
                skill_units = await _hydrate_neighbors(conn, bank_id, project_id, skill_neighborhood)
            old_units = (
                await _scan_window(conn, bank_id, project_id, phase=DreamMode.PRUNE)
                if DreamMode.PRUNE in active_modes
                else []
            )
            previous_judgments = (
                parse_json_field(
                    await conn.fetchval(
                        f"""
                SELECT jsonb_agg(judgment) FROM (
                    SELECT stats FROM {dr} WHERE bank_id = $1 AND status = 'completed' AND NOT dry_run
                      AND completed_at > now() - interval '60 days' AND stats ? 'compact_judgments'
                      AND (stats ->> 'project_id') IS NOT DISTINCT FROM $2::text
                    ORDER BY completed_at DESC LIMIT 128
                ) r CROSS JOIN LATERAL jsonb_array_elements_text(r.stats -> 'compact_judgments') judgment
                """,
                        bank_id,
                        project_id,
                    ),
                    [],
                )
                if compact_units
                else []
            )
            skills = await load_managed_skills(conn, bank_id) if skill_units else []
            cooldown_rows = (
                await conn.fetch(
                    f"""
                SELECT id::text AS id, proposal_fingerprint, status, action_type, source_memory_ids, source_snapshot, payload
                FROM {dp}
                WHERE bank_id = $1
                  AND status IN ('pending', 'rejected')
                  AND expires_at > now()
                """,
                    bank_id,
                )
                if compact_units or rules_units or skill_units or old_units
                else []
            )
        stats.candidate_read_ms = round((perf_counter() - read_started) * 1000)
        active_fingerprints = {r["proposal_fingerprint"] for r in cooldown_rows}
        reviewed_sources: set[str] = set()
        reserved_sources: set[str] = set()
        rule_sources: set[str] = set()
        skill_targets: set[tuple[str | None, str]] = set()
        pending_skill_triggers: list[str] = []
        pending_compactions: list[Any] = []
        for row in cooldown_rows:
            source_ids = parse_json_field(row["source_memory_ids"], [])
            if row["action_type"] == DreamActionType.PROMOTE_RULE:
                rule_sources.update(source_ids)
            if row["status"] == "pending":
                reviewed_sources.update(source_ids)
                payload = parse_json_field(row["payload"], {})
                reserved_sources.update(_touched_sources(row["action_type"], payload))
                if row["action_type"] in (DreamActionType.MERGE_OBSERVATIONS, DreamActionType.SUPERSEDE_AND_PURGE):
                    pending_compactions.append(row)
                if row["action_type"] in (DreamActionType.CREATE_SKILL, DreamActionType.REFINE_SKILL) and payload.get(
                    "slug"
                ):
                    skill_targets.add((payload.get("project_id"), payload["slug"]))
                    if trigger := payload.get("trigger_description"):
                        pending_skill_triggers.append(f"- {payload['slug']}: {trigger}")

        scanner = DreamScanner()
        adjudicator = DreamAdjudicator(memory_engine._llm_config, max_llm_calls=max_llm_calls)

        pending_inserts: list[dict[str, Any]] = []
        auto_apply_ids: list[str] = []
        unit_by_id = {u.id: u for u in [*compact_units, *rules_units, *skill_units]}
        superseded_sources: set[str] = set()
        replaced_proposals: set[str] = set()

        def _queue_proposal(
            *,
            action_type: str,
            confidence: float,
            source_ids: list[str],
            payload: dict[str, Any],
            rationale: str,
            extra_fp: str = "",
            auto_eligible: bool = False,
            evidence_ids: set[str] | None = None,
        ) -> bool:
            obsolete = []
            if evidence_ids is not None:
                for row in pending_compactions:
                    if row["id"] in replaced_proposals:
                        continue
                    reviewed = set(parse_json_field(row["source_memory_ids"], []))
                    if not reviewed or not reviewed.issubset(evidence_ids) or not reviewed.intersection(source_ids):
                        continue
                    old_snapshots = parse_json_field(row["source_snapshot"], [])
                    revised = any(
                        snapshot.get("updated_at") is not None
                        and (unit := unit_by_id.get(snapshot["id"])) is not None
                        and unit.updated_at is not None
                        and unit.updated_at.isoformat() != snapshot["updated_at"]
                        for snapshot in old_snapshots
                    )
                    if revised or reviewed < evidence_ids:
                        obsolete.append(row)
            fp = compute_proposal_fingerprint(action_type, source_ids, extra=extra_fp)
            if fp in active_fingerprints and all(row["proposal_fingerprint"] != fp for row in obsolete):
                stats.skipped_cooldown += 1
                return False
            touched = _touched_sources(action_type, payload)
            obsolete_sources = {
                unit_id for row in obsolete for unit_id in parse_json_field(row["source_memory_ids"], [])
            }
            if (reserved_sources - obsolete_sources).intersection(source_ids) or (
                reviewed_sources - obsolete_sources
            ).intersection(touched):
                stats.skipped_conflict += 1
                return False
            active_fingerprints.add(fp)
            reviewed_sources.update(source_ids)
            reserved_sources.update(touched)
            pid = str(uuid.uuid4())
            snapshots = [unit_by_id[uid].to_snapshot() for uid in source_ids if uid in unit_by_id]
            pending_inserts.append(
                {
                    "id": pid,
                    "bank_id": bank_id,
                    "run_id": run_id,
                    "action_type": action_type,
                    "confidence": float(confidence),
                    "source_memory_ids": source_ids,
                    "source_snapshot": snapshots,
                    "payload": payload,
                    "rationale": rationale,
                    "fingerprint": fp,
                    "expires_at": datetime.now(UTC) + timedelta(days=14),
                }
            )
            stats.proposals_created += 1
            if obsolete:
                payload["replaces_proposal_ids"] = [row["id"] for row in obsolete]
                replaced_proposals.update(payload["replaces_proposal_ids"])
            if auto_eligible and auto_apply_high_confidence and not dry_run:
                auto_apply_ids.append(pid)
            return True

        # 1. Compact: merge duplicates & supersede obsolete entries
        if DreamMode.COMPACT.value in active_modes:
            compact_cap = max(4, max_llm_calls // max(1, len(active_modes)))
            progress = stats.phase_progress[DreamMode.COMPACT]
            redundant = await asyncio.to_thread(
                scanner.scan_linked_redundant_clusters, compact_units, neighborhood.neighbors
            )
            stats.redundant_clusters = len(redundant)
            known = set(previous_judgments)
            complete_window = True
            for cluster in redundant:
                key = _compact_judgment_key(cluster.units, memory_engine._llm_config)
                if key in known:
                    stats.compact_cache_hits += 1
                    # An active proposal still has its own review/expiry lifecycle.
                    continue
                if progress.attempts.get(key, 0) >= 2:
                    continue
                if adjudicator.budget_exhausted() or adjudicator.llm_calls >= compact_cap:
                    complete_window = False
                    break
                decision = await adjudicator.adjudicate_redundant_cluster(cluster)
                if decision is None:
                    attempts = progress.attempts.get(key, 0) + 1
                    progress.attempts[key] = attempts
                    if attempts < 2:
                        complete_window = False
                    continue
                progress.attempts.pop(key, None)
                if decision.action == "keep_separate":
                    stats.compact_judgments.append(key)
                    known.add(key)
                    continue
                assert decision.survivor_id is not None
                src_ids = [decision.survivor_id, *decision.absorb_or_purge_ids]
                if decision.action == "merge":
                    action = DreamActionType.MERGE_OBSERVATIONS.value
                    survivor = unit_by_id[decision.survivor_id]
                    auto_ok = (
                        decision.confidence >= 0.92
                        and (decision.merged_text or "").strip() == survivor.text.strip()
                        and all(
                            unit_by_id[uid].text.strip() == survivor.text.strip()
                            and unit_by_id[uid].context == survivor.context
                            and unit_by_id[uid].tags == survivor.tags
                            for uid in src_ids
                        )
                    )
                else:
                    action = DreamActionType.SUPERSEDE_AND_PURGE.value
                    auto_ok = False
                    superseded_sources.update(decision.absorb_or_purge_ids)

                queued = _queue_proposal(
                    action_type=action,
                    confidence=decision.confidence,
                    source_ids=src_ids,
                    payload={
                        "survivor_id": decision.survivor_id,
                        "absorb_or_purge_ids": decision.absorb_or_purge_ids,
                        "merged_text": decision.merged_text,
                        "supersession_evidence": [item.model_dump() for item in decision.supersession_evidence],
                    },
                    rationale=decision.rationale,
                    auto_eligible=auto_ok,
                    evidence_ids={unit.id for unit in cluster.units},
                )
                if queued:
                    stats.compact_judgments.append(key)
                    known.add(key)
                    if decision.action == "merge":
                        stats.merged_count += 1
            _record_progress(progress, neighborhood.seeds, evaluated=complete_window)
            stats.compact_cursor = progress.cursor
            stats.compact_rescan_at = progress.last_sweep_at
            stats.phase_llm_calls[DreamMode.COMPACT] = adjudicator.llm_calls

        # 2. Prune: low-salience un-recalled noise
        if DreamMode.PRUNE.value in active_modes and not adjudicator.budget_exhausted():
            calls_before = adjudicator.llm_calls
            # Leave unassessed rows for a future run when the budget cannot cover every batch.
            prune_limit = min(_PRUNE_LIMIT, adjudicator.remaining_calls * adjudicator.DECAY_BATCH_SIZE)
            stats.prune_scanned = True
            if len(old_units) > prune_limit:
                old_units = old_units[:prune_limit]
                stats.prune_window = DreamScanCursor(created_at=old_units[-1].created_at, id=old_units[-1].id)
            stats.phase_windows[DreamMode.PRUNE] = stats.prune_window
            if project_id is not None:
                old_units = [unit for unit in old_units if unit.scope == f"project:{project_id}"]
            unit_by_id.update((unit.id, unit) for unit in old_units)
            prune_pool = [unit for unit in old_units if unit.scope is not None and unit.id not in reviewed_sources]
            decay_candidates = scanner.scan_decay_candidates(prune_pool)
            work_log_pool: dict[str, Any] = {unit.id: unit for unit in prune_pool}
            for unit in compact_units:
                if unit.scope is not None and unit.id not in reviewed_sources and unit.id not in work_log_pool:
                    if project_id is None or unit.scope == f"project:{project_id}":
                        work_log_pool[unit.id] = unit
            work_log_candidates = scanner.scan_work_log_candidates(list(work_log_pool.values()))
            seen_prune_ids = {unit.id for unit in decay_candidates}
            for unit in work_log_candidates:
                if unit.id not in seen_prune_ids:
                    decay_candidates.append(unit)
                    seen_prune_ids.add(unit.id)
            decay_candidates = decay_candidates[:prune_limit]
            stats.decay_candidates = len(decay_candidates)
            if decay_candidates:
                decay_decisions = await adjudicator.adjudicate_decay_batch(decay_candidates)
                for unit, action, conf, rationale in decay_decisions:
                    _queue_proposal(
                        action_type=action,
                        confidence=conf,
                        source_ids=[unit.id],
                        payload={"purge_ids": [unit.id]},
                        rationale=rationale,
                    )
            stats.phase_llm_calls[DreamMode.PRUNE] = adjudicator.llm_calls - calls_before

        # 3. Promote Rules: stable high-signal constraints -> Working Rules
        if DreamMode.PROMOTE_RULES.value in active_modes and not adjudicator.budget_exhausted():
            calls_before = adjudicator.llm_calls
            rule_cap = max(3, max_llm_calls // max(1, len(active_modes)))
            rule_candidates = scanner.scan_rule_promotion_candidates(
                [unit for unit in rules_units if unit.id not in rule_sources | reserved_sources | superseded_sources],
                max_candidates=rule_cap,
            )
            _record_progress(
                stats.phase_progress[DreamMode.PROMOTE_RULES],
                [DreamScanCursor(created_at=unit.updated_at or unit.created_at, id=unit.id) for unit in rules_units],
                evaluated=len(rule_candidates) <= adjudicator.remaining_calls,
            )
            if rule_candidates:
                wr_service = WorkingRulesService(memory_engine)
                projection = await wr_service.get_working_rules_projection(
                    request_context=RequestContext(internal=True)
                )
                existing_texts = [entry.content for entry in projection.entries]
                for unit in rule_candidates:
                    if adjudicator.budget_exhausted():
                        break
                    promo = await adjudicator.adjudicate_rule_promotion(unit, existing_texts)
                    if promo is None:
                        continue
                    queued = _queue_proposal(
                        action_type=DreamActionType.PROMOTE_RULE.value,
                        confidence=promo.confidence,
                        source_ids=promo.source_ids,
                        payload={
                            "scope": "global",
                            "rule_content": promo.rule_content,
                            "source_quote": promo.source_quote,
                        },
                        rationale=promo.rationale,
                    )
                    if queued:
                        stats.promoted_rules_count += 1
            stats.phase_llm_calls[DreamMode.PROMOTE_RULES] = adjudicator.llm_calls - calls_before

        # 4. Promote Skills: recurring procedural experiences -> SKILL.md
        if DreamMode.PROMOTE_SKILLS.value in active_modes and not adjudicator.budget_exhausted():
            skill_cap = max(3, max_llm_calls // max(1, len(active_modes)))
            calls_before = adjudicator.llm_calls
            progress = stats.phase_progress[DreamMode.PROMOTE_SKILLS]
            known_skills = set(progress.partial_judgments)
            procedural_units = [unit for unit in skill_units if unit.id not in reserved_sources | superseded_sources]
            cross_clusters = []
            if (
                project_id is None
                and len({unit.origin_project for unit in procedural_units if unit.origin_project}) > 1
            ):
                cross_clusters = await asyncio.to_thread(
                    scanner.scan_procedural_clusters,
                    procedural_units,
                    skills,
                    max_clusters=len(procedural_units),
                    cross_projects=True,
                )
            proc_clusters = await asyncio.to_thread(
                scanner.scan_procedural_clusters,
                procedural_units,
                skills,
                max_clusters=len(procedural_units),
            )
            proc_clusters = [*cross_clusters, *proc_clusters]
            skill_seed_ids = {seed.id for seed in skill_neighborhood.seeds}
            proc_clusters = [
                cluster for cluster in proc_clusters if any(unit.id in skill_seed_ids for unit in cluster.units)
            ]
            stats.procedural_clusters = len(proc_clusters)
            complete_window = True
            for cluster in proc_clusters:
                key = _compact_judgment_key(cluster.units, model)
                if key in known_skills:
                    continue
                if adjudicator.budget_exhausted() or adjudicator.llm_calls - calls_before >= skill_cap:
                    complete_window = False
                    break
                known_skills.add(key)
                progress.partial_judgments.append(key)
                origins = {unit.origin_project for unit in cluster.units}
                unit_project = next(iter(origins)) if len(origins) == 1 else None
                scoped_skills = [
                    skill for skill in skills if skill.target_scope == "global" or skill.project_id == unit_project
                ]
                current_evidence = await asyncio.to_thread(
                    scanner.related_skill_evidence, cluster, skill_units, superseded_sources
                )
                sk_dec = await adjudicator.adjudicate_procedural_cluster(
                    cluster,
                    scoped_skills,
                    current_evidence=current_evidence,
                    pending_triggers=pending_skill_triggers,
                )
                if sk_dec is None:
                    continue
                skill_project = unit_project if sk_dec.target_scope == "project" else None
                if sk_dec.target_scope == "project" and skill_project is None:
                    continue
                if cluster.matched_skill and cluster.matched_skill.target_scope != sk_dec.target_scope:
                    continue
                skill_target = (skill_project, sk_dec.slug)
                if skill_target in skill_targets:
                    stats.skipped_cooldown += 1
                    continue
                if not cluster.matched_skill and any(
                    skill.slug == sk_dec.slug and skill.project_id == skill_project for skill in scoped_skills
                ):
                    continue
                action_type = (
                    DreamActionType.REFINE_SKILL.value
                    if sk_dec.action == "refine_skill"
                    else DreamActionType.CREATE_SKILL.value
                )
                queued = _queue_proposal(
                    action_type=action_type,
                    confidence=sk_dec.confidence,
                    source_ids=[u.id for u in cluster.units],
                    payload={
                        "slug": sk_dec.slug,
                        "title": sk_dec.title or sk_dec.slug,
                        "trigger_description": sk_dec.trigger_description,
                        "content_markdown": sk_dec.content_markdown,
                        "target_scope": sk_dec.target_scope,
                        "project_id": skill_project,
                        "expected_skill_version": cluster.matched_skill.version if cluster.matched_skill else None,
                        "absorb_source_ids": sk_dec.absorb_source_ids if skill_project else [],
                        "cases": sk_dec.cases,
                        "evidence": [claim.model_dump() for claim in sk_dec.evidence],
                    },
                    rationale=sk_dec.rationale,
                    extra_fp=sk_dec.slug if action_type == DreamActionType.REFINE_SKILL.value else "",
                )
                if queued:
                    skill_targets.add(skill_target)
                    pending_skill_triggers.insert(0, f"- {sk_dec.slug}: {sk_dec.trigger_description}")
                    stats.skill_proposals_count += 1
            _record_progress(progress, skill_neighborhood.seeds, evaluated=complete_window)
            stats.phase_llm_calls[DreamMode.PROMOTE_SKILLS] = adjudicator.llm_calls - calls_before

        stats.scanned_units = len(unit_by_id)
        stats.llm_calls = adjudicator.llm_calls
        stats.llm_ms = adjudicator.llm_ms
        stats.prompt_tokens = adjudicator.prompt_tokens
        stats.completion_tokens = adjudicator.completion_tokens

        if not dry_run and pending_inserts:
            async with memory_engine._pool.acquire() as conn:
                async with conn.transaction():
                    for item in pending_inserts:
                        replaced = item["payload"].get("replaces_proposal_ids", [])
                        if replaced:
                            retired = await conn.fetch(
                                f"""
                                UPDATE {dp} SET status = 'expired', resolved_at = now()
                                WHERE bank_id = $1 AND status = 'pending' AND id = ANY($2::uuid[])
                                RETURNING id
                                """,
                                bank_id,
                                replaced,
                            )
                            if len(retired) != len(replaced):
                                raise RuntimeError("Dream proposal changed while its evidence was being reevaluated")
                        await conn.execute(
                            f"""
                            INSERT INTO {dp}
                                (id, bank_id, run_id, action_type, status, confidence,
                                 source_memory_ids, source_snapshot, payload, rationale,
                                 proposal_fingerprint, expires_at)
                            VALUES ($1::uuid, $2, $3::uuid, $4, 'pending', $5,
                                    $6::jsonb, $7::jsonb, $8::jsonb, $9, $10, $11)
                            """,
                            item["id"],
                            item["bank_id"],
                            item["run_id"],
                            item["action_type"],
                            item["confidence"],
                            json.dumps(item["source_memory_ids"]),
                            json.dumps(item["source_snapshot"]),
                            json.dumps(item["payload"]),
                            item["rationale"],
                            item["fingerprint"],
                            item["expires_at"],
                        )

            if auto_apply_ids:
                apply_res = await apply_dream_proposals(
                    memory_engine,
                    bank_id,
                    auto_apply_ids,
                )
                stats.auto_applied = len(apply_res["applied"])
                stats.purged_count = apply_res["purged_memories"]

        stats_dict = stats.model_dump(mode="json")
        async with memory_engine._pool.acquire() as conn:
            await conn.execute(
                f"""
                UPDATE {dr}
                SET status = 'completed',
                    stats = $2::jsonb,
                    completed_at = clock_timestamp()
                WHERE id = $1::uuid
                """,
                run_id,
                json.dumps(stats_dict),
            )

        return {
            "run_id": run_id,
            "bank_id": bank_id,
            "dry_run": dry_run,
            "stats": stats_dict,
            "proposals": pending_inserts if dry_run else [p["id"] for p in pending_inserts],
        }
    except (Exception, asyncio.CancelledError) as exc:
        async with memory_engine._pool.acquire() as conn:
            await conn.execute(
                f"UPDATE {dr} SET status = $2, completed_at = clock_timestamp() WHERE id = $1::uuid",
                run_id,
                "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed",
            )
        raise
