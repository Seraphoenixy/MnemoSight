"""Transactional execution, rejection cooldown, and TTL GC for Dream proposals."""

import inspect
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from ...models import RequestContext
from ..memories import get_memories
from ..schema import fq_table
from ..working_rules import WorkingRulesService
from .json_fields import parse_json_field
from .models import DreamActionType

logger = logging.getLogger(__name__)


async def _encode_one(embeddings: Any, text: str) -> list[float] | None:
    if embeddings is None or not text:
        return None
    res = embeddings.encode([text])
    if inspect.isawaitable(res):
        res = await res
    return [float(x) for x in res[0]]


async def _rewrite_unit_text(memory_engine: Any, conn: Any, bank_id: str, unit_id: str, new_text: str) -> None:
    """Update a memory unit's text and refresh its embedding via the memories store."""
    emb = await _encode_one(memory_engine.embeddings, new_text)
    await get_memories().rewrite_dream_unit_text(
        conn=conn, bank_id=bank_id, unit_id=unit_id, new_text=new_text, embedding=emb
    )


async def apply_dream_proposals(
    memory_engine: Any,
    bank_id: str,
    proposal_ids: list[str],
    *,
    purge_promoted_sources: bool = True,
    request_context: RequestContext | None = None,
) -> dict[str, Any]:
    """Apply selected pending Dream proposals atomically per proposal."""
    if not proposal_ids:
        return {"applied": [], "skipped": [], "purged_memories": 0}

    pool = memory_engine._pool
    memories = get_memories()
    ops = getattr(getattr(memory_engine, "_backend", None), "ops", None) or getattr(memory_engine, "_db_ops", None)
    dp = fq_table("dream_proposals")
    ms = fq_table("managed_skills")

    applied: list[str] = []
    skipped: list[dict[str, str]] = []
    total_purged = 0
    touched_observations = False

    ctx = request_context or RequestContext(internal=True)
    wr_service = WorkingRulesService(memory_engine)

    for pid in proposal_ids:
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    f"""
                    SELECT id::text AS id, bank_id, action_type, status, source_memory_ids, payload
                    FROM {dp}
                    WHERE id = $1::uuid AND bank_id = $2
                    FOR UPDATE
                    """,
                    pid,
                    bank_id,
                )
                if not row or row["status"] != "pending":
                    skipped.append({"id": pid, "reason": "not_pending_or_missing"})
                    continue

                action_type = row["action_type"]
                source_ids = [str(x) for x in parse_json_field(row["source_memory_ids"], [])]
                payload = parse_json_field(row["payload"], {})

                # Verify source units still exist when action mutates them
                if source_ids and action_type in (
                    DreamActionType.MERGE_OBSERVATIONS,
                    DreamActionType.SUPERSEDE_AND_PURGE,
                    DreamActionType.DECAY_PURGE,
                ):
                    existing_ids = await memories.verify_dream_sources(conn=conn, bank_id=bank_id, unit_ids=source_ids)
                    if not existing_ids:
                        await conn.execute(
                            f"UPDATE {dp} SET status = 'expired', resolved_at = now() WHERE id = $1::uuid",
                            pid,
                        )
                        skipped.append({"id": pid, "reason": "sources_missing"})
                        continue

                if action_type in (DreamActionType.MERGE_OBSERVATIONS, DreamActionType.SUPERSEDE_AND_PURGE):
                    survivor_id = str(payload.get("survivor_id") or "")
                    purge_ids = [str(x) for x in (payload.get("absorb_or_purge_ids") or []) if str(x) != survivor_id]
                    merged_text = str(payload.get("merged_text") or "").strip()
                    if not survivor_id or not merged_text:
                        skipped.append({"id": pid, "reason": "invalid_payload"})
                        continue

                    survivor_row = await memories.get_dream_unit_info(conn=conn, bank_id=bank_id, unit_id=survivor_id)
                    if not survivor_row:
                        skipped.append({"id": pid, "reason": "survivor_missing"})
                        continue

                    await _rewrite_unit_text(memory_engine, conn, bank_id, survivor_id, merged_text)
                    if purge_ids:
                        deleted = await memories.delete_memories(
                            conn=conn, ops=ops, fq_table=fq_table, bank_id=bank_id, unit_ids=purge_ids
                        )
                        total_purged += int(deleted or 0)
                    if survivor_row["fact_type"] == "observation":
                        touched_observations = True

                elif action_type == DreamActionType.DECAY_PURGE:
                    purge_ids = [str(x) for x in (payload.get("purge_ids") or source_ids)]
                    if purge_ids:
                        deleted = await memories.delete_memories(
                            conn=conn, ops=ops, fq_table=fq_table, bank_id=bank_id, unit_ids=purge_ids
                        )
                        total_purged += int(deleted or 0)

                elif action_type == DreamActionType.PROMOTE_RULE:
                    rule_content = str(payload.get("rule_content") or "").strip()
                    scope = str(payload.get("scope") or "project")
                    if not rule_content:
                        skipped.append({"id": pid, "reason": "empty_rule"})
                        continue
                    formatted_rule = f"[{bank_id}] {rule_content}" if scope == "project" else rule_content
                    await wr_service.create_working_rule(
                        content=formatted_rule,
                        importance="normal",
                        request_context=ctx,
                    )

                elif action_type in (DreamActionType.CREATE_SKILL, DreamActionType.REFINE_SKILL):
                    slug = str(payload.get("slug") or "").strip()
                    title = str(payload.get("title") or slug).strip()
                    trigger_desc = str(payload.get("trigger_description") or "").strip()
                    content_md = str(payload.get("content_markdown") or "").strip()
                    target_scope = str(payload.get("target_scope") or "project")
                    absorb_ids = [str(x) for x in (payload.get("absorb_source_ids") or [])]
                    if not slug or not content_md:
                        skipped.append({"id": pid, "reason": "invalid_skill_payload"})
                        continue

                    emb_list = await _encode_one(memory_engine.embeddings, trigger_desc)

                    existing_skill = await conn.fetchrow(
                        f"SELECT id::text AS id, version, source_memory_ids FROM {ms} WHERE bank_id = $1 AND slug = $2",
                        bank_id,
                        slug,
                    )
                    if existing_skill:
                        prev_sources = [str(x) for x in parse_json_field(existing_skill["source_memory_ids"], [])]
                        merged_sources = sorted(set(prev_sources) | set(absorb_ids) | set(source_ids))
                        await conn.execute(
                            f"""
                            UPDATE {ms}
                            SET title = $3,
                                trigger_description = $4,
                                description_embedding = $5::jsonb,
                                content_markdown = $6,
                                target_scope = $7,
                                version = version + 1,
                                source_memory_ids = $8::jsonb,
                                updated_at = now()
                            WHERE bank_id = $1 AND slug = $2
                            """,
                            bank_id,
                            slug,
                            title,
                            trigger_desc,
                            json.dumps(emb_list) if emb_list is not None else None,
                            content_md,
                            target_scope,
                            json.dumps(merged_sources),
                        )
                    else:
                        await conn.execute(
                            f"""
                            INSERT INTO {ms}
                                (id, bank_id, slug, title, trigger_description, description_embedding,
                                 content_markdown, target_scope, version, source_memory_ids)
                            VALUES ($1::uuid, $2, $3, $4, $5, $6::jsonb, $7, $8, 1, $9::jsonb)
                            """,
                            str(uuid.uuid4()),
                            bank_id,
                            slug,
                            title,
                            trigger_desc,
                            json.dumps(emb_list) if emb_list is not None else None,
                            content_md,
                            target_scope,
                            json.dumps(sorted(set(absorb_ids) | set(source_ids))),
                        )

                    if purge_promoted_sources and absorb_ids:
                        deleted = await memories.delete_memories(
                            conn=conn, ops=ops, fq_table=fq_table, bank_id=bank_id, unit_ids=absorb_ids
                        )
                        total_purged += int(deleted or 0)

                elif action_type == DreamActionType.DEPRECATE_SKILL:
                    slug = str(payload.get("slug") or "").strip()
                    if slug:
                        await conn.execute(f"DELETE FROM {ms} WHERE bank_id = $1 AND slug = $2", bank_id, slug)

                # Mark applied with 7-day short audit snapshot TTL
                await conn.execute(
                    f"""
                    UPDATE {dp}
                    SET status = 'applied',
                        resolved_at = now(),
                        expires_at = $2
                    WHERE id = $1::uuid
                    """,
                    pid,
                    datetime.now(UTC) + timedelta(days=7),
                )
                applied.append(pid)

    if touched_observations and hasattr(memory_engine, "submit_async_refresh_mental_model"):
        logger.debug("Dream applied observation updates on bank=%s", bank_id)

    return {"applied": applied, "skipped": skipped, "purged_memories": total_purged}


