"""閾値・期限設定の読み書き（設計書 §4.14 / §6.0(e / §6.10。内部サービス。

- 値の正は `system_configs`（§4.14）。ここでは **許容キー・型・範囲・上下関係の検証だけ**をして、
  業務の閾値をコードに書かない（§4.14 / D4-19 と同じ規律）。
- 変更は `thresholds_audit`（変更ログ）と `audit_logs`（CONFIG_CHANGE）の **両方** に残す
  （§4.14 / §8.2 F6-08）。呼び出し 1 回は単一のトランザクションで、片方だけ残る状態を作らない
  （§6.0(d）。
- `GET /audit/kpi` も同じ読み口を使う（§6.8「`thresholds` の値を伴って返す」。設定の読み口を
 増やさない）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    AUDIT_EVENT_CONFIG_CHANGED,
    CONFIG_HISTORY_LIMIT,
    TUNABLE_CONFIG_KEYS,
    ActorType,
    AuditStage,
    ConfigValueType,
)
from app.db.models import SystemConfig, ThresholdAudit, User
from app.db.session import session_scope
from app.errors import AppError
from app.services import audit_chain

_UNKNOWN_KEY_MESSAGE = "変更できる設定ではありません。設定名を確認してください。"
_RANGE_MESSAGE = "設定値が許容範囲（allowed_min / allowed_max）を超えています。"
_ORDER_MESSAGE = "YELLOW は GREEN より十分（0.01 以上）小さい値にしてください。"
#: §4.14 の `yellow_threshold` の note が示す間隔（上限は green − 0.01）。比較に使う幅
_GREEN_YELLOW_GAP: Final[float] = 0.01
_FLOAT_TOLERANCE: Final[float] = 1e-9


@dataclass(frozen=True)
class ThresholdRow:
    """`system_configs` の 1 行 + 変更した人の語（§7.4 の現在値表示に載せる形）。"""

    key: str
    value: str
    value_type: str
    allowed_min: str | None
    allowed_max: str | None
    description: str | None
    updated_at: datetime | None
    updated_by_user_code: str | None


@dataclass(frozen=True)
class ThresholdHistoryRow:
    """`thresholds_audit` の 1 行（§4.14 の変更ログ。§7.4 で時系列に並べる）。"""

    id: int
    config_key: str
    old_value: str | None
    new_value: str
    effective_from: datetime
    updated_by_user_code: str | None
    comment: str | None
    created_at: datetime


@dataclass(frozen=True)
class ThresholdUpdateResult:
    """更新後の設定と、追記した 2 種類の語（§8.2 F6-08 はこの両方を見る）。"""

    items: list[ThresholdRow]
    updated_keys: list[str]
    audit_log_id: int
    thresholds_audit_ids: list[int]
    history: list[ThresholdHistoryRow]


def utc_now() -> datetime:
    """UTC 現在時刻（DB の DATETIME に合わせる naive 表現。§4.0 / §5.7 と同じ形）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _config_error(field: str, message: str, reason: str) -> AppError:
    return AppError(
        "VALIDATION_ERROR",
        message,
        status_code=400,
        details=[{"field": field, "message": message, "type": reason}],
    )


async def _user_codes(db: AsyncSession, user_ids: set[int]) -> dict[int, str]:
    """`updated_by` の ID から公開する user_code だけを引く（氏名は出さない。§6.1）。"""
    if not user_ids:
        return {}
    rows = (await db.execute(select(User.id, User.user_code).where(User.id.in_(user_ids)))).all()
    return {int(user_id): str(user_code) for user_id, user_code in rows}


def _to_row(config: SystemConfig, user_code: str | None) -> ThresholdRow:
    return ThresholdRow(
        key=str(config.key),
        value=str(config.value),
        value_type=str(config.value_type),
        allowed_min=None if config.allowed_min is None else str(config.allowed_min),
        allowed_max=None if config.allowed_max is None else str(config.allowed_max),
        description=None if config.description is None else str(config.description),
        updated_at=config.updated_at,
        updated_by_user_code=user_code,
    )


