"""FastAPI エントリポイント（設計書 §2.2 / §4.18）。

起動時（lifespan）に次を順に行い、1 つでも失敗したら**起動しない**（fail-fast。§8.2 J-M3）:

1. 構造化ログの設定（NFR-O1）
2. `APP_ENV=prod` の必須設定検査（`SESSION_SECRET_KEY` が無ければ起動しない。M1 レビュー R-2）
3. `data/` ディレクトリの作成（§2.4）
4. SQLite の能力確認（版・FTS5/trigram。§4.15 / U-3）
5. `alembic upgrade head`（冪等・既存 DB 保護。§4.18）
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.api.v1 import api_router
from app.config import ensure_data_dirs, get_settings, validate_production_settings
from app.constants import SECURITY_HEADERS, TRACE_ID_HEADER
from app.db.migrate import run_startup_migrations
from app.db.session import check_sqlite_capabilities, dispose_engine
from app.errors import register_exception_handlers
from app.logging_config import configure_logging
from app.trace import TraceIdMiddleware

logger = structlog.get_logger(__name__)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """全応答にセキュリティヘッダを付ける（設計書 §5.8）。

    値は `app.constants.SECURITY_HEADERS` に集約する（CSP は自己由来のみ）。
    既にハンドラが設定したヘッダは上書きしない（`setdefault` 相当）。
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        for header, value in SECURITY_HEADERS:
            if header not in response.headers:
                response.headers[header] = value
        return response


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    # prod は必須の設定が欠けたまま起動しない（M1 レビュー R-2。dev/test は何も言わない）
    validate_production_settings(settings)
    ensure_data_dirs()
    await asyncio.to_thread(check_sqlite_capabilities)
    revision = await run_startup_migrations()
    logger.info("app started", app_env=settings.app_env, schema_revision=revision)
    try:
        yield
    finally:
        await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title="経費精算AIエージェント API",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.add_middleware(TraceIdMiddleware)
    # §5.8: X-Content-Type-Options / X-Frame-Options / Referrer-Policy / CSP
    application.add_middleware(SecurityHeadersMiddleware)
    if settings.cors_origins:
        # §6.1: 既定は Next.js のリバースプロキシ（同一オリジン）で CORS 不要。
        # 直接結ぶ構成のときだけ明示的なオリジンを許可する（ワイルドカード不可）。
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Content-Type", "X-CSRF-Token", "Idempotency-Key", TRACE_ID_HEADER],
            expose_headers=[TRACE_ID_HEADER, "Idempotency-Replayed"],
            max_age=600,
        )
    register_exception_handlers(application)
    application.include_router(api_router, prefix="/api/v1")
    return application


app = create_app()