async def reject_dream_proposals(
    memory_engine: Any,
    bank_id: str,
    proposal_ids: list[str],
    *,
    cooldown_days: int = 30,
) -> dict[str, Any]:
    """Reject pending proposals and keep their fingerprint for cooldown suppression."""
    if not proposal_ids:
        return {"rejected": []}
    dp = fq_table("dream_proposals")
    expires_at = datetime.now(UTC) + timedelta(days=max(1, cooldown_days))
    async with memory_engine._pool.acquire() as conn:
        rows = await conn.fetch(
            f"""
            UPDATE {dp}
            SET status = 'rejected',
                resolved_at = now(),
                expires_at = $3
            WHERE bank_id = $1 AND status = 'pending' AND id = ANY($2::uuid[])
            RETURNING id::text AS id
            """,
            bank_id,
            proposal_ids,
            expires_at,
        )
    return {"rejected": [r["id"] for r in rows]}


async def gc_expired_dream_proposals(memory_engine: Any, bank_id: str | None = None) -> int:
    """Hard-delete expired dream_proposals snapshots to prevent unbounded growth."""
    dp = fq_table("dream_proposals")
    async with memory_engine._pool.acquire() as conn:
        if bank_id:
            res = await conn.execute(
                f"DELETE FROM {dp} WHERE bank_id = $1 AND expires_at < now()",
                bank_id,
            )
        else:
            res = await conn.execute(f"DELETE FROM {dp} WHERE expires_at < now()")
    try:
        return int(str(res).split()[-1])
    except Exception:
        return 0
