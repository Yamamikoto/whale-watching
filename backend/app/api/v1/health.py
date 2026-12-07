"""起動・DB 接続・スキーマ版のヘルスチェック（M0 の受け入れ確認用。§10 M0）。

設計書 §6.0(e) の API 一覧には未掲載の**追加エンドポイント**である（M0 の決定 D-7）。
起動可否と DB 接続・適用済みリビジョンを機械的に検証するために置く。
"""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.constants import CACHE_CONTROL_NO_STORE
from app.db.migrate import current_schema_revision
from app.db.session import ping_database
from app.errors import AppError
from app.schemas.health import HealthResponse
from app.trace import get_trace_id, new_trace_id

logger = structlog.get_logger(__name__)
router = APIRouter(tags=["system"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="起動・DB 接続・スキーマ版の確認（設計書 §10 M0）",
    responses={503: {"description": "DB に接続できない（DB_BUSY）"}},
)
async def read_health(request: Request, response: Response) -> HealthResponse:
    """DB へ 1 クエリ投げ、適用済みリビジョンを返す。失敗時は 503 のエラーモデル。"""
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    try:
        await ping_database()
    except SQLAlchemyError as exc:
        logger.warning("database ping failed", error_type=type(exc).__name__)
        raise AppError(
            "DB_BUSY",
            "データベースに接続できませんでした。時間をおいて再試行してください。",
            status_code=503,
            retryable=True,
        ) from exc
    revision = await current_schema_revision()
    trace_id = getattr(request.state, "trace_id", None) or get_trace_id() or new_trace_id()
    return HealthResponse(
        status="ok",
        db="ok",
        schema_revision=revision or "",
        app_env=get_settings().app_env,
        trace_id=str(trace_id),
    )
