"""Transactional execution, rejection cooldown, and TTL GC for Dream proposals."""

import inspect
import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from ...models import RequestContext
from ..memories import get_memories
from ..schema import fq_table
from ..working_rules import WorkingRulesService
from .json_fields import parse_json_field
from .models import DreamActionType, memory_scope

logger = logging.getLogger(__name__)


async def _encode_one(embeddings: Any, text: str) -> list[float] | None:
    if embeddings is None or not text:
        return None
    res = embeddings.encode([text])
    if inspect.isawaitable(res):
        res = await res
    return [float(x) for x in res[0]]


async def _rewrite_unit_text(
    memory_engine: Any, conn: Any, bank_id: str, unit_id: str, new_text: str, absorbed_ids: list[str]
) -> None:
    """Update a memory unit's text and refresh its embedding via the memories store."""
    emb = await _encode_one(memory_engine.embeddings, new_text)
    await get_memories().rewrite_dream_unit_text(
        conn=conn, bank_id=bank_id, unit_id=unit_id, new_text=new_text, embedding=emb, absorbed_ids=absorbed_ids
    )


async def apply_dream_proposals(
    memory_engine: Any,
    bank_id: str,
    proposal_ids: list[str],
    *,
    purge_promoted_sources: bool = False,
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
    total_archived = 0
    touched_observations = False

    if request_context is not None:
        await memory_engine._authenticate_tenant(request_context)
    wr_service = WorkingRulesService(memory_engine)

    for pid in proposal_ids:
        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    f"""
                    SELECT action_type, status, source_memory_ids, source_snapshot, payload, expires_at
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

                snapshots = {snapshot["id"]: snapshot for snapshot in parse_json_field(row["source_snapshot"], [])}
                locked = await memories.lock_dream_sources(conn=conn, bank_id=bank_id, unit_ids=source_ids)
                current = {unit["id"]: unit for unit in locked}
                scopes = {
                    unit["id"]: memory_scope(
                        list(unit["tags"]), unit["project_id"], parse_json_field(unit["observation_scopes"], [])
                    )
                    for unit in locked
                }
                scope_set = set(scopes.values())
                skill_action = action_type in (DreamActionType.CREATE_SKILL, DreamActionType.REFINE_SKILL)
                origins = {
                    unit["project_id"]
                    or (scope.removeprefix("project:") if scope and scope.startswith("project:") else None)
                    for unit in locked
                    for scope in (scopes[unit["id"]],)
                }
                cross_project = len(scope_set) > 1
                global_skill = skill_action and payload.get("target_scope") == "global"
                reason = None
                if row["expires_at"] <= datetime.now(UTC):
                    reason = "proposal_expired"
                elif not source_ids or set(source_ids) != current.keys() or current.keys() != snapshots.keys():
                    reason = "sources_missing"
                elif None in scope_set or (cross_project and not skill_action):
                    reason = "scope_changed"
                elif any(
                    any(unit[field] != snapshots[uid].get(field) for field in ("text", "context", "fact_type"))
                    or sorted(unit["tags"]) != sorted(snapshots[uid].get("tags", []))
                    or ("scope" in snapshots[uid] and scopes[uid] != snapshots[uid]["scope"])
                    or ("state_key" in snapshots[uid] and unit["state_key"] != snapshots[uid]["state_key"])
                    or (
                        "source_memory_ids" in snapshots[uid]
                        and sorted(str(source_id) for source_id in (unit["source_memory_ids"] or []))
                        != snapshots[uid]["source_memory_ids"]
                    )
                    or (
                        snapshots[uid].get("updated_at") is not None
                        and unit["updated_at"].isoformat() != snapshots[uid]["updated_at"]
                    )
                    for uid, unit in current.items()
                ):
                    reason = "sources_changed"
                elif action_type == DreamActionType.DECAY_PURGE and any(
                    unit["recall_count"] or unit["last_recalled_at"] or (unit["proof_count"] or 1) > 1
                    for unit in locked
                ):
                    reason = "sources_changed"
                if reason:
                    await conn.execute(
                        f"UPDATE {dp} SET status = 'expired', resolved_at = now() WHERE id = $1::uuid", pid
                    )
                    skipped.append({"id": pid, "reason": reason})
                    continue
                scope = "scope:shared" if cross_project else next(iter(scope_set))
                project_id = scope.removeprefix("project:") if scope and scope.startswith("project:") else None

                if action_type in (DreamActionType.MERGE_OBSERVATIONS, DreamActionType.SUPERSEDE_AND_PURGE):
                    survivor_id = str(payload.get("survivor_id") or "")
                    purge_ids = [str(x) for x in (payload.get("absorb_or_purge_ids") or []) if str(x) != survivor_id]
                    merged_text = str(payload.get("merged_text") or "").strip()
                    if action_type == DreamActionType.SUPERSEDE_AND_PURGE and {
                        item.get("old_id") for item in payload.get("supersession_evidence", [])
                    } != set(purge_ids):
                        skipped.append({"id": pid, "reason": "requires_reassessment"})
                        continue
                    if (
                        survivor_id not in current
                        or not purge_ids
                        or not set(purge_ids).issubset(current)
                        or not merged_text
                        or len({unit["fact_type"] for unit in locked}) != 1
                    ):
                        skipped.append({"id": pid, "reason": "invalid_payload"})
                        continue

                    is_observation = current[survivor_id]["fact_type"] == "observation"
                    await _rewrite_unit_text(
                        memory_engine, conn, bank_id, survivor_id, merged_text, purge_ids if is_observation else []
                    )
                    if action_type == DreamActionType.SUPERSEDE_AND_PURGE or not is_observation:
                        for unit_id in purge_ids:
                            archived = await memories.invalidate_memory(
                                conn=conn,
                                fq_table=fq_table,
                                bank_id=bank_id,
                                unit_id=unit_id,
                                reason=f"dream_superseded:{pid}:{survivor_id}",
                            )
                            if not archived:
                                raise RuntimeError(f"Failed to archive reviewed Dream source {unit_id}")
                            total_archived += 1
                    else:
                        deleted = await memories.delete_memories(
                            conn=conn, ops=ops, fq_table=fq_table, bank_id=bank_id, unit_ids=purge_ids
                        )
                        total_purged += int(deleted or 0)
                    if is_observation:
                        touched_observations = True

                elif action_type == DreamActionType.DECAY_PURGE:
                    purge_ids = [str(x) for x in (payload.get("purge_ids") or source_ids)]
                    if not set(purge_ids).issubset(current) or any(
                        unit["fact_type"] == "observation" for unit in locked
                    ):
                        skipped.append({"id": pid, "reason": "invalid_payload"})
                        continue
                    if purge_ids:
                        deleted = await memories.delete_memories(
                            conn=conn, ops=ops, fq_table=fq_table, bank_id=bank_id, unit_ids=purge_ids
                        )
                        total_purged += int(deleted or 0)

                elif action_type == DreamActionType.PROMOTE_RULE:
                    rule_content = str(payload.get("rule_content") or "").strip()
                    quote = str(payload.get("source_quote") or "").strip()
                    if (
                        not rule_content
                        or payload.get("scope") != "global"
                        or not quote
                        or not any(quote in unit["text"] for unit in locked)
                    ):
                        skipped.append({"id": pid, "reason": "invalid_rule_payload"})
                        continue
                    await wr_service.add_dream_rule(conn, content=rule_content)

                elif skill_action:
                    slug = str(payload.get("slug") or "").strip()
                    title = str(payload.get("title") or slug).strip()
                    trigger_desc = str(payload.get("trigger_description") or "").strip()
                    content_md = str(payload.get("content_markdown") or "").strip()
                    target_scope = "global" if global_skill else "project"
                    project_id = next(iter(origins)) if not global_skill and len(origins) == 1 else None
                    absorb_ids = [str(x) for x in (payload.get("absorb_source_ids") or [])]
                    if (
                        not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug)
                        or not content_md
                        or len(payload.get("cases", [])) < 2
                        or not payload.get("evidence")
                        or (global_skill and (None in origins or len(origins) < 2))
                        or (not global_skill and project_id is None)
                        or payload.get("project_id", project_id) != project_id
                        or not set(absorb_ids).issubset(current)
                        or any(unit["fact_type"] != "experience" for unit in locked)
                    ):
                        skipped.append({"id": pid, "reason": "invalid_skill_payload"})
                        continue

                    emb_list = await _encode_one(memory_engine.embeddings, trigger_desc)

                    existing_skill = await conn.fetchrow(
                        f"""
                        SELECT id::text AS id, version, source_memory_ids FROM {ms}
                        WHERE bank_id = $1 AND slug = $2 AND project_id IS NOT DISTINCT FROM $3::text
                        FOR UPDATE
                        """,
                        bank_id,
                        slug,
                        project_id,
                    )
                    if action_type == DreamActionType.REFINE_SKILL and (
                        not existing_skill or existing_skill["version"] != payload.get("expected_skill_version")
                    ):
                        skipped.append({"id": pid, "reason": "skill_changed"})
                        continue
                    if action_type == DreamActionType.CREATE_SKILL and existing_skill:
                        skipped.append({"id": pid, "reason": "skill_already_exists"})
                        continue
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
                            WHERE bank_id = $1 AND id = $2::uuid
                            """,
                            bank_id,
                            existing_skill["id"],
                            title,
                            trigger_desc,
                            json.dumps(emb_list) if emb_list is not None else None,
                            content_md,
                            target_scope,
                            json.dumps(merged_sources),
                        )
                    else:
                        inserted = await conn.fetchval(
                            f"""
                            INSERT INTO {ms}
                                (id, bank_id, slug, title, trigger_description, description_embedding,
                                 content_markdown, target_scope, project_id, version, source_memory_ids)
                            VALUES ($1::uuid, $2, $3, $4, $5, $6::jsonb, $7, $8, $9, 1, $10::jsonb)
                            ON CONFLICT DO NOTHING RETURNING id
                            """,
                            str(uuid.uuid4()),
                            bank_id,
                            slug,
                            title,
                            trigger_desc,
                            json.dumps(emb_list) if emb_list is not None else None,
                            content_md,
                            target_scope,
                            project_id,
                            json.dumps(sorted(set(absorb_ids) | set(source_ids))),
                        )
                        if inserted is None:
                            skipped.append({"id": pid, "reason": "skill_already_exists"})
                            continue

                    if (
                        purge_promoted_sources
                        and absorb_ids
                        and not global_skill
                        and not cross_project
                        and scope != "scope:shared"
                    ):
                        deleted = await memories.delete_memories(
                            conn=conn, ops=ops, fq_table=fq_table, bank_id=bank_id, unit_ids=absorb_ids
                        )
                        total_purged += int(deleted or 0)

                else:
                    skipped.append({"id": pid, "reason": "unsupported_action"})
                    continue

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

    return {
        "applied": applied,
        "skipped": skipped,
        "purged_memories": total_purged,
        "archived_memories": total_archived,
    }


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
