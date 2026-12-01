"""HTTP routes for Dream consolidation, proposal review, and managed skills."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..engine.dream import apply_dream_proposals, reject_dream_proposals
from ..engine.dream.models import ManagedSkillBundle, ManagedSkillPage
from ..engine.dream.queries import list_dream_proposals as query_proposals
from ..engine.dream.queries import list_dream_runs as query_runs
from ..engine.dream.skills import get_managed_skill_bundle, list_managed_skills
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
        description="When true, automatically applies high-confidence exact duplicates",
    )
    max_llm_calls: int = Field(default=30, ge=1, le=200, description="LLM call budget cap for this run")
    project_id: str | None = Field(
        default=None, min_length=1, max_length=512, description="Limit the run to this project's memory scope"
    )


class DreamTriggerResponse(BaseModel):
    """Response from triggering an async Dream operation."""

    operation_id: str
    deduplicated: bool = False


class DreamApplyRequest(BaseModel):
    """Request body for applying selected Dream proposals."""

    proposal_ids: list[str] = Field(min_length=1)
    purge_promoted_sources: bool = Field(
        default=False,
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
                project_id=body.project_id,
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
            return await query_runs(
                request.app.state.memory,
                bank_id=bank_id,
                limit=limit,
                request_context=rc,
            )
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
            return await query_proposals(
                request.app.state.memory,
                bank_id=bank_id,
                limit=limit,
                status=status,
                action_type=action_type,
                offset=offset,
                request_context=rc,
            )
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
        response_model=ManagedSkillPage,
    )
    async def list_bank_skills(
        bank_id: str,
        request: Request,
        project_id: str | None = Query(default=None, min_length=1, max_length=512),
        include_all: bool = Query(default=False),
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        rc: RequestContext = Depends(get_request_context),
    ) -> ManagedSkillPage:
        try:
            return await list_managed_skills(
                request.app.state.memory,
                bank_id=bank_id,
                project_id=project_id,
                include_all=include_all,
                limit=limit,
                offset=offset,
                request_context=rc,
            )
        except Exception as exc:
            raise _to_http_error(exc) from exc

    @router.get(
        f"{SKILLS_PREFIX}/{{slug}}/bundle",
        summary="Get SKILL.md bundle for local host sync",
        operation_id="get_bank_skill_bundle",
        response_model=ManagedSkillBundle,
    )
    async def get_skill_bundle(
        bank_id: str,
        slug: str,
        request: Request,
        project_id: str | None = Query(default=None, min_length=1, max_length=512),
        rc: RequestContext = Depends(get_request_context),
    ) -> ManagedSkillBundle:
        try:
            bundle = await get_managed_skill_bundle(
                request.app.state.memory,
                bank_id=bank_id,
                slug=slug,
                project_id=project_id,
                request_context=rc,
            )
            if bundle is None:
                raise HTTPException(status_code=404, detail=f"Skill '{slug}' not found")
            return bundle
        except Exception as exc:
            raise _to_http_error(exc) from exc

    use_unknown_params_routes(router)
    return router
