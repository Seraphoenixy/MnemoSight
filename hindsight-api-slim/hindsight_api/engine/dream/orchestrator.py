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
from .models import DreamActionType, DreamMode, DreamRunStats, compute_proposal_fingerprint
from .scanner import DreamScanner, load_bank_units, load_managed_skills

logger = logging.getLogger(__name__)


async def run_dream_job(
    memory_engine: Any,
    bank_id: str,
    *,
    operation_id: str | None = None,
    modes: list[str] | None = None,
    dry_run: bool = False,
    auto_apply_high_confidence: bool = False,
    max_llm_calls: int = 30,
) -> dict[str, Any]:
    """Execute a full Dream consolidation pass on a single memory bank."""
    active_modes = set(modes or [m.value for m in DreamMode])
    run_id = str(uuid.uuid4())
    stats = DreamRunStats()

    dr = fq_table("dream_runs")
    dp = fq_table("dream_proposals")

    # Garbage-collect expired snapshots first
    await gc_expired_dream_proposals(memory_engine, bank_id=bank_id)

    async with memory_engine._pool.acquire() as conn:
        await conn.execute(
            f"""
            INSERT INTO {dr} (id, bank_id, operation_id, status, modes, dry_run, stats)
            VALUES ($1::uuid, $2, $3::uuid, 'running', $4::jsonb, $5, '{{}}'::jsonb)
            """,
            run_id,
            bank_id,
            operation_id,
            json.dumps(sorted(active_modes)),
            dry_run,
        )

    try:
        async with memory_engine._pool.acquire() as conn:
            units = await load_bank_units(get_memories(), conn, bank_id)
            skills = await load_managed_skills(conn, bank_id)
            cooldown_rows = await conn.fetch(
                f"""
                SELECT proposal_fingerprint
                FROM {dp}
                WHERE bank_id = $1
                  AND status IN ('pending', 'rejected')
                  AND expires_at > now()
                """,
                bank_id,
            )
        active_fingerprints = {r["proposal_fingerprint"] for r in cooldown_rows}
        stats.scanned_units = len(units)

        scanner = DreamScanner()
        adjudicator = DreamAdjudicator(memory_engine._llm_config, max_llm_calls=max_llm_calls)

        pending_inserts: list[dict[str, Any]] = []
        auto_apply_ids: list[str] = []
        unit_by_id = {u.id: u for u in units}

        def _queue_proposal(
            *,
            action_type: str,
            confidence: float,
            source_ids: list[str],
            payload: dict[str, Any],
            rationale: str,
            extra_fp: str = "",
            auto_eligible: bool = False,
        ) -> None:
            fp = compute_proposal_fingerprint(action_type, source_ids, extra=extra_fp)
            if fp in active_fingerprints:
                stats.skipped_cooldown += 1
                return
            active_fingerprints.add(fp)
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
                if decision.action == "merge":
                    action = DreamActionType.MERGE_OBSERVATIONS.value
                    auto_ok = decision.confidence >= 0.92
                    stats.merged_count += 1
                else:
                    action = DreamActionType.SUPERSEDE_AND_PURGE.value
                    auto_ok = False
                    stats.purged_count += len(decision.absorb_or_purge_ids)

                assert decision.survivor_id is not None
                src_ids = [decision.survivor_id, *decision.absorb_or_purge_ids]
                _queue_proposal(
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

        # 2. Prune: low-salience un-recalled noise
        if DreamMode.PRUNE.value in active_modes and not adjudicator.budget_exhausted():
            decay_candidates = scanner.scan_decay_candidates(units)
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
                    stats.purged_count += 1

        # 3. Promote Rules: stable high-signal constraints -> Working Rules
        if DreamMode.PROMOTE_RULES.value in active_modes and not adjudicator.budget_exhausted():
            rule_cap = max(3, max_llm_calls // max(1, len(active_modes)))
            rule_candidates = scanner.scan_rule_promotion_candidates(units, max_candidates=rule_cap)
            if rule_candidates:
                wr_service = WorkingRulesService(memory_engine)
                wr_list = await wr_service.list_working_rules(
                    limit=200,
                    request_context=RequestContext(internal=True),
                )
                existing_texts = [r.content for r in wr_list.items]
                for unit in rule_candidates:
                    if adjudicator.budget_exhausted():
                        break
                    promo = await adjudicator.adjudicate_rule_promotion(unit, existing_texts)
                    if promo is None:
                        continue
                    _queue_proposal(
                        action_type=DreamActionType.PROMOTE_RULE.value,
                        confidence=promo.confidence,
                        source_ids=promo.source_ids,
                        payload={"scope": promo.scope, "rule_content": promo.rule_content},
                        rationale=promo.rationale,
                        extra_fp=promo.rule_content[:64],
                    )
                    stats.promoted_rules_count += 1

        # 4. Promote Skills: recurring procedural experiences -> SKILL.md
        if DreamMode.PROMOTE_SKILLS.value in active_modes and not adjudicator.budget_exhausted():
            skill_cap = max(3, max_llm_calls // max(1, len(active_modes)))
            proc_clusters = await asyncio.to_thread(
                scanner.scan_procedural_clusters, units, skills, max_clusters=skill_cap
            )
            stats.procedural_clusters = len(proc_clusters)
            for cluster in proc_clusters:
                if adjudicator.budget_exhausted():
                    break
                sk_dec = await adjudicator.adjudicate_procedural_cluster(cluster, skills)
                if sk_dec is None:
                    continue
                action_type = (
                    DreamActionType.REFINE_SKILL.value
                    if sk_dec.action == "refine_skill"
                    else DreamActionType.CREATE_SKILL.value
                )
                _queue_proposal(
                    action_type=action_type,
                    confidence=sk_dec.confidence,
                    source_ids=[u.id for u in cluster.units],
                    payload={
                        "slug": sk_dec.slug,
                        "title": sk_dec.title or sk_dec.slug,
                        "trigger_description": sk_dec.trigger_description,
                        "content_markdown": sk_dec.content_markdown,
                        "target_scope": sk_dec.target_scope,
                        "absorb_source_ids": sk_dec.absorb_source_ids,
                    },
                    rationale=sk_dec.rationale,
                    extra_fp=sk_dec.slug if action_type == DreamActionType.REFINE_SKILL.value else "",
                )
                stats.skill_proposals_count += 1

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
                    purge_promoted_sources=True,
                )
                stats.auto_applied = len(apply_res["applied"])

        stats_dict = stats.model_dump()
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
    except Exception:
        async with memory_engine._pool.acquire() as conn:
            await conn.execute(
                f"UPDATE {dr} SET status = 'failed', completed_at = now() WHERE id = $1::uuid",
                run_id,
            )
        raise
