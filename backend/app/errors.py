"""API のエラーモデルと例外ハンドラ（設計書 §6.0(b) / §08 §4）。

全 API のエラー応答は次の形に統一する::

    {"error": {"code": str, "message": str, "trace_id": str, "retryable": bool,
               "details": [{"field": str, "message": str, "type": str}]}}

- 本文に PII・生 OCR・秘密値を載せない（§5.1 / NFR-S3）。
- 想定内のエラーは `AppError` を投げ、ハンドラ 1 箇所で変換する（API ごとに形を変えない）。
"""

from __future__ import annotations

import logging
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.constants import CACHE_CONTROL_NO_STORE, TRACE_ID_HEADER
from app.trace import get_trace_id, new_trace_id

logger = logging.getLogger(__name__)

# status_code -> (code, 既定メッセージ, retryable)
_STATUS_DEFAULTS: Final[dict[int, tuple[str, str, bool]]] = {
    400: ("VALIDATION_ERROR", "入力内容を確認してください。", False),
    401: ("AUTH_REQUIRED", "ログインが必要です。", False),
    403: ("FORBIDDEN_ROLE", "この操作は許可されていません。", False),
    404: ("NOT_FOUND", "対象が見つかりません。", False),
    409: ("CONFLICT_VERSION", "他の操作と競合しました。内容を確認して再入力してください。", True),
    422: ("BUSINESS_RULE_BLOCKED", "業務ルールにより処理できませんでした。", False),
    429: ("RATE_LIMITED", "試行回数が上限に達しました。時間をおいて再試行してください。", True),
    500: ("INTERNAL_ERROR", "処理できませんでした。時間をおいて再試行してください。", True),
    503: ("DB_BUSY", "混み合っています。少し時間をおいてください。", True),
}


class AppError(Exception):
    """想定内のエラー（バリデーション・権限・状態遷移・レート制限など）。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        retryable: bool = False,
        details: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.details = details or []
        # `Retry-After`（429）など、エラー応答に必要なヘッダ（§5.8 / §6.0(b)）
        self.headers = headers or {}


def _trace_id_of(request: Request) -> str:
    from_state = getattr(request.state, "trace_id", None)
    if isinstance(from_state, str) and from_state:
        return from_state
    return get_trace_id() or new_trace_id()


def error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    retryable: bool,
    details: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """§6.0(b) の形の JSON 応答を作る（`trace_id` と `Cache-Control` を必ず付ける）。"""
    trace_id = _trace_id_of(request)
    payload: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
            "trace_id": trace_id,
            "retryable": retryable,
            "details": details or [],
        }
    }
    response_headers = dict(headers or {})
    response_headers[TRACE_ID_HEADER] = trace_id
    response_headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers=response_headers,
    )


async def handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, AppError):  # pragma: no cover - 型の網羅性のための防御
        raise exc
    return error_response(
        request,
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        retryable=exc.retryable,
        details=exc.details,
        headers=exc.headers,
    )


async def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):  # pragma: no cover - 同上
        raise exc
    details = [
        {
            "field": ".".join(str(part) for part in error.get("loc", ())),
            "message": str(error.get("msg", "")),
            "type": str(error.get("type", "")),
        }
        for error in exc.errors()
    ]
    code, message, retryable = _STATUS_DEFAULTS[400]
    return error_response(
        request,
        status_code=400,
        code=code,
        message=message,
        retryable=retryable,
        details=details,
    )


async def handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):  # pragma: no cover - 同上
        raise exc
    status_code = exc.status_code
    code, message, retryable = _STATUS_DEFAULTS.get(
        status_code,
        (
            "INTERNAL_ERROR" if status_code >= 500 else "VALIDATION_ERROR",
            "リクエストを処理できませんでした。",
            status_code >= 500,
        ),
    )
    return error_response(
        request,
        status_code=status_code,
        code=code,
        message=message,
        retryable=retryable,
    )


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    trace_id = _trace_id_of(request)
    logger.exception(
        "unhandled error", extra={"trace_id": trace_id, "error_type": type(exc).__name__}
    )
    code, message, retryable = _STATUS_DEFAULTS[500]
    return error_response(
        request,
        status_code=500,
        code=code,
        message=message,
        retryable=retryable,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """エラーモデルの変換を 1 箇所に集約する（§8.2 G7-01）。"""
    app.add_exception_handler(AppError, handle_app_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(Exception, handle_unexpected_error)
