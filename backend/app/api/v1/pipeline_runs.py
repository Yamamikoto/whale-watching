"""`GET /api/v1/pipeline-runs/{id}`（設計書 §6.0(e)(f) / §4.11）。

- 応答の `stage_progress` がポーリングの正（`stage` と `percent` を含む。UI は 2 秒以内に追う）。
- 見られるのは**申請者本人**と `ACCOUNTING` / `ADMIN` / `AUDITOR`（§6.7）。権限外は 404 に寄せる。
"""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import CACHE_CONTROL_NO_STORE, RoleCode
from app.db.models import ExpenseClaim, PipelineRun
from app.db.session import get_session
from app.errors import AppError
from app.schemas.pipeline import PipelineRunResponse, PipelineRunStatusLiteral
from app.security.deps import CurrentUser, get_current_user

router = APIRouter(prefix="/pipeline-runs", tags=["pipeline"])

_REVIEW_ROLES: frozenset[str] = frozenset(
    {RoleCode.ACCOUNTING.value, RoleCode.ADMIN.value, RoleCode.AUDITOR.value}
)


@router.get(
    "/{run_id}",
    response_model=PipelineRunResponse,
    summary="パイプライン実行状況のポーリング（stage_progress・latency）",
    responses={404: {"description": "存在しない / 閲覧権がない"}},
)
async def read_pipeline_run(
    run_id: int,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> PipelineRunResponse:
    """実行状況を返す（`Cache-Control: no-store`。§6.1）。"""
    run = await db.get(PipelineRun, run_id)
    if run is None:
        raise AppError("NOT_FOUND", "実行状況が見つかりません。", status_code=404)
    claim = await db.get(ExpenseClaim, int(run.claim_id))
    visible = claim is not None and (
        int(claim.applicant_id) == user.user_id or user.role_code.value in _REVIEW_ROLES
    )
    if not visible:
        raise AppError("NOT_FOUND", "実行状況が見つかりません。", status_code=404)

    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    progress = run.stage_progress if isinstance(run.stage_progress, dict) else {}
    return PipelineRunResponse(
        pipeline_run_id=int(run.id),
        claim_id=int(run.claim_id),
        kind=str(run.kind),
        status=cast(PipelineRunStatusLiteral, str(run.status)),
        trace_id=str(run.trace_id),
        stage_progress=progress,
        error_code=run.error_code,
        deterministic_latency_ms=run.deterministic_latency_ms,
        llm_latency_ms=run.llm_latency_ms,
        total_latency_ms=run.total_latency_ms,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )
