"""trace_id の採番と伝搬（NFR-O1 / 設計書 §6.0(b)）。

- サーバー側で採番する（クライアントが送った `trace_id` は信用しない＝外部入力の不信頼）。
- 形式は `uuid4` の 36 桁文字列（`audit_logs.trace_id` / `pipeline_runs.trace_id` は String(36)）。
- 応答ヘッダ `X-Trace-ID` と、エラー本文の `trace_id` に同じ値を載せる。
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Final
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.constants import TRACE_ID_HEADER

_TRACE_ID: Final[ContextVar[str | None]] = ContextVar("trace_id", default=None)


def new_trace_id() -> str:
    """新しい trace_id（36 桁）。"""
    return str(uuid4())


def get_trace_id() -> str | None:
    """現在のリクエスト／タスクに紐づく trace_id（未設定なら None）。"""
    return _TRACE_ID.get()


def set_trace_id(trace_id: str) -> None:
    """バックグラウンドタスクなど、ミドルウェアの外で相関を引き継ぐための設定。"""
    _TRACE_ID.set(trace_id)


class TraceIdMiddleware(BaseHTTPMiddleware):
    """全リクエストに trace_id を採番し、応答ヘッダへ載せる。"""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        trace_id = new_trace_id()
        request.state.trace_id = trace_id
        token = _TRACE_ID.set(trace_id)
        try:
            response = await call_next(request)
        finally:
            _TRACE_ID.reset(token)
        response.headers[TRACE_ID_HEADER] = trace_id
        return response
