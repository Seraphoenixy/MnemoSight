"""Bank-scoped Dream run and proposal queries."""

from typing import TYPE_CHECKING, Any

from ..schema import fq_table
from .json_fields import parse_json_field

if TYPE_CHECKING:
    from ...models import RequestContext
    from ..memory_engine import MemoryEngine


async def list_dream_runs(
    memory: "MemoryEngine",
    *,
    bank_id: str,
    limit: int,
    request_context: "RequestContext",
) -> dict[str, Any]:
    """List runs for the authenticated bank."""
    await memory._authenticate_tenant(request_context)
    dr = fq_table("dream_runs")
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        rows = await conn.fetch(
            f"""
            SELECT id::text AS id, bank_id, operation_id::text AS operation_id,
                   status, modes, dry_run, stats, created_at, completed_at
            FROM {dr}
            WHERE bank_id = $1
            ORDER BY created_at DESC, id DESC
            LIMIT $2
            """,
            bank_id,
            limit,
        )
    runs = [
        {
            "id": r["id"],
            "bank_id": r["bank_id"],
            "operation_id": r["operation_id"],
            "status": r["status"],
            "modes": parse_json_field(r["modes"], []),
            "dry_run": bool(r["dry_run"]),
            "stats": parse_json_field(r["stats"], {}),
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "completed_at": r["completed_at"].isoformat() if r["completed_at"] else None,
        }
        for r in rows
    ]
    return {"bank_id": bank_id, "runs": runs}


async def list_dream_proposals(
    memory: "MemoryEngine",
    *,
    bank_id: str,
    limit: int,
    status: str,
    action_type: str | None,
    offset: int,
    request_context: "RequestContext",
) -> dict[str, Any]:
    """List proposals for the authenticated bank."""
    await memory._authenticate_tenant(request_context)
    dp = fq_table("dream_proposals")
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        counts = await conn.fetch(
            f"""SELECT action_type, count(*) AS count FROM {dp}
                WHERE bank_id = $1 AND status = $2 GROUP BY action_type""",
            bank_id,
            status,
        )
        rows = await conn.fetch(
            f"""
            SELECT id::text AS id, bank_id, run_id::text AS run_id, action_type, status,
                   confidence, source_memory_ids, source_snapshot, payload, rationale,
                   expires_at, created_at, resolved_at
            FROM {dp}
            WHERE bank_id = $1 AND status = $2
              AND ($3::text IS NULL OR action_type = $3)
            ORDER BY created_at DESC, id DESC
            LIMIT $4 OFFSET $5
            """,
            bank_id,
            status,
            action_type or None,
            limit,
            offset,
        )
    proposals = [
        {
            "id": r["id"],
            "bank_id": r["bank_id"],
            "run_id": r["run_id"],
            "action_type": r["action_type"],
            "status": r["status"],
            "confidence": float(r["confidence"]),
            "source_memory_ids": parse_json_field(r["source_memory_ids"], []),
            "source_snapshot": parse_json_field(r["source_snapshot"], []),
            "payload": parse_json_field(r["payload"], {}),
            "rationale": r["rationale"],
            "expires_at": r["expires_at"].isoformat() if r["expires_at"] else None,
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "resolved_at": r["resolved_at"].isoformat() if r["resolved_at"] else None,
        }
        for r in rows
    ]
    action_counts = {row["action_type"]: int(row["count"]) for row in counts}
    total = action_counts.get(action_type, 0) if action_type else sum(action_counts.values())
    return {
        "bank_id": bank_id,
        "proposals": proposals,
        "action_counts": action_counts,
        "total": total,
        "limit": limit,
        "offset": offset,
    }