async def load_threshold_rows(db: AsyncSession) -> list[ThresholdRow]:
    """変更できる設定キーだけを、決まった順で読み出す（§4.14 / §6.10 の対象のみ）。"""
    rows = list(
        (
            await db.scalars(
                select(SystemConfig).where(SystemConfig.key.in_(TUNABLE_CONFIG_KEYS))
            )
        ).all()
    )
    changed_by = {int(row.updated_by) for row in rows if row.updated_by is not None}
    codes = await _user_codes(db, changed_by)
    by_key = {str(row.key): row for row in rows}
    ordered = [by_key[key] for key in TUNABLE_CONFIG_KEYS if key in by_key]
    return [
        _to_row(
            row,
            codes.get(int(row.updated_by)) if row.updated_by is not None else None,
        )
        for row in ordered
    ]


async def load_threshold_history(
    db: AsyncSession, *, limit: int = CONFIG_HISTORY_LIMIT
) -> list[ThresholdHistoryRow]:
    """変更履歴を新しい順で返す（§7.4 の表示。既定は直近 50 件）。"""
    rows = list(
        (
            await db.scalars(
                select(ThresholdAudit).order_by(ThresholdAudit.id.desc()).limit(limit)
            )
        ).all()
    )
    changed_by = {int(row.updated_by) for row in rows if row.updated_by is not None}
    codes = await _user_codes(db, changed_by)
    return [
        ThresholdHistoryRow(
            id=int(row.id),
            config_key=str(row.config_key),
            old_value=None if row.old_value is None else str(row.old_value),
            new_value=str(row.new_value),
            effective_from=row.effective_from,
            updated_by_user_code=(
                codes.get(int(row.updated_by)) if row.updated_by is not None else None
            ),
            comment=None if row.comment is None else str(row.comment),
            created_at=row.created_at,
        )
        for row in rows
    ]


def _parse_value(config: SystemConfig, raw: str) -> float:
    """§4.14 の `value_type` と `allowed_min` / `allowed_max` の範囲で値を検証する（丸めない）。"""
    value_type = str(config.value_type)
    if value_type == ConfigValueType.INT.value:
        try:
            parsed = float(int(raw))
        except ValueError as exc:
            raise _config_error(str(config.key), "整数で指定してください。", "type") from exc
    elif value_type == ConfigValueType.FLOAT.value:
        try:
            parsed = float(raw)
        except ValueError as exc:
            raise _config_error(str(config.key), "数値で指定してください。", "type") from exc
    else:
        # bool は設定変更の対象にしない（§4.14 のとおり、切替語はチューニングしない）
        raise _config_error(str(config.key), _UNKNOWN_KEY_MESSAGE, "value_type")
    if config.allowed_min is not None and parsed < float(str(config.allowed_min)):
        raise _config_error(str(config.key), _RANGE_MESSAGE, "allowed_min")
    if config.allowed_max is not None and parsed > float(str(config.allowed_max)):
        raise _config_error(str(config.key), _RANGE_MESSAGE, "allowed_max")
    return parsed


def _current_value(config: SystemConfig) -> float | None:
    """変更対象外のキーについて、現在の値を数値として読む（上下関係の検査に使う）。

     型の違う値（bool 等）は対象にしないので `None` を返す（§4.14 の value_type に対応させる）。
    """
    value_type = str(config.value_type)
    try:
        if value_type == ConfigValueType.INT.value:
            return float(int(str(config.value)))
        if value_type == ConfigValueType.FLOAT.value:
            return float(str(config.value))
    except ValueError:
        return None
    return None


