"""`/api/v1/configs/thresholds`（設計書 §6.0(e の 1 行目 / §4.14 / §7.4 / §6.10）。

- 参照は認証だけ（§6.0(e「GET は認証」）。更新は ADMIN（§6.10「経理が自分で閾値を上げる運用を
  認めない」。KPI の自己申告化を防ぐため）。
- 変更は `services/configs.py` に預け、**単一トランザクション**で `thresholds_audit` と
  `audit_logs` の両方へ残す（§4.14 / §8.2 F6-08）。
- 変更理由（comment）が混ざるため `Cache-Control: no-store` を付ける（§6.1）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import CACHE_CONTROL_NO_STORE
from app.db.session import get_session
from app.schemas.configs import (
    ThresholdConfigItem,
    ThresholdHistoryItem,
    ThresholdsGetResponse,
    ThresholdsUpdateRequest,
    ThresholdsUpdateResponse,
)
from app.security.deps import (
    CurrentUser,
    get_current_user,
    require_admin,
    require_csrf,
)
from app.services import configs as configs_service
from app.services.configs import ThresholdHistoryRow, ThresholdRow
from app.trace import get_trace_id, new_trace_id

router = APIRouter(prefix="/configs", tags=["configs"])


def _to_item(row: ThresholdRow) -> ThresholdConfigItem:
    """§4.14 の列をそのまま見せる（UI の「現在値」表示はここが正。値の解釈を二重にしない）。"""
    return ThresholdConfigItem(
        key=row.key,
        value=row.value,
        value_type=row.value_type,
        allowed_min=row.allowed_min,
        allowed_max=row.allowed_max,
        description=row.description,
        updated_at=row.updated_at,
        updated_by_user_code=row.updated_by_user_code,
    )


def _to_history_item(row: ThresholdHistoryRow) -> ThresholdHistoryItem:
    """`thresholds_audit` の 1 行（§7.4 で時系列に並べる）。"""
    return ThresholdHistoryItem(
        id=row.id,
        config_key=row.config_key,
        old_value=row.old_value,
        new_value=row.new_value,
        effective_from=row.effective_from,
        updated_by_user_code=row.updated_by_user_code,
        comment=row.comment,
        created_at=row.created_at,
    )


@router.get(
    "/thresholds",
    response_model=ThresholdsGetResponse,
    summary="閾値・期限の現在値と変更履歴（§6.0(e「GET は認証」。§7.4 の表示）",
)
async def read_thresholds(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> ThresholdsGetResponse:
    """設定の現在値と変更履歴（§7.4 の「現在値 + 変更後の影響レンジ」の数据）。"""
    del user  # 認証だけを通す（この応答に個人情報はないが、§6.1 に合わせて no-store を付ける）
    items = await configs_service.load_threshold_rows(db)
    history = await configs_service.load_threshold_history(db)
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return ThresholdsGetResponse(
        items=[_to_item(row) for row in items],
        history=[_to_history_item(row) for row in history],
    )


@router.put(
    "/thresholds",
    response_model=ThresholdsUpdateResponse,
    summary="閾値・期限の設定変更（ADMIN のみ。§6.10 / §4.14 の両方に記録する）",
    responses={
        400: {"description": "型違い・`allowed_min` / `allowed_max` 外・UNKNOWN_CONFIG_KEY"},
        403: {"description": "`FORBIDDEN_ROLE`（ACCOUNTING・AUDITOR・APPLICANT）"},
    },
)
async def update_thresholds(
    payload: ThresholdsUpdateRequest,
    response: Response,
    user: Annotated[
        CurrentUser, Depends(require_admin)
    ],  # 設定変更は ADMIN だけ（§6.10 / §8.2 F6-07）
    _csrf: Annotated[None, Depends(require_csrf)],
) -> ThresholdsUpdateResponse:
    """設定を変更し、変更履歴と監査（CONFIG_CHANGE）の両方へ残す（§4.14 / §8.2 F6-08）。"""
    result = await configs_service.update_thresholds(
        actor_user_id=user.user_id,
        thresholds=dict(payload.thresholds),
        comment=payload.comment,
        trace_id=get_trace_id() or new_trace_id(),
    )
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return ThresholdsUpdateResponse(
        items=[_to_item(row) for row in result.items],
        updated_keys=result.updated_keys,
        audit_log_id=result.audit_log_id,
        thresholds_audit_ids=result.thresholds_audit_ids,
        history=[_to_history_item(row) for row in result.history],
    )
