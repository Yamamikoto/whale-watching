"""`/api/v1/audit`（設計書 §6.8 / §6.9 / §8.3 / §5.7）。

- `POST /verify`: 監査ログのハッシュ連鎖を全行（または指定範囲）で検証し、最初の不一致 `id` を返す。
- `GET /events` / `GET /events/{id}` / `GET /export`: 検索（§6.9）・詳細・JSON 書き出し。
- `GET /kpi`: §8.3 の KPI を **分子・分母・`thresholds` つき**で返す（§6.8 の表と §8.3 の注記）。
- **更新・削除の API は作らない**（追記専用。§4.13）。
- 期間指定は **JST 境界で変換してから UTC に落として検索**する（§6.9 / NFR-T1。既定は過去 31 日）。
- 権限: 検索・KPI 閲覧は 4 ロール（APPLICANT は自分の範囲だけ。§6.10）。改ざん検証は
  `ACCOUNTING` / `ADMIN` / `AUDITOR`（書き込みなので CSRF 必須）。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1._pagination import (
    build_cursor,
    consume_cursor,
    jst_range_to_utc_bounds,
    resolve_limit,
    resolve_sort,
)
from app.constants import (
    AUDIT_EXPORT_MAX_ROWS,
    AUDIT_SORT_DEFAULT,
    AUDIT_SORT_FIELDS,
    CACHE_CONTROL_NO_STORE,
    CACHE_CONTROL_PRIVATE_NO_STORE,
    CLAIMS_LIST_LIMIT_DEFAULT,
    KPI_DEFAULT_DATASET,
    RoleCode,
)
from app.db.models import AuditLog, ExpenseClaim, LlmCall, User, utc_now
from app.db.session import get_session
from app.errors import AppError
from app.schemas.audit import (
    AuditEventDetail,
    AuditEventItem,
    AuditEventsResponse,
    AuditExportResponse,
    AuditVerifyRequest,
    AuditVerifyResponse,
)
from app.schemas.kpi import KpiMetric, KpiResponse, KpiThresholdValue
from app.security.deps import (
    CurrentUser,
    require_audit_verifier,
    require_csrf,
    require_role,
)
from app.services import configs as configs_service
from app.services.audit_chain import verify_audit_chain
from app.services.kpi import KpiOutcome, compute_kpi

router = APIRouter(prefix="/audit", tags=["audit"])

#: 監査の読み取りを許すロール（§6.10 の「監査ログ検索・KPI 閲覧」行。APPLICANT は △=自分の範囲）
_AUDIT_READ_ROLES: tuple[RoleCode, ...] = (
    RoleCode.APPLICANT,
    RoleCode.ACCOUNTING,
    RoleCode.ADMIN,
    RoleCode.AUDITOR,
)
#: `dataset` に許す比較対象の語（§7.4 の「比較対象（`DEMO-30` / 過去 31 日）」に合わせる。§6.8）
_KPI_DATASETS: tuple[str, ...] = (KPI_DEFAULT_DATASET,)


@router.post(
    "/verify",
    response_model=AuditVerifyResponse,
    summary="監査ログのハッシュ連鎖を検証する（改ざん検知）",
    responses={403: {"description": "権限なし / CSRF 不一致"}},
)
async def verify_chain(
    payload: AuditVerifyRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    _user: Annotated[CurrentUser, Depends(require_audit_verifier)],
    _csrf: Annotated[None, Depends(require_csrf)],
) -> AuditVerifyResponse:
    """全行を辿って整合を取り、最初の不一致 `id` を返す（§5.7）。"""
    result = await verify_audit_chain(db, claim_id=payload.claim_id, from_id=payload.from_id)
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return AuditVerifyResponse(
        valid=result.valid,
        first_mismatch_id=result.first_mismatch_id,
        checked_rows=result.checked_rows,
        chain_length=result.chain_length,
    )


# ===========================================================================
# M4: §6.8 / §6.9 の監査検索
# ===========================================================================
@router.get(
    "/events",
    response_model=AuditEventsResponse,
    summary="監査ログ検索（§6.9。期間未指定は過去 31 日。各行の `row_hash` をコピー可能で返す）",
    responses={400: {"description": "limit / sort / cursor / 期間のいずれかが不正"}},
)
async def search_events(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(require_role(*_AUDIT_READ_ROLES))],
    claim_no: str | None = None,
    trace_id: str | None = None,
    actor: str | None = None,
    event_code: str | None = None,
    stage: str | None = None,
    frm: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    cursor: str | None = None,
    limit: int | None = None,
    sort: str | None = None,
) -> AuditEventsResponse:
    """§6.9 の検索条件（完全一致の語だけ。重い全行スキャンは作らない。§6.0(c のページ区切り）。"""
    page_size = resolve_limit(limit, CLAIMS_LIST_LIMIT_DEFAULT)
    sort_field, descending = resolve_sort(sort, AUDIT_SORT_FIELDS, AUDIT_SORT_DEFAULT)
    period_from, period_to = jst_range_to_utc_bounds(frm, to)
    filters = _event_filters(
        user=user,
        period_from=period_from,
        period_to=period_to,
        claim_no=claim_no,
        trace_id=trace_id,
        actor=actor,
        event_code=event_code,
        stage=stage,
        cursor=cursor,
        sort_field=sort_field,
        descending=descending,
    )
    query = select(AuditLog).where(and_(*filters))
    query = _order_audit(query, sort_field, descending).limit(page_size + 1)
    rows = list((await db.scalars(query)).all())
    items = rows[:page_size]
    # 次の語は「返した最後の行」から作る（+1 で peek した行を next ページに渡す。§6.0(c）
    next_cursor = (
        build_cursor(
            {
                "v": _audit_key_token(items[-1], sort_field),
                "i": str(int(items[-1].id)),
            }
        )
        if len(rows) > page_size and items
        else None
    )
    claims, actors = await _event_context(db, items)
    response.headers["Cache-Control"] = CACHE_CONTROL_PRIVATE_NO_STORE
    return AuditEventsResponse(
        items=[_to_event_item(log, claims=claims, actors=actors) for log in items],
        next_cursor=next_cursor,
        period_from=period_from,
        period_to=period_to,
        period_timezone="UTC",
        limit=page_size,
        sort=f"{'-' if descending else ''}{sort_field}",
    )


@router.get(
    "/export",
    response_model=AuditExportResponse,
    summary="検索結果を JSON で出力（§6.8。件数上限 10,000・秘密値は除外）",
)
async def export_events(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(require_role(*_AUDIT_READ_ROLES))],
    claim_no: str | None = None,
    trace_id: str | None = None,
    actor: str | None = None,
    event_code: str | None = None,
    stage: str | None = None,
    frm: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
) -> AuditExportResponse:
    """`/events` と同じ条件で、上限まで一度に読む（§6.8。CSV 出力は拡張点。§6.11）。"""
    period_from, period_to = jst_range_to_utc_bounds(frm, to)
    filters = _event_filters(
        user=user,
        period_from=period_from,
        period_to=period_to,
        claim_no=claim_no,
        trace_id=trace_id,
        actor=actor,
        event_code=event_code,
        stage=stage,
        cursor=None,
        sort_field="chain_seq",
        descending=False,
    )
    rows = list(
        (
            await db.scalars(
                select(AuditLog)
                .where(and_(*filters))
                .order_by(AuditLog.chain_seq.asc(), AuditLog.id.asc())
                .limit(AUDIT_EXPORT_MAX_ROWS + 1)
            )
        ).all()
    )
    truncated = len(rows) > AUDIT_EXPORT_MAX_ROWS
    limited = rows[:AUDIT_EXPORT_MAX_ROWS]
    claims, actors = await _event_context(db, limited)
    response.headers["Cache-Control"] = CACHE_CONTROL_PRIVATE_NO_STORE
    return AuditExportResponse(
        items=[_to_event_item(log, claims=claims, actors=actors) for log in limited],
        count=len(limited),
        max_rows=AUDIT_EXPORT_MAX_ROWS,
        truncated=truncated,
    )


@router.get(
    "/kpi",
    response_model=KpiResponse,
    summary="KPI 集計（§8.3。分子・分母・`thresholds` を必ず伴って返す。§6.8）",
    responses={400: {"description": "期間指定が不正"}},
)
async def read_kpi(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(require_role(*_AUDIT_READ_ROLES))],
    dataset: Annotated[str, Query(pattern="|".join(_KPI_DATASETS))] = KPI_DEFAULT_DATASET,
    department: str | None = None,
    frm: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
) -> KpiResponse:
    """§8.3 の指標を、期間・部署・自分スコープで集約する（読み取り専用。LLM は呼ばない）。

    §8.3 の注記どおり `llm_mode = MOCK` の判定は母集団から除き、除いた件数をそのまま载せる。
    分母 0 の指標は `value: null`（見せかけの数値を作らない）。
    """
    period_from, period_to = jst_range_to_utc_bounds(frm, to)
    applicant_user_id = user.user_id if user.role_code is RoleCode.APPLICANT else None
    outcome = await compute_kpi(
        db,
        period_from=period_from,
        period_to=period_to,
        department=department,
        applicant_user_id=applicant_user_id,
    )
    thresholds = await configs_service.load_threshold_rows(db)
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return _to_kpi_response(
        outcome=outcome,
        dataset=dataset,
        period_from=period_from,
        period_to=period_to,
        department=department,
        applicant_scope=applicant_user_id is not None,
        thresholds=thresholds,
    )


@router.get(
    "/events/{event_id}",
    response_model=AuditEventDetail,
    summary="単一イベントの詳細（§6.8。`llm_calls` 参照 ID 付き）",
    responses={404: {"description": "存在しない / 閲覧範囲外のイベント"}},
)
async def read_event(
    event_id: int,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(require_role(*_AUDIT_READ_ROLES))],
) -> AuditEventDetail:
    """1 行の詳細（§7.4 の監査タイムラインから辿る形。`llm_calls` の本文は別の行。§4.12）。"""
    log = await db.scalar(
        select(AuditLog).where(and_(AuditLog.id == event_id, _visibility_filter(user=user)))
    )
    if log is None:
        raise AppError("NOT_FOUND", "監査イベントが見つかりません。", status_code=404)
    llm_call_ids = [
        int(value)
        for value in (
            await db.scalars(select(LlmCall.id).where(LlmCall.trace_id == str(log.trace_id)))
        ).all()
    ]
    claims, actors = await _event_context(db, [log])
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return AuditEventDetail(
        **_to_event_item(log, claims=claims, actors=actors).model_dump(),
        llm_call_ids=llm_call_ids,
    )


# ===========================================================================
# 内部ヘルパ（§6.9 の絞り込み・並び順・応答形）
# ===========================================================================
def _visibility_filter(*, user: CurrentUser) -> ColumnElement[bool]:
    """APPLICANT は自分の範囲だけ（§6.10 の「△（自分の範囲）」。§6.7 の一覧スコープに合わせる）。"""
    if user.role_code is not RoleCode.APPLICANT:
        return AuditLog.id.is_not(None)
    visible_claims = select(ExpenseClaim.id).where(
        or_(
            ExpenseClaim.applicant_id == user.user_id,
            ExpenseClaim.department == user.department,
        )
    )
    return or_(
        AuditLog.claim_id.in_(visible_claims),
        AuditLog.actor_user_id == user.user_id,
    )


def _event_filters(
    *,
    user: CurrentUser,
    period_from: datetime,
    period_to: datetime,
    claim_no: str | None,
    trace_id: str | None,
    actor: str | None,
    event_code: str | None,
    stage: str | None,
    cursor: str | None,
    sort_field: str,
    descending: bool,
) -> list[ColumnElement[bool]]:
    """§6.9 の絞り込み条件（完全一致の語だけ。期間境界は JST → UTC 変換済みの値を使う）。"""
    filters: list[ColumnElement[bool]] = [
        _visibility_filter(user=user),
        AuditLog.created_at >= period_from,
        AuditLog.created_at < period_to,
    ]
    if claim_no is not None:
        # 伝票番号は伝票側へ副照会してから絞る（§6.9「完全一致はインデックス利用」に寄せる）
        filters.append(
            AuditLog.claim_id.in_(
                select(ExpenseClaim.id).where(ExpenseClaim.claim_no == claim_no)
            )
        )
    if actor is not None:
        # `actor` は作業者 code の完全一致だけ（名前・部署のあいまい検索は作らない。§6.9）
        filters.append(
            AuditLog.actor_user_id.in_(select(User.id).where(User.user_code == actor))
        )
    if trace_id is not None:
        # §6.9「`claim_no` / `trace_id` の完全一致はインデックス利用」。部分一致は作らない
        filters.append(AuditLog.trace_id == trace_id)
    if event_code is not None:
        filters.append(AuditLog.event_code == event_code)
    if stage is not None:
        filters.append(AuditLog.stage == stage)
    if cursor is not None:
        last = consume_cursor(cursor)
        filters.append(
            _keyset_condition(
                getattr(AuditLog, sort_field),
                _coerce_audit_value(sort_field, last.get("v")),
                int(last.get("i") or 0),
                descending,
            )
        )
    return filters


def _order_audit(query: Any, sort_field: str, descending: bool) -> Any:
    """§6.9 の `sort` 順。許可列は `AUDIT_SORT_FIELDS` だけ。2 鍵目に `id` を置いて安定させる。"""
    column = getattr(AuditLog, sort_field)
    ordered = column.desc() if descending else column.asc()
    return query.order_by(ordered, AuditLog.id.asc())


def _audit_key_token(log: AuditLog, sort_field: str) -> str:
    """カーソルに载せる並び順キー（`id` は語として持たない。読んだ値を文字列にするだけ）。"""
    value = getattr(log, sort_field)
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _coerce_audit_value(sort_field: str, raw: str | None) -> Any:
    """カーソルから読んだ語を、DB と比較できる元の型へ戻す（文字列比較のズレを防ぐ。§6.9）。"""
    if raw is None:
        return None
    if sort_field == "created_at":
        return datetime.fromisoformat(raw)
    return int(raw)


def _keyset_condition(
    column: Any, value: Any, last_id: int, descending: bool
) -> ColumnElement[bool]:
    """カーソルの次以降だけに絞る条件（§6.0(c のページネーション。2 鍵目の `id` と組で見る）。"""
    same_tail = and_(column == value, AuditLog.id > last_id)
    if descending:
        return or_(column < value, same_tail)
    return or_(column > value, same_tail)


async def _event_context(
    db: AsyncSession, logs: list[AuditLog]
) -> tuple[dict[int, str], dict[int, str]]:
    """各行に必要な伝票番号と作業者 code だけを集める（§7.3 の「`claim_no` へ飛ぶリンク」用）。"""
    claim_ids = {int(log.claim_id) for log in logs if log.claim_id is not None}
    user_ids = {int(log.actor_user_id) for log in logs if log.actor_user_id is not None}
    claims: dict[int, str] = {}
    actors: dict[int, str] = {}
    if claim_ids:
        claims = {
            int(claim_id): str(claim_no)
            for claim_id, claim_no in (
                await db.execute(
                    select(ExpenseClaim.id, ExpenseClaim.claim_no).where(
                        ExpenseClaim.id.in_(claim_ids)
                    )
                )
            ).all()
        }
    if user_ids:
        actors = {
            int(user_id): str(user_code)
            for user_id, user_code in (
                await db.execute(
                    select(User.id, User.user_code).where(User.id.in_(user_ids))
                )
            ).all()
        }
    return claims, actors


def _to_event_item(
    log: AuditLog,
    *,
    claims: dict[int, str],
    actors: dict[int, str],
) -> AuditEventItem:
    """§6.8 の各行（`row_hash` をそのまま見せる。`llm_calls` の本文は载せない。§4.12）。"""
    return AuditEventItem(
        id=int(log.id),
        chain_seq=int(log.chain_seq),
        trace_id=str(log.trace_id),
        claim_id=log.claim_id,
        claim_no=(claims.get(int(log.claim_id)) if log.claim_id is not None else None),
        pipeline_run_id=log.pipeline_run_id,
        entity_type=log.entity_type,
        entity_id=log.entity_id,
        stage=str(log.stage),
        event_code=str(log.event_code),
        actor_type=str(log.actor_type),
        actor_user_code=(
            actors.get(int(log.actor_user_id)) if log.actor_user_id is not None else None
        ),
        rule_code=log.rule_code,
        model=log.model,
        prompt_version=log.prompt_version,
        llm_mode=log.llm_mode,
        input_snapshot=log.input_snapshot,
        output_snapshot=log.output_snapshot,
        execution_time_ms=int(log.execution_time_ms),
        prev_hash=str(log.prev_hash),
        row_hash=str(log.row_hash),
        created_at=log.created_at,
    )


def _to_kpi_metric(metric: Any) -> KpiMetric:
    """§8.3 の 1 指標（定義・分子・分母・目標をそのまま载せる。検算はこの形で行う。§8.3 注記）。"""
    return KpiMetric(
        code=metric.code,
        label=metric.label,
        definition=metric.definition,
        value=metric.value,
        numerator=metric.numerator,
        denominator=metric.denominator,
        target_operator=metric.target_operator,
        target_value=metric.target_value,
        met=metric.met,
    )


def _to_threshold_value(row: configs_service.ThresholdRow) -> KpiThresholdValue:
    """§6.8 の「`thresholds` の値を伴って返す」に対応させる（設定の読み口は §6.0(e と同じもの）。"""
    return KpiThresholdValue(
        key=row.key,
        value=row.value,
        value_type=row.value_type,
        allowed_min=row.allowed_min,
        allowed_max=row.allowed_max,
        description=row.description,
    )


def _to_kpi_response(
    *,
    outcome: KpiOutcome,
    dataset: str,
    period_from: datetime,
    period_to: datetime,
    department: str | None,
    applicant_scope: bool,
    thresholds: list[configs_service.ThresholdRow],
) -> KpiResponse:
    """KPI 応答の組み立て（§8.3 の語を、算術の結果と対応する形で 1 箇所に寄せる）。"""
    return KpiResponse(
        dataset=dataset,
        period_from=period_from,
        period_to=period_to,
        period_timezone="UTC",
        department=department,
        applicant_scope=applicant_scope,
        population_claims=outcome.population_claims,
        excluded_mock_claims=outcome.excluded_mock_claims,
        metrics=[_to_kpi_metric(metric) for metric in outcome.metrics],
        thresholds=[_to_threshold_value(row) for row in thresholds],
        generated_at=utc_now(),
    )
