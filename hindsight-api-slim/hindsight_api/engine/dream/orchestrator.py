"""Dream orchestrator: coordinates scanning, LLM adjudication, proposal storage, and optional auto-apply."""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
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
    DreamRunStats,
    DreamScanCursor,
    ScannedUnit,
    compute_proposal_fingerprint,
)
from .scanner import DreamScanner, load_bank_units, load_managed_skills

logger = logging.getLogger(__name__)

_SCAN_MODES = ("compact", "promote_rules", "promote_skills")
_SCAN_LIMIT = 800
_PRUNE_LIMIT = 40


async def _scan_window(conn: Any, bank_id: str, project_id: str | None, *, prune: bool) -> list[ScannedUnit]:
    """Resume a completed window for this scope. One empty window wraps back to the start."""
    key = "prune_window" if prune else "scan_window"
    modes = ["prune"] if prune else list(_SCAN_MODES)
    previous = await conn.fetchval(
        f"""
        SELECT stats -> '{key}' FROM {fq_table("dream_runs")}
        WHERE bank_id = $1 AND status = 'completed' AND NOT dry_run AND modes ?| $3::text[]
          AND (stats ->> 'project_id') IS NOT DISTINCT FROM $2::text
          AND (NOT $4::bool OR stats ->> 'prune_scanned' = 'true')
        ORDER BY completed_at DESC, id DESC LIMIT 1
        """,
        bank_id,
        project_id,
        modes,
        prune,
    )
    position = parse_json_field(previous, None)
    cursor = DreamScanCursor.model_validate(position) if position else None
    limit = (_PRUNE_LIMIT if prune else _SCAN_LIMIT) + 1
    store = get_memories()
    units = await load_bank_units(store, conn, bank_id, limit, project_id=project_id, cursor=cursor, prune=prune)
    if not units and cursor:
        units = await load_bank_units(store, conn, bank_id, limit, project_id=project_id, prune=prune)
    return units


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
        async with memory_engine._pool.acquire() as conn:
            units = (
                await _scan_window(conn, bank_id, project_id, prune=False)
                if active_modes.intersection(_SCAN_MODES)
                else []
            )
            old_units = (
                await _scan_window(conn, bank_id, project_id, prune=True) if DreamMode.PRUNE in active_modes else []
            )
            skills = await load_managed_skills(conn, bank_id) if DreamMode.PROMOTE_SKILLS in active_modes else []
            cooldown_rows = await conn.fetch(
                f"""
                SELECT proposal_fingerprint, status, action_type, source_memory_ids, payload
                FROM {dp}
                WHERE bank_id = $1
                  AND status IN ('pending', 'rejected')
                  AND expires_at > now()
                """,
                bank_id,
            )
        active_fingerprints = {r["proposal_fingerprint"] for r in cooldown_rows}
        if len(units) > _SCAN_LIMIT:
            units = units[:_SCAN_LIMIT]
            stats.scan_window = DreamScanCursor(created_at=units[-1].created_at, id=units[-1].id)
        if project_id is not None:
            units = [unit for unit in units if unit.scope == f"project:{project_id}"]
        reviewed_sources: set[str] = set()
        reserved_sources: set[str] = set()
        rule_sources: set[str] = set()
        skill_targets: set[tuple[str | None, str]] = set()
        for row in cooldown_rows:
            source_ids = parse_json_field(row["source_memory_ids"], [])
            if row["action_type"] == DreamActionType.PROMOTE_RULE:
                rule_sources.update(source_ids)
            if row["status"] == "pending":
                reviewed_sources.update(source_ids)
                payload = parse_json_field(row["payload"], {})
                reserved_sources.update(_touched_sources(row["action_type"], payload))
                if row["action_type"] in (DreamActionType.CREATE_SKILL, DreamActionType.REFINE_SKILL) and payload.get(
                    "slug"
                ):
                    skill_targets.add((payload.get("project_id"), payload["slug"]))

        scanner = DreamScanner()
        adjudicator = DreamAdjudicator(memory_engine._llm_config, max_llm_calls=max_llm_calls)

        pending_inserts: list[dict[str, Any]] = []
        auto_apply_ids: list[str] = []
        unit_by_id = {u.id: u for u in units}
        superseded_sources: set[str] = set()

        def _queue_proposal(
            *,
            action_type: str,
            confidence: float,
            source_ids: list[str],
            payload: dict[str, Any],
            rationale: str,
            extra_fp: str = "",
            auto_eligible: bool = False,
        ) -> bool:
            fp = compute_proposal_fingerprint(action_type, source_ids, extra=extra_fp)
            if fp in active_fingerprints:
                stats.skipped_cooldown += 1
                return False
            touched = _touched_sources(action_type, payload)
            if reserved_sources.intersection(source_ids) or reviewed_sources.intersection(touched):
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
            if auto_eligible and auto_apply_high_confidence and not dry_run:
                auto_apply_ids.append(pid)
            return True

        # 1. Compact: merge duplicates & supersede obsolete entries
        if DreamMode.COMPACT.value in active_modes:
            compact_cap = max(4, max_llm_calls // max(1, len(active_modes)))
            # Pairwise vector comparisons can delay HTTP requests when the
            # worker shares the API's event loop.
            redundant = await asyncio.to_thread(scanner.scan_redundant_clusters, units, max_clusters=compact_cap)
            stats.redundant_clusters = len(redundant)
            for cluster in redundant:
                if adjudicator.budget_exhausted():
                    break
                decision = await adjudicator.adjudicate_redundant_cluster(cluster)
                if decision is None or decision.action == "keep_separate":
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
                    },
                    rationale=decision.rationale,
                    auto_eligible=auto_ok,
                )
                if queued and decision.action == "merge":
                    stats.merged_count += 1

        # 2. Prune: low-salience un-recalled noise
        if DreamMode.PRUNE.value in active_modes and not adjudicator.budget_exhausted():
            # Leave unassessed rows for a future run when the budget cannot cover every batch.
            prune_limit = min(_PRUNE_LIMIT, adjudicator.remaining_calls * adjudicator.DECAY_BATCH_SIZE)
            stats.prune_scanned = True
            if len(old_units) > prune_limit:
                old_units = old_units[:prune_limit]
                stats.prune_window = DreamScanCursor(created_at=old_units[-1].created_at, id=old_units[-1].id)
            if project_id is not None:
                old_units = [unit for unit in old_units if unit.scope == f"project:{project_id}"]
            unit_by_id.update((unit.id, unit) for unit in old_units)
            decay_candidates = scanner.scan_decay_candidates(
                [unit for unit in old_units if unit.scope is not None and unit.id not in reviewed_sources]
            )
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

        # 3. Promote Rules: stable high-signal constraints -> Working Rules
        if DreamMode.PROMOTE_RULES.value in active_modes and not adjudicator.budget_exhausted():
            rule_cap = max(3, max_llm_calls // max(1, len(active_modes)))
            rule_candidates = scanner.scan_rule_promotion_candidates(
                [unit for unit in units if unit.id not in rule_sources | reserved_sources | superseded_sources],
                max_candidates=rule_cap,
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
                        payload={"scope": "global", "rule_content": promo.rule_content},
                        rationale=promo.rationale,
                    )
                    if queued:
                        stats.promoted_rules_count += 1

        # 4. Promote Skills: recurring procedural experiences -> SKILL.md
        if DreamMode.PROMOTE_SKILLS.value in active_modes and not adjudicator.budget_exhausted():
            skill_cap = max(3, max_llm_calls // max(1, len(active_modes)))
            procedural_units = [unit for unit in units if unit.id not in reserved_sources | superseded_sources]
            cross_clusters = []
            if project_id is None and len({unit.scope for unit in procedural_units if unit.scope}) > 1:
                cross_clusters = await asyncio.to_thread(
                    scanner.scan_procedural_clusters,
                    procedural_units,
                    skills,
                    max_clusters=max(1, skill_cap // 2),
                    cross_projects=True,
                )
            proc_clusters = await asyncio.to_thread(
                scanner.scan_procedural_clusters,
                procedural_units,
                skills,
                max_clusters=skill_cap - len(cross_clusters),
            )
            proc_clusters = [*cross_clusters, *proc_clusters]
            stats.procedural_clusters = len(proc_clusters)
            for cluster in proc_clusters:
                if adjudicator.budget_exhausted():
                    break
                cross_project = len({unit.scope for unit in cluster.units}) > 1
                scope = cluster.units[0].scope or ""
                unit_project = (
                    scope.removeprefix("project:") if not cross_project and scope.startswith("project:") else None
                )
                scoped_skills = [
                    skill for skill in skills if skill.target_scope == "global" or skill.project_id == unit_project
                ]
                current_evidence = await asyncio.to_thread(
                    scanner.related_skill_evidence, cluster, units, superseded_sources
                )
                sk_dec = await adjudicator.adjudicate_procedural_cluster(
                    cluster, scoped_skills, current_evidence=current_evidence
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
                    },
                    rationale=sk_dec.rationale,
                    extra_fp=sk_dec.slug if action_type == DreamActionType.REFINE_SKILL.value else "",
                )
                if queued:
                    skill_targets.add(skill_target)
                    stats.skill_proposals_count += 1

        stats.scanned_units = len(unit_by_id)
        stats.llm_calls = adjudicator.llm_calls
        stats.prompt_tokens = adjudicator.prompt_tokens
        stats.completion_tokens = adjudicator.completion_tokens

        if not dry_run and pending_inserts:
            async with memory_engine._pool.acquire() as conn:
                async with conn.transaction():
                    for item in pending_inserts:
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
                    completed_at = now()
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
                f"UPDATE {dr} SET status = $2, completed_at = now() WHERE id = $1::uuid",
                run_id,
                "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed",
            )
        raise