def _validate_relationship(merged: dict[str, float]) -> None:
    """§4.14 の `yellow_threshold` の note（上限は green − 0.01 を実行時に検証する）をここでやる。

    変更リクエストに `green_threshold` が混ざっていなくても、**現在の値と組で**検査する
    （YELLOW ≥ GREEN の状態を許さないための §4.14 の注記そのもの）。
    """
    green = merged.get("green_threshold")
    yellow = merged.get("yellow_threshold")
    if green is None or yellow is None:
        return
    upper = green - _GREEN_YELLOW_GAP
    if yellow > upper + _FLOAT_TOLERANCE:
        raise _config_error("yellow_threshold", _ORDER_MESSAGE, "threshold_order")


def _unknown_key_error(keys: list[str]) -> AppError:
    return AppError(
        "UNKNOWN_CONFIG_KEY",
        _UNKNOWN_KEY_MESSAGE,
        status_code=400,
        details=[
            {"field": key, "message": _UNKNOWN_KEY_MESSAGE, "type": "unknown_key"} for key in keys
        ],
    )


async def update_thresholds(
    *,
    actor_user_id: int,
    thresholds: dict[str, str],
    comment: str | None,
    trace_id: str,
) -> ThresholdUpdateResult:
    """設定を変更し、変更履歴と監査の両方へ残す（§4.14 / F6-08。単一トランザクション）。"""
    unknown = sorted(key for key in thresholds if key not in TUNABLE_CONFIG_KEYS)
    if unknown:
        raise _unknown_key_error(unknown)
    async with session_scope() as db:
        return await _apply_update(
            db,
            actor_user_id=actor_user_id,
            thresholds=thresholds,
            comment=comment,
            trace_id=trace_id,
        )


async def _apply_update(
    db: AsyncSession,
    *,
    actor_user_id: int,
    thresholds: dict[str, str],
    comment: str | None,
    trace_id: str,
) -> ThresholdUpdateResult:
    """`update_thresholds` の実作業（単一トランザクションの中で実行する）。"""
    now = utc_now()
    all_rows = {
        str(row.key): row
        for row in (
            await db.scalars(select(SystemConfig).where(SystemConfig.key.in_(TUNABLE_CONFIG_KEYS)))
        ).all()
    }
    configs = {key: row for key, row in all_rows.items() if key in thresholds}
    # 現在の値を土にして、リクエストされた値だけを上に载せる（§4.14 の上下関係は組で見る）
    merged: dict[str, float] = {}
    for key in TUNABLE_CONFIG_KEYS:
        current = _current_value(all_rows[key]) if key in all_rows else None
        if current is not None:
            merged[key] = current
    for key in sorted(thresholds):
        config = configs.get(key)
        if config is None:
            raise _unknown_key_error([key])
        merged[key] = _parse_value(config, str(thresholds[key]))
    _validate_relationship(merged)

    audit_ids: list[int] = []
    old_snapshot: dict[str, Any] = {}
    new_snapshot: dict[str, Any] = {}
    for key in sorted(thresholds):
        config = configs[key]
        old_value = str(config.value)
        new_value = str(thresholds[key])
        config.value = new_value
        config.updated_by = actor_user_id
        config.updated_at = now
        history = ThresholdAudit(
            config_key=key,
            old_value=old_value,
            new_value=new_value,
            effective_from=now,
            updated_by=actor_user_id,
            comment=comment,
        )
        db.add(history)
        await db.flush()
        audit_ids.append(int(history.id))
        old_snapshot[key] = old_value
        new_snapshot[key] = new_value

    audit_log = await audit_chain.append_audit_event(
        db,
        trace_id=trace_id,
        stage=AuditStage.CONFIG_CHANGE.value,
        event_code=AUDIT_EVENT_CONFIG_CHANGED,
        actor_type=ActorType.HUMAN.value,
        actor_user_id=actor_user_id,
        input_snapshot={"thresholds": old_snapshot},
        output_snapshot={
            "thresholds": new_snapshot,
            "comment_provided": comment is not None,
        },
        execution_time_ms=0,
    )
    return ThresholdUpdateResult(
        items=await load_threshold_rows(db),
        updated_keys=sorted(thresholds),
        audit_log_id=int(audit_log.id),
        thresholds_audit_ids=audit_ids,
        history=await load_threshold_history(db),
    )
