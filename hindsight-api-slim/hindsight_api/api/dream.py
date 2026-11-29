"""HTTP routes for Dream consolidation, proposal review, and managed skills."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..engine.dream import apply_dream_proposals, reject_dream_proposals
from ..engine.dream.json_fields import parse_json_field
from ..engine.schema import fq_table
from ..extensions.tenant import AuthenticationError
from ..models import RequestContext
from .unknown_params import use_unknown_params_routes

PREFIX = "/v1/default/banks/{bank_id}/dream"
SKILLS_PREFIX = "/v1/default/banks/{bank_id}/skills"


class DreamRunRequest(BaseModel):
    """Request body for triggering a Dream run on a bank."""

    modes: list[Literal["compact", "prune", "promote_rules", "promote_skills"]] = Field(
        default=["compact", "prune", "promote_rules", "promote_skills"],
        description="Dream phases to run",
    )
    dry_run: bool = Field(default=False, description="When true, evaluates without persisting proposals")
    auto_apply_high_confidence: bool = Field(
        default=False,
        description="When true, automatically applies high-confidence exact/near-exact merges",
    )
    max_llm_calls: int = Field(default=30, ge=1, le=200, description="LLM call budget cap for this run")


class DreamTriggerResponse(BaseModel):
    """Response from triggering an async Dream operation."""

    operation_id: str
    deduplicated: bool = False


class DreamApplyRequest(BaseModel):
    """Request body for applying selected Dream proposals."""

    proposal_ids: list[str] = Field(min_length=1)
    purge_promoted_sources: bool = Field(
        default=True,
        description="When true, physically purges absorbed procedural memories after Skill creation/refinement",
    )


class DreamRejectRequest(BaseModel):
    """Request body for rejecting selected Dream proposals."""

    proposal_ids: list[str] = Field(min_length=1)
    cooldown_days: int = Field(default=30, ge=1, le=365)


def _to_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AuthenticationError):
        return HTTPException(status_code=401, detail=str(exc))
    if isinstance(exc, HTTPException):
        return exc
    return HTTPException(status_code=400, detail=str(exc))


def build_router(get_request_context: Callable) -> APIRouter:
    """Build Dream & Managed Skills HTTP router."""
    router = APIRouter(tags=["Dream"])

    @router.post(
        f"{PREFIX}",
        response_model=DreamTriggerResponse,
        summary="Trigger an async Dream consolidation run",
        operation_id="trigger_dream",
    )
    async def trigger_dream(
        bank_id: str,
        body: DreamRunRequest,
        request: Request,
        rc: RequestContext = Depends(get_request_context),
    ) -> DreamTriggerResponse:
        try:
            res = await request.app.state.memory.submit_async_dream(
                bank_id=bank_id,
                request_context=rc,
                modes=body.modes,
                dry_run=body.dry_run,
                auto_apply_high_confidence=body.auto_apply_high_confidence,
                max_llm_calls=body.max_llm_calls,
            )
            return DreamTriggerResponse(
                operation_id=str(res["operation_id"]),
                deduplicated=bool(res.get("deduplicated", False)),
            )
        except Exception as exc:
            raise _to_http_error(exc) from exc

    @router.get(
        f"{PREFIX}/runs",
        summary="List recent Dream runs for a bank",
        operation_id="list_dream_runs",
    )
    async def list_dream_runs(
        bank_id: str,
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        rc: RequestContext = Depends(get_request_context),
    ) -> dict[str, Any]:
        try:
            memory = request.app.state.memory
            await memory._authenticate_tenant(rc)
            dr = fq_table("dream_runs")
            async with memory._pool.acquire() as conn:
                rows = await conn.fetch(
                    f"""
                    SELECT id::text AS id, bank_id, operation_id::text AS operation_id,
                           status, modes, dry_run, stats, created_at, completed_at
                    FROM {dr}
                    WHERE bank_id = $1
                    ORDER BY created_at DESC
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
        except Exception as exc:
            raise _to_http_error(exc) from exc

    @router.get(
        f"{PREFIX}/proposals",
        summary="List Dream proposals for review",
        operation_id="list_dream_proposals",
    )
    async def list_dream_proposals(
        bank_id: str,
        request: Request,
        status: str = Query(default="pending"),
        action_type: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        rc: RequestContext = Depends(get_request_context),
    ) -> dict[str, Any]:
        try:
            memory = request.app.state.memory
            await memory._authenticate_tenant(rc)
            dp = fq_table("dream_proposals")
            async with memory._pool.acquire() as conn:
                if action_type:
                    rows = await conn.fetch(
                        f"""
                        SELECT id::text AS id, bank_id, run_id::text AS run_id, action_type, status,
                               confidence, source_memory_ids, source_snapshot, payload, rationale,
                               expires_at, created_at, resolved_at
                        FROM {dp}
                        WHERE bank_id = $1 AND status = $2 AND action_type = $3
                        ORDER BY created_at DESC
                        LIMIT $4 OFFSET $5
                        """,
                        bank_id,
                        status,
                        action_type,
                        limit,
                        offset,
                    )
                else:
                    rows = await conn.fetch(
                        f"""
                        SELECT id::text AS id, bank_id, run_id::text AS run_id, action_type, status,
                               confidence, source_memory_ids, source_snapshot, payload, rationale,
                               expires_at, created_at, resolved_at
                        FROM {dp}
                        WHERE bank_id = $1 AND status = $2
                        ORDER BY created_at DESC
                        LIMIT $3 OFFSET $4
                        """,
                        bank_id,
                        status,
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
            return {"bank_id": bank_id, "proposals": proposals}
        except Exception as exc:
            raise _to_http_error(exc) from exc

    @router.post(
        f"{PREFIX}/proposals/apply",
        summary="Apply approved Dream proposals",
        operation_id="apply_dream_proposals",
    )
    async def apply_proposals(
        bank_id: str,
        body: DreamApplyRequest,
        request: Request,
        rc: RequestContext = Depends(get_request_context),
    ) -> dict[str, Any]:
        try:
            memory = request.app.state.memory
            await memory._authenticate_tenant(rc)
            return await apply_dream_proposals(
                memory,
                bank_id,
                body.proposal_ids,
                purge_promoted_sources=body.purge_promoted_sources,
                request_context=rc,
            )
        except Exception as exc:
            raise _to_http_error(exc) from exc

    @router.post(
        f"{PREFIX}/proposals/reject",
        summary="Reject Dream proposals with cooldown suppression",
        operation_id="reject_dream_proposals",
    )
    async def reject_proposals(
        bank_id: str,
        body: DreamRejectRequest,
        request: Request,
        rc: RequestContext = Depends(get_request_context),
    ) -> dict[str, Any]:
        try:
            memory = request.app.state.memory
            await memory._authenticate_tenant(rc)
            return await reject_dream_proposals(
                memory,
                bank_id,
                body.proposal_ids,
                cooldown_days=body.cooldown_days,
            )
        except Exception as exc:
            raise _to_http_error(exc) from exc

    @router.get(
        f"{SKILLS_PREFIX}",
        summary="List managed procedural skills for a bank",
        operation_id="list_bank_skills",
    )
    async def list_bank_skills(
        bank_id: str,
        request: Request,
        rc: RequestContext = Depends(get_request_context),
    ) -> dict[str, Any]:
        try:
            memory = request.app.state.memory
            await memory._authenticate_tenant(rc)
            ms = fq_table("managed_skills")
            async with memory._pool.acquire() as conn:
                rows = await conn.fetch(
                    f"""
                    SELECT id::text AS id, bank_id, slug, title, trigger_description,
                           target_scope, version, source_memory_ids, created_at, updated_at
                    FROM {ms}
                    WHERE bank_id = $1
                    ORDER BY updated_at DESC
                    """,
                    bank_id,
                )
            skills = [
                {
                    "id": r["id"],
                    "bank_id": r["bank_id"],
                    "slug": r["slug"],
                    "title": r["title"],
                    "trigger_description": r["trigger_description"],
                    "target_scope": r["target_scope"],
                    "version": int(r["version"]),
                    "source_memory_ids": parse_json_field(r["source_memory_ids"], []),
                    "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                }
                for r in rows
            ]
            return {"bank_id": bank_id, "skills": skills}
        except Exception as exc:
            raise _to_http_error(exc) from exc

    @router.get(
        f"{SKILLS_PREFIX}/{{slug}}/bundle",
        summary="Get SKILL.md bundle for local host sync",
        operation_id="get_bank_skill_bundle",
    )
    async def get_skill_bundle(
        bank_id: str,
        slug: str,
        request: Request,
        rc: RequestContext = Depends(get_request_context),
    ) -> dict[str, Any]:
        try:
            memory = request.app.state.memory
            await memory._authenticate_tenant(rc)
            ms = fq_table("managed_skills")
            async with memory._pool.acquire() as conn:
                row = await conn.fetchrow(
                    f"""
                    SELECT slug, title, trigger_description, content_markdown, target_scope, version, updated_at
                    FROM {ms}
                    WHERE bank_id = $1 AND slug = $2
                    """,
                    bank_id,
                    slug,
                )
            if not row:
                raise HTTPException(status_code=404, detail=f"Skill '{slug}' not found")
            return {
                "bank_id": bank_id,
                "slug": row["slug"],
                "title": row["title"],
                "trigger_description": row["trigger_description"],
                "content_markdown": row["content_markdown"],
                "target_scope": row["target_scope"],
                "version": int(row["version"]),
                "relative_path": f".agents/skills/{row['slug']}/SKILL.md",
                "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
            }
        except Exception as exc:
            raise _to_http_error(exc) from exc

    use_unknown_params_routes(router)
    return router
