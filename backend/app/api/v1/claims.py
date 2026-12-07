"""`/api/v1/claims` の API（設計書 §6.3 / §6.0(f) / §6.4 / §6.5 / §6.7 / §7.5）。

- M2: `precheck`（§6.3 の決定論ルールのみの同期検証）。business 上の不備があっても **200** のまま
  `is_valid: false`（422・409 にしない。§6.3）。4xx にするのは、入力形式（Pydantic）と権限・
  レート制限のときだけである（§6.0(b）。**1 ユーザー 30 回/分**（§5.8）。**LLM は呼ばない**。
- M3: `submit`（§6.0(f）。受付だけを行い LLM を待たない。202 + `poll_url`）。
- M4: §6.4（作成・DRAFT 編集）／§6.5（再提出）／§3.3 #7（取消）／§3.3 #12（再判定）／
  §6.7（一覧・詳細の認可スコープ）を追加した。

共通の決まり方（§6.0 / §6.1）:

- 書き込み API はすべて CSRF 必須（§5.8・§8.2 A1-04）で、**単一トランザクション**・
  `version` 楽観ロック・**状態遷移辞書の二重チェック**（§6.0(d）を通る。
- 一覧・詳細は `Cache-Control: private, no-store`（個人情報・監査結果をキャッシュしない。§6.1）。
- SoD（職務分掌）の判定は `security/deps.py` に集約されたものだけを呼び、ここには置かない（§6.10）。
- `raw_ocr_text` は持たない（ADR-03）。一覧はマスク済みテキストだけを返す。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from time import perf_counter
from typing import Annotated, Any, Final

import structlog
from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1._human_audit import append_human_action
from app.api.v1._idempotency import lookup as replay_lookup
from app.api.v1._idempotency import remember, replay_key
from app.api.v1._pagination import build_cursor, consume_cursor, resolve_limit, resolve_sort
from app.constants import (
    AUDIT_EVENT_CLAIM_CANCELLED,
    AUDIT_EVENT_CLAIM_CREATED,
    AUDIT_EVENT_CLAIM_REPROCESS,
    AUDIT_EVENT_CLAIM_RESUBMITTED,
    AUDIT_EVENT_CLAIM_UPDATED,
    CACHE_CONTROL_NO_STORE,
    CACHE_CONTROL_PRIVATE_NO_STORE,
    CANCEL_ALLOWED_SOURCE_STATES,
    CLAIM_SORT_DEFAULT,
    CLAIM_SORT_FIELDS,
    CLAIM_TIMELINE_MAX_ROWS,
    CLAIMS_LIST_LIMIT_DEFAULT,
    REPROCESS_ALLOWED_SOURCE_STATES,
    RESUBMIT_ALLOWED_SOURCE_STATES,
    RULE_ENGINE_VERSION,
    ClaimStatus,
    PipelineRunKind,
    PipelineRunStatus,
    RoleCode,
    assert_operation_source,
    assert_state_transition,
)
from app.db.models import (
    AccountCode,
    AuditLog,
    ExpenseClaim,
    PipelineRun,
    ReceiptFile,
    ReceiptItem,
    User,
)
from app.db.session import get_session, session_scope
from app.errors import AppError
from app.schemas.claims import (
    ClaimAttendees,
    ClaimCancelRequest,
    ClaimChainNode,
    ClaimCreateRequest,
    ClaimDetail,
    ClaimItemInput,
    ClaimItemOut,
    ClaimListItem,
    ClaimListResponse,
    ClaimReprocessRequest,
    ClaimResubmitResponse,
    ClaimSummaryCounts,
    ClaimTimelineEntry,
    ClaimUpdateRequest,
    ReceiptFileMeta,
)
from app.schemas.pipeline import ClaimSubmitRequest, SubmitResponse
from app.schemas.precheck import (
    PreCheckDerived,
    PreCheckFinding,
    PreCheckRequest,
    PreCheckResponse,
)
from app.security.deps import (
    CurrentUser,
    get_current_user,
    require_csrf,
    require_not_self_approve,
    require_role,
)
from app.security.ratelimit import precheck_rate_limit
from app.services import pipeline, stage2_feedback, stage2_rules
from app.services.masking import mask_text, person_name_dictionary
from app.services.rules import RuleCode
from app.services.stage2_rules import (
    Stage2ConfigurationError,
    UnknownAccountCodeError,
    jst_calendar_date,
)
from app.trace import get_trace_id, new_trace_id

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/claims", tags=["claims"])

#: 秒 → ミリ秒（§6.3 の `latency_ms` はミリ秒単位。単位換算の値であり業務の閾値ではない）
_MILLISECONDS_PER_SECOND: Final[int] = 1000

_PRECHECK_CONFIGURATION_MESSAGE = (
    "判定に必要な設定が揃っていません。経理担当へお問い合わせください。"
)
_UNKNOWN_ACCOUNT_MESSAGE = "指定された勘定科目が見つかりません。科目を選び直してください。"

#: §6.0(b の 404 寄せ（所有者でもレビュー担当でもない対象は、存在自体を伏せる。§6.7）
_NOT_FOUND_MESSAGE = "対象が見つかりません。"
_WRITE_ROLES: tuple[RoleCode, ...] = (RoleCode.APPLICANT, RoleCode.ACCOUNTING, RoleCode.ADMIN)
_READ_ROLES: tuple[RoleCode, ...] = (RoleCode.ACCOUNTING, RoleCode.ADMIN, RoleCode.AUDITOR)


@router.post(
    "/precheck",
    response_model=PreCheckResponse,
    summary="入力中の内容で業務ルールを先回りして検証する（LLM なし・同期）",
    responses={
        200: {
            "description": (
                "business 上の不備があっても 200。`is_valid=false` と `blocking[]` を返す"
            )
        },
        429: {"description": "30 回/分を越えた（Retry-After 付き）"},
    },
)
async def precheck_claim(
    payload: PreCheckRequest,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _rate: Annotated[None, Depends(precheck_rate_limit)],
    _role: Annotated[
        None, Depends(require_role(RoleCode.APPLICANT, RoleCode.ACCOUNTING, RoleCode.ADMIN))
    ],
) -> PreCheckResponse:
    """§6.3 のとおり、Stage 2（決定論ルール）だけを走らせる。"""
    started_at = perf_counter()
    outcome = await _evaluate(db, request=request, payload=payload, user=user)
    latency_ms = int((perf_counter() - started_at) * _MILLISECONDS_PER_SECOND)
    return _build_response(outcome=outcome, latency_ms=latency_ms)


async def _evaluate(
    db: AsyncSession, *, request: Request, payload: PreCheckRequest, user: CurrentUser
) -> stage2_rules.Stage2Outcome:
    """Stage 2 を実行し、設定データ由来の問題だけ §6.0(b) の形に直す（それ以外は 200）。"""
    try:
        return await stage2_rules.evaluate_precheck(
            db,
            request=payload,
            applicant_user_id=user.user_id,
            applicant_role_code=user.role_code.value,
        )
    except UnknownAccountCodeError as exc:
        # 申請画面で科目を選び直させるための 400（業務上の不備ではない）
        raise AppError(
            "UNKNOWN_ACCOUNT_CODE", _UNKNOWN_ACCOUNT_MESSAGE, status_code=400
        ) from exc
    except Stage2ConfigurationError as exc:
        logger.error(
            "stage2 configuration is missing",
            trace_id=getattr(request.state, "trace_id", None),
            error_type=type(exc).__name__,
        )
        raise AppError(
            "CONFIGURATION_ERROR",
            _PRECHECK_CONFIGURATION_MESSAGE,
            status_code=500,
            retryable=True,
        ) from exc


def _build_response(
    *, outcome: stage2_rules.Stage2Outcome, latency_ms: int
) -> PreCheckResponse:
    """§6.3 の JSON を作る（`blocking[]` / `warnings[]` は対応表だけを引いて埋める。§5.4）。

    読み替え（`stage2_feedback`）が作った 5 キーの dict を、ここで応答型に流し込む（型の裏は
    API の側にある、という分離のまま。§6.0(a）。
    """
    derived = outcome.derived
    blocking = [
        PreCheckFinding.model_validate(finding)
        for finding in stage2_feedback.format_findings(outcome.blocking)
    ]
    warnings = [
        PreCheckFinding.model_validate(finding)
        for finding in stage2_feedback.format_findings(outcome.warnings)
    ]
    return PreCheckResponse(
        is_valid=outcome.is_valid,
        blocking=blocking,
        warnings=warnings,
        derived=PreCheckDerived(
            expiry_days_left=derived.expiry_days_left,
            per_person_amount=derived.per_person_amount,
            expected_tax_amount=derived.expected_tax_amount,
        ),
        rule_engine_version=RULE_ENGINE_VERSION,
        latency_ms=latency_ms,
    )


# ---------------------------------------------------------------------------
# §6.0(f) 非同期 submit（202 + pipeline_run_id。冪等は Idempotency-Key）
# ---------------------------------------------------------------------------
@router.post(
    "/{claim_id}/submit",
    response_model=SubmitResponse,
    status_code=202,
    summary="伝票を提出し、非同期パイプラインを起動する（202 + pipeline_run_id）",
    responses={
        200: {"description": "同一 Idempotency-Key の再送（二重起動しない）"},
        404: {"description": "伝票が無い / 自分の伝票でない"},
        409: {"description": "判定中・状態遷移不可・冪等キー競合・version 不一致"},
    },
)
async def submit_claim(
    claim_id: int,
    request: Request,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _role: Annotated[
        None, Depends(require_role(RoleCode.APPLICANT, RoleCode.ACCOUNTING, RoleCode.ADMIN))
    ],
    payload: ClaimSubmitRequest | None = None,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", description="UUID（§6.0(a））")
    ] = None,
) -> SubmitResponse:
    """受付だけを行う（LLM を待たない。NFR-P2 / ADR-09）。"""
    trace_id = _request_trace_id(request)
    result = await pipeline.submit_claim(
        claim_id=claim_id,
        applicant_user_id=user.user_id,
        idempotency_key=idempotency_key or "",
        trace_id=trace_id,
        version=None if payload is None else payload.version,
    )
    response.headers["Cache-Control"] = "no-store"
    if result.replayed:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    return SubmitResponse.model_validate(pipeline.build_submit_response_body(result))


# ===========================================================================
# M4: §6.4 作成・DRAFT 編集
# ===========================================================================
@router.post(
    "",
    response_model=ClaimDetail,
    status_code=201,
    summary="伝票を作る（DRAFT。§6.4 は Idempotency-Key で 201 / 冪再送 200 を返す）",
    responses={
        200: {"description": "同一 Idempotency-Key の再送（初回応答のコピー）"},
        409: {"description": "冪等キー競合"},
    },
)
async def create_claim(
    payload: ClaimCreateRequest,
    request: Request,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _role: Annotated[None, Depends(require_role(*_WRITE_ROLES))],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", description="UUID（§6.0(a））")
    ] = None,
) -> ClaimDetail:
    """DRAFT で作成する（§6.4。`version=1`。サーバー決めの値はここで確定させる）。"""
    key = _require_idempotency_key(idempotency_key)
    trace_id = _request_trace_id(request)
    created = await _create_in_transaction(
        payload=payload,
        user=user,
        idempotency_key=key,
        trace_id=trace_id,
    )
    if created.replayed:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return created.detail


@router.put(
    "/{claim_id}",
    response_model=ClaimDetail,
    summary="DRAFT だけを編集する（§6.4。status・triage_tier・total_amount は編集不可）",
    responses={
        409: {
            "description": (
                "`CONFLICT_VERSION` / `INVALID_STATE_TRANSITION` / `IMMUTABLE_AFTER_RETURN`"
            )
        },
        404: {"description": "自分のできない伝票"},
    },
)
async def update_claim(
    claim_id: int,
    payload: ClaimUpdateRequest,
    request: Request,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _role: Annotated[None, Depends(require_role(*_WRITE_ROLES))],
) -> ClaimDetail:
    """§6.4 の編集（DRAFT のみ。`RETURNED_*` は 409 `IMMUTABLE_AFTER_RETURN`。§5.4）。"""
    trace_id = _request_trace_id(request)
    async with session_scope() as db:
        claim = await _load_owned_claim_or_404(db, claim_id=claim_id, user=user)
        _reject_if_returned(claim)
        if str(claim.status) != ClaimStatus.DRAFT.value:
            assert_state_transition(
                ClaimStatus(str(claim.status)), ClaimStatus(str(claim.status))
            )
        _require_version(claim, payload.version, "更新")
        await _apply_payload(db, claim=claim, payload=payload, user=user)
        claim.version = int(claim.version) + 1
        await _append_human_event(
            db,
            user=user,
            claim=claim,
            trace_id=trace_id,
            event_code=AUDIT_EVENT_CLAIM_UPDATED,
            comment=None,
            diff={
                "from_version": int(payload.version),
                "to_version": int(claim.version),
                "fields": sorted(payload.model_dump(exclude={"version"}).keys()),
            },
        )
        await db.flush()
        detail = await _build_detail(db, claim)
        await db.commit()
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return detail


# ===========================================================================
# M4: §6.7 一覧（カーソル・集計つき）
# ===========================================================================
@router.get(
    "",
    response_model=ClaimListResponse,
    summary="一覧（ロール別の認可スコープ。§6.0(c のカーソルと集計 1 件だけを返す）",
    responses={400: {"description": "limit 範囲外・sort ホワイトリスト外・使い済みカーソル"}},
)
async def list_claims(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _role: Annotated[None, Depends(require_role(*_WRITE_ROLES, RoleCode.AUDITOR))],
    limit: int | None = None,
    cursor: str | None = None,
    sort: str | None = None,
    status: str | None = None,
) -> ClaimListResponse:
    """§6.7 のスコープで、§6.0(c のカーソル・集計つき一覧を返す（`offset` は使わない）。"""
    page_size = resolve_limit(limit, CLAIMS_LIST_LIMIT_DEFAULT)
    sort_field, descending = resolve_sort(sort, CLAIM_SORT_FIELDS, CLAIM_SORT_DEFAULT)
    visible = _visibility_condition(user)
    filters: list[ColumnElement[bool]] = [visible]
    if status is not None:
        filters.append(ExpenseClaim.status == status)
    if cursor is not None:
        last = consume_cursor(cursor)
        filters.append(
            _keyset_condition(
                getattr(ExpenseClaim, sort_field),
                _coerce_key_value(sort_field, last.get("v")),
                int(last.get("i") or 0),
                descending,
            )
        )
    query = select(ExpenseClaim).where(and_(*filters))
    query = _order_by_with_sort(query, sort_field, descending).limit(page_size + 1)
    rows = list((await db.scalars(query)).all())
    items = rows[:page_size]
    # 次の語は「返した最後の行」から作る（+1 で peek した行を-next ページに渡す。§6.0(c）
    next_cursor = (
        build_cursor({"v": _key_token(items[-1], sort_field), "i": str(int(items[-1].id))})
        if len(rows) > page_size and items
        else None
    )
    names = await _applicant_map(db, items)
    counts = await _summary_counts(db, visible)
    response.headers["Cache-Control"] = CACHE_CONTROL_PRIVATE_NO_STORE
    return ClaimListResponse(
        items=[_to_list_item(claim, names) for claim in items],
        next_cursor=next_cursor,
        summary=counts,
        limit=page_size,
        sort=f"{'-' if descending else ''}{sort_field}",
    )


@router.get(
    "/{claim_id}",
    response_model=ClaimDetail,
    summary="詳細（§6.7 の認可スコープ。APPLICANT は自分のものだけ見える）",
    responses={404: {"description": "存在しない / 閲覧権がない（§6.0(b の 404 寄せ）"}},
)
async def read_claim(
    claim_id: int,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> ClaimDetail:
    """§7.5 の伝票詳細（監査タイムライン・チェーン付き。閲覧権外は 404 に寄せる）。"""
    claim = await _load_visible_claim_or_404(db, claim_id=claim_id, user=user)
    detail = await _build_detail(db, claim)
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return detail


# ===========================================================================
# M4: §3.3 #7 取消・§6.5 再提出・§3.3 #12 再判定
# ===========================================================================
@router.post(
    "/{claim_id}/cancel",
    response_model=ClaimDetail,
    summary="キャンセル（理由必須。§3.3 #7）",
    responses={
        422: {"description": "理由が未指定・空（§8.2 B2-09）"},
        409: {"description": "状態遷移表に無い操作 / version 不一致"},
    },
)
async def cancel_claim(
    claim_id: int,
    payload: ClaimCancelRequest,
    request: Request,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _role: Annotated[None, Depends(require_role(*_WRITE_ROLES))],
) -> ClaimDetail:
    """§3.3 #7 の取消（理由必須。状態は §3.3 の辞書で通す。§8.2 B2-09 は 200 を期待する）。"""
    reason = (payload.reason or "").strip()
    if not reason:
        raise AppError(
            "MISSING_CANCEL_REASON",
            "キャンセルの理由を入力してください。",
            status_code=422,
            details=[
                {
                    "field": "reason",
                    "message": "理由の記入が必須です",
                    "type": "required",
                }
            ],
        )
    trace_id = _request_trace_id(request)
    async with session_scope() as db:
        claim = await _load_owned_claim_or_404(db, claim_id=claim_id, user=user)
        current = ClaimStatus(str(claim.status))
        # §3.3 # 7 の開始状態と遷移表の二重チェック（§6.0(d「楽観ロックと状態機械」）
        assert_operation_source(current, CANCEL_ALLOWED_SOURCE_STATES, operation="キャンセル")
        assert_state_transition(current, ClaimStatus.CANCELLED)
        _require_version(claim, payload.version, "キャンセル")
        claim.status = ClaimStatus.CANCELLED.value
        claim.version = int(claim.version) + 1
        await _append_human_event(
            db,
            user=user,
            claim=claim,
            trace_id=trace_id,
            event_code=AUDIT_EVENT_CLAIM_CANCELLED,
            comment=reason,
            diff={"from_status": str(current), "to_status": claim.status},
        )
        await db.flush()
        detail = await _build_detail(db, claim)
        await db.commit()
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return detail


@router.post(
    "/{claim_id}/resubmit",
    response_model=ClaimResubmitResponse,
    status_code=201,
    summary="再提出（新伝票を DRAFT で作成。親は SUPERSEDED。§5.4 / §6.5）",
    responses={
        200: {"description": "同一 Idempotency-Key の再送（初回応答のコピー）"},
        404: {"description": "自分のできない伝票"},
        409: {"description": "状態遷移表に無い操作 / 冪等キー競合 / version 不一致"},
    },
)
async def resubmit_claim(
    claim_id: int,
    request: Request,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _role: Annotated[None, Depends(require_role(*_WRITE_ROLES))],
    payload: ClaimSubmitRequest | None = None,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", description="UUID（§6.0(a））")
    ] = None,
) -> ClaimResubmitResponse:
    """§5.4 の再提出（`parent_claim_id`・`resubmit_seq=親+1`。継承と採番は §6.5 とおりにする）。"""
    key = _require_idempotency_key(idempotency_key)
    trace_id = _request_trace_id(request)
    result = await _resubmit_in_transaction(
        claim_id=claim_id,
        user=user,
        idempotency_key=key,
        trace_id=trace_id,
        version=None if payload is None else payload.version,
    )
    if result.replayed:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return result.body


@router.post(
    "/{claim_id}/reprocess",
    response_model=SubmitResponse,
    status_code=202,
    summary="再判定の実行（§3.3 #12。AUTO_APPROVED のみ・comment 必須・ ACCOUNTING）",
    responses={
        200: {"description": "同一 Idempotency-Key の再送（二重起動しない）"},
        409: {"description": "状態遷移表に無い操作 / 判定中 / version 不一致"},
    },
)
async def reprocess_claim(
    claim_id: int,
    payload: ClaimReprocessRequest,
    request: Request,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _role: Annotated[None, Depends(require_role(RoleCode.ACCOUNTING))],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", description="UUID（§6.0(a））")
    ] = None,
) -> SubmitResponse:
    """§3.3 #12 の再判定（元に戻す操作ではない。新しい run を作り、もう一度 Stage を走らせる）。"""
    comment = (payload.comment or "").strip()
    if not comment:
        raise AppError(
            "MISSING_REPROCESS_COMMENT",
            "再判定の理由（comment）を入力してください。",
            status_code=422,
            details=[{"field": "comment", "message": "必須です", "type": "required"}],
        )
    key = idempotency_key.strip() if idempotency_key else ""
    if not key:
        key = new_trace_id()
    trace_id = _request_trace_id(request)
    # §6.0(f: 同一キーの再送で二重に走らせない（初回応答のコピーを 200 で返す）。
    cache_key = replay_key("reprocess", claim_id, key)
    cached = replay_lookup(cache_key)
    if cached is not None:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
        response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
        return SubmitResponse.model_validate(cached)
    result = await _reprocess_in_transaction(
        claim_id=claim_id,
        user=user,
        comment=comment,
        idempotency_key=key,
        trace_id=trace_id,
        version=payload.version,
    )
    if result.replayed:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    body = SubmitResponse.model_validate(pipeline.build_submit_response_body(result))
    remember(cache_key, body.model_dump(mode="json"))
    return body


# ===========================================================================
# M4 の内部処理（伝票の読み出し・書き込み・応答組み立て）
# ===========================================================================
@dataclass(frozen=True)
class _CreatedClaim:
    """作成の実行結果（再送か否かとその応答）。"""

    detail: ClaimDetail
    replayed: bool


@dataclass(frozen=True)
class _ResubmitResult:
    """§6.5 の応答と、再送だったかを示す語。"""

    body: ClaimResubmitResponse
    replayed: bool


def _request_trace_id(request: Request) -> str:
    return str(getattr(request.state, "trace_id", None) or get_trace_id() or new_trace_id())


def _require_idempotency_key(raw: str | None) -> str:
    """§6.0(a の「作成・提出・レビュー・再提出の各 POST で必須」。§6.6 の review も同じ形。"""
    key = (raw or "").strip()
    if not key:
        raise AppError(
            "VALIDATION_ERROR",
            "Idempotency-Key ヘッダが必要です。",
            status_code=400,
            details=[
                {"field": "Idempotency-Key", "message": "必須です", "type": "missing"}
            ],
        )
    return key


def _require_version(claim: ExpenseClaim, version: int, operation: str) -> None:
    """§6.0(d の楽観ロック（不一致は 409 `CONFLICT_VERSION`）。"""
    if int(claim.version) != int(version):
        raise AppError(
            "CONFLICT_VERSION",
            f"他のユーザーがこの伝票を更新したため、{operation}できませんでした。",
            status_code=409,
            retryable=True,
            details=[
                {"field": "version", "expected": int(claim.version), "actual": int(version)}
            ],
        )


def _reject_if_returned(claim: ExpenseClaim) -> None:
    """§6.4 / §5.4 の「差戻し済みの伝票を同じ行の編集で戻さない」。"""
    status = str(claim.status)
    if status in (ClaimStatus.RETURNED_BY_AI.value, ClaimStatus.RETURNED_BY_HUMAN.value):
        raise AppError(
            "IMMUTABLE_AFTER_RETURN",
            "差戻しの伝票は編集できません。内容を継承して再提出してください。",
            status_code=409,
            retryable=True,
            details=[{"field": "status", "message": "差戻し済み", "type": "immutable"}],
        )


def _not_found() -> AppError:
    return AppError("NOT_FOUND", _NOT_FOUND_MESSAGE, status_code=404)


async def _load_owned_claim_or_404(
    db: AsyncSession, *, claim_id: int, user: CurrentUser
) -> ExpenseClaim:
    """書き込みは所有者だけ（§6.0(e の「所有者」）。所有者以外は 404 に寄せる。"""
    claim = await db.get(ExpenseClaim, claim_id)
    if claim is None or int(claim.applicant_id) != user.user_id:
        raise _not_found()
    return claim


async def _load_visible_claim_or_404(
    db: AsyncSession, *, claim_id: int, user: CurrentUser
) -> ExpenseClaim:
    """§6.7 の詳細スコープ。APPLICANT は自分のものだけ（§8.2 A1-08 をここで満たす）。"""
    claim = await db.get(ExpenseClaim, claim_id)
    if claim is None:
        raise _not_found()
    if user.role_code is RoleCode.APPLICANT:
        # 一覧と違い、詳細は「同じ部署」を許さない（§8.2 A1-08 の 404 をここで固定する）
        if int(claim.applicant_id) != user.user_id:
            raise _not_found()
        return claim
    if user.role_code not in _READ_ROLES:
        raise _not_found()
    return claim


def _visibility_condition(user: CurrentUser) -> ColumnElement[bool]:
    """一覧で見える範囲（§6.7 を改定。ACCOUNTING / ADMIN / AUDITOR は全件、APPLICANT は自分のみ）。"""
    if user.role_code is RoleCode.APPLICANT:
        return ExpenseClaim.applicant_id == user.user_id
    return ExpenseClaim.id.is_not(None)


def _order_by_with_sort(query: Any, sort_field: str, descending: bool) -> Any:
    """`sort` のホワイトリスト列で並べる（NULL は常に最後。ページ境界の判定に NULL を混ぜない）。"""
    column = getattr(ExpenseClaim, sort_field)
    ordered = column.desc() if descending else column.asc()
    return query.order_by(column.is_(None).asc(), ordered, ExpenseClaim.id.asc())


def _key_token(claim: ExpenseClaim, sort_field: str) -> str | None:
    """カーソルに载せる値（同じ並び順の続きを決めるための語。`None` は文字列にしない）。"""
    value = getattr(claim, sort_field)
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _coerce_key_value(sort_field: str, raw: str | None) -> Any:
    """カーソルから読んだ並び順キーを、DB と比較できる元の型へ戻す（文字列比較のズレを防ぐ）。"""
    if raw is None:
        return None
    if sort_field in ("created_at", "submitted_at", "decided_at"):
        return datetime.fromisoformat(raw)
    if sort_field == "total_amount":
        return int(raw)
    if sort_field == "confidence_score":
        return float(raw)
    return raw


def _keyset_condition(
    column: Any, value: Any, last_id: int, descending: bool
) -> ColumnElement[bool]:
    """カーソルの次以降の行だけに絞る条件（§6.0(c のページネーション）。NULL 最後順に合わせる。"""
    same_id_tail = and_(column == value, ExpenseClaim.id > last_id)
    if value is None:
        return and_(column.is_(None), ExpenseClaim.id > last_id)
    if descending:
        return or_(column < value, same_id_tail, column.is_(None))
    return or_(and_(column > value, column.is_not(None)), same_id_tail, column.is_(None))


async def _applicant_map(
    db: AsyncSession, claims: list[ExpenseClaim]
) -> dict[int, tuple[str, str]]:
    """一覧・詳細のヘッダに必要な申請者情報だけを引く（§7.3 の「伝票番号・申請者・金額」）。"""
    ids = {int(claim.applicant_id) for claim in claims}
    if not ids:
        return {}
    rows = (
        await db.execute(select(User.id, User.user_code, User.display_name).where(User.id.in_(ids)))
    ).all()
    return {int(row[0]): (str(row[1]), str(row[2])) for row in rows}


def _to_list_item(
    claim: ExpenseClaim, names: dict[int, tuple[str, str]]
) -> ClaimListItem:
    user_code, display_name = names.get(int(claim.applicant_id), ("", ""))
    return ClaimListItem(
        id=int(claim.id),
        claim_no=str(claim.claim_no),
        title=str(claim.title),
        applicant_user_code=user_code,
        applicant_display_name=display_name,
        department=str(claim.department),
        status=str(claim.status),
        triage_tier=claim.triage_tier,
        confidence_score=claim.confidence_score,
        total_amount=int(claim.total_amount),
        selected_account_code=str(claim.selected_account_code),
        resubmit_seq=int(claim.resubmit_seq),
        parent_claim_id=claim.parent_claim_id,
        submitted_at=claim.submitted_at,
        decided_at=claim.decided_at,
        created_at=claim.created_at,
    )


async def _summary_counts(db: AsyncSession, visible: ColumnElement[bool]) -> ClaimSummaryCounts:
    """一覧に 1 つだけ付ける集計（§6.0(c）。`needs_human` = YELLOW + RED + 人手差戻し。"""
    rows = (
        await db.execute(
            select(ExpenseClaim.status, func.count(ExpenseClaim.id))
            .where(visible)
            .group_by(ExpenseClaim.status)
        )
    ).all()
    counts: dict[str, int] = {str(status): int(count) for status, count in rows}
    green = counts.get(ClaimStatus.AUTO_APPROVED.value, 0)
    yellow = counts.get(ClaimStatus.NEEDS_REVIEW_YELLOW.value, 0)
    red = counts.get(ClaimStatus.NEEDS_REVIEW_RED.value, 0)
    returned = counts.get(ClaimStatus.RETURNED_BY_AI.value, 0)
    returned_by_human = counts.get(ClaimStatus.RETURNED_BY_HUMAN.value, 0)
    approved = counts.get(ClaimStatus.APPROVED.value, 0)
    return ClaimSummaryCounts(
        green=green,
        yellow=yellow,
        red=red,
        returned=returned,
        approved=approved,
        needs_human=yellow + red + returned_by_human,
    )


async def _person_names(db: AsyncSession) -> tuple[str, ...]:
    """マスキング名辞書（§5.1 の正は `users.display_name`。受信値をそのまま信用しないため）。"""
    names = (await db.scalars(select(User.display_name))).all()
    return person_name_dictionary(names)


async def _check_account(db: AsyncSession, code: str) -> None:
    if await db.get(AccountCode, code) is None:
        raise AppError("UNKNOWN_ACCOUNT_CODE", _UNKNOWN_ACCOUNT_MESSAGE, status_code=400)


async def _check_receipt_files(
    db: AsyncSession, items: list[ClaimItemInput], user: CurrentUser
) -> None:
    """添付参照の所有者チェック（§4.4 の「自分の原本」だけを渡せる。他は 400 に寄せる）。"""
    for index, item in enumerate(items):
        if item.receipt_file_id is None:
            continue
        receipt = await db.get(ReceiptFile, int(item.receipt_file_id))
        if receipt is None or int(receipt.owner_user_id) != user.user_id:
            raise AppError(
                "VALIDATION_ERROR",
                "添付として指定された原本が見つかりません。",
                status_code=400,
                details=[
                    {
                        "field": f"receipt_items.{index}.receipt_file_id",
                        "message": "自分の原本だけを添付できます",
                        "type": "foreign_key",
                    }
                ],
            )


def _attendees_json(
    attendees: ClaimAttendees, *, person_names: tuple[str, ...]
) -> dict[str, Any]:
    """§4.2 の `attendees_json`（同席者名は受け取ったら必ずマスクして載せる。§5.1）。"""
    masked_names = [
        mask_text(name, person_names=person_names).masked_text
        for name in attendees.attendee_names
    ]
    return {
        "internal_count": attendees.internal,
        "external_count": attendees.external,
        "external_companies": list(attendees.external_companies),
        "attendee_names_masked": masked_names,
    }


def _item_values(
    item: ClaimItemInput, *, person_names: tuple[str, ...]
) -> dict[str, Any]:
    """§4.3 の 1 行（申請画面から入力された値。`raw_ocr_text` は持たない。ADR-03）。"""
    masked_vendor = mask_text(item.vendor_name, person_names=person_names).masked_text
    description = (
        f"明細（手入力） 支払先: {masked_vendor} 発行日: {item.receipt_date.isoformat()}"
    )
    return {
        "item_kind": str(item.item_kind),
        "vendor_name": masked_vendor,
        "receipt_date": item.receipt_date,
        "amount_excl_tax": int(item.amount_excl_tax),
        "tax_amount": int(item.tax_amount),
        "amount_incl_tax": int(item.amount_incl_tax),
        "tax_rate": int(item.tax_rate),
        "invoice_t_number": item.invoice_t_number,
        "is_invoice_valid": item.is_invoice_valid,
        "is_transitional_80": bool(item.is_transitional_80),
        "invoice_status_note": (
            None if item.invoice_status_note is None else str(item.invoice_status_note)
        ),
        "stay_start_date": item.stay_start_date,
        "nights": item.nights,
        "meal_breakfast_amount": item.meal_breakfast_amount,
        "masked_ocr_text": mask_text(description, person_names=person_names).masked_text,
        "receipt_file_id": item.receipt_file_id,
    }


def _check_total_amount(items: list[ClaimItemInput], claimed_total: int) -> int:
    """§6.4 の「`total_amount` はサーバーが再計算」。申請値と違えば R-4（§5.2 の R 群）。"""
    calculated = sum(int(item.amount_incl_tax) for item in items)
    if calculated != int(claimed_total):
        raise AppError(
            str(RuleCode.CLAIM_TOTAL_MISMATCH),
            "申請合計が明細と一致しません。明細の合計でもう一度入力し直してください。",
            status_code=422,
            details=[
                {
                    "field": "total_amount",
                    "expected": calculated,
                    "actual": int(claimed_total),
                    "type": "mismatch",
                }
            ],
        )
    return calculated


async def _create_in_transaction(
    *, payload: ClaimCreateRequest, user: CurrentUser, idempotency_key: str, trace_id: str
) -> _CreatedClaim:
    """§6.4 の作成（単一トランザクション。§6.0(a の冪再送を初回応答のコピーで返す）。"""
    async with session_scope() as db:
        existing = await db.scalar(
            select(ExpenseClaim).where(ExpenseClaim.idempotency_key == idempotency_key)
        )
        if existing is not None:
            if not await _matches_payload(db, claim=existing, payload=payload):
                raise AppError(
                    "IDEMPOTENCY_KEY_CONFLICT",
                    "同じ Idempotency-Key で別の内容です。",
                    status_code=409,
                    retryable=True,
                )
            detail = await _build_detail(db, existing)
            await db.commit()
            return _CreatedClaim(detail=detail, replayed=True)

        await _check_account(db, payload.selected_account_code)
        await _check_receipt_files(db, payload.receipt_items, user)
        _check_total_amount(payload.receipt_items, payload.total_amount)
        person_names = await _person_names(db)

        claim = ExpenseClaim(
            claim_no="PENDING",
            idempotency_key=idempotency_key,
            applicant_id=user.user_id,
            department=user.department,
            title=payload.title,
            purpose_text=payload.purpose_text,
            purpose_masked_text=mask_text(
                payload.purpose_text, person_names=person_names
            ).masked_text,
            attendees_json=_attendees_json(payload.attendees, person_names=person_names),
            selected_account_code=payload.selected_account_code,
            total_amount=sum(int(item.amount_incl_tax) for item in payload.receipt_items),
            status=ClaimStatus.DRAFT.value,
            version=1,
            resubmit_seq=1,
        )
        db.add(claim)
        await db.flush()
        _assign_claim_no(claim)
        for item in payload.receipt_items:
            values = _item_values(item, person_names=person_names)
            db.add(ReceiptItem(claim_id=int(claim.id), **values))
        await _append_human_event(
            db,
            user=user,
            claim=claim,
            trace_id=trace_id,
            event_code=AUDIT_EVENT_CLAIM_CREATED,
            comment=None,
            diff={"from_status": None, "to_status": claim.status, "version": 1},
        )
        await db.flush()
        detail = await _build_detail(db, claim)
        await db.commit()
        return _CreatedClaim(detail=detail, replayed=False)


def _assign_claim_no(claim: ExpenseClaim) -> None:
    """§4.2 の公開 ID（`EX-2026-0001`）を発行する。`period_key` も JST 基準のフッタとして付ける。"""
    created = claim.created_at if claim.created_at is not None else datetime.now()
    jst_day = jst_calendar_date(created)
    claim.claim_no = f"EX-{jst_day.year}-{int(claim.id):04d}"
    claim.period_key = jst_day.strftime("%Y-%m")


async def _matches_payload(
    db: AsyncSession, *, claim: ExpenseClaim, payload: ClaimCreateRequest
) -> bool:
    """冪再送の判定（§6.0(a の「キー内容が違う場合は 409」を、見える情報だけで見る）。

    比較するのは金額・日付・種別・税率（= ルール評価の土になる語）まで。マスク後の支払先名は
    名辞書に依存するため、ここでの比較に入れない（§5.1 の方針を崩さないための線引き）。
    """
    stored = list(
        (
            await db.scalars(
                select(ReceiptItem)
                .where(ReceiptItem.claim_id == claim.id)
                .order_by(ReceiptItem.id)
            )
        ).all()
    )
    if len(stored) != len(payload.receipt_items):
        return False
    for stored_item, requested in zip(stored, payload.receipt_items, strict=False):
        if (
            str(stored_item.item_kind) != str(requested.item_kind)
            or stored_item.receipt_date != requested.receipt_date
            or int(stored_item.tax_rate) != int(requested.tax_rate)
            or int(stored_item.amount_incl_tax) != int(requested.amount_incl_tax)
        ):
            return False
    return (
        str(claim.title) == payload.title
        and str(claim.purpose_text) == payload.purpose_text
        and str(claim.selected_account_code) == payload.selected_account_code
        and int(claim.total_amount) == int(payload.total_amount)
    )


async def _apply_payload(
    db: AsyncSession, *, claim: ExpenseClaim, payload: ClaimUpdateRequest, user: CurrentUser
) -> None:
    """DRAFT 編集の内容差し替え（明細は作り直し。§6.4 の「編集不可フィールド」は型で弾いた）。"""
    await _check_account(db, payload.selected_account_code)
    await _check_receipt_files(db, payload.receipt_items, user)
    # §6.4 の編集本文に `total_amount` は無い（サーバーが明細から決める。下の再計算が正しい値）
    person_names = await _person_names(db)
    claim.title = payload.title
    claim.purpose_text = payload.purpose_text
    claim.purpose_masked_text = mask_text(
        payload.purpose_text, person_names=person_names
    ).masked_text
    claim.attendees_json = _attendees_json(payload.attendees, person_names=person_names)
    claim.selected_account_code = payload.selected_account_code
    claim.total_amount = sum(int(item.amount_incl_tax) for item in payload.receipt_items)
    for item in list(await db.scalars(select(ReceiptItem).where(ReceiptItem.claim_id == claim.id))):
        await db.delete(item)
    await db.flush()
    for payload_item in payload.receipt_items:
        db.add(
            ReceiptItem(
            claim_id=int(claim.id),
            **_item_values(payload_item, person_names=person_names),
            )
        )


async def _resubmit_in_transaction(
    *,
    claim_id: int,
    user: CurrentUser,
    idempotency_key: str,
    trace_id: str,
    version: int | None,
) -> _ResubmitResult:
    """§5.4 / §6.5 の再提出（新伝票を作り、親は SUPERSEDED。内容の复制は §5.4 の 3 のみ行う）。"""
    async with session_scope() as db:
        existing = await db.scalar(
            select(ExpenseClaim).where(ExpenseClaim.idempotency_key == idempotency_key)
        )
        if existing is not None:
            if int(existing.parent_claim_id or 0) != claim_id:
                raise AppError(
                    "IDEMPOTENCY_KEY_CONFLICT",
                    "同じ Idempotency-Key で別の伝票を再提出しようとしています。",
                    status_code=409,
                    retryable=True,
                )
            return _ResubmitResult(
                body=_resubmit_body(existing), replayed=True
            )

        parent = await _load_owned_claim_or_404(db, claim_id=claim_id, user=user)
        current = ClaimStatus(str(parent.status))
        # §3.3 # 8（親は SUPERSEDED のみ）と遷移表の二重チェック
        assert_operation_source(current, RESUBMIT_ALLOWED_SOURCE_STATES, operation="再提出")
        assert_state_transition(current, ClaimStatus.SUPERSEDED)
        if version is not None:
            _require_version(parent, version, "再提出")

        child = ExpenseClaim(
            claim_no="PENDING",
            idempotency_key=idempotency_key,
            applicant_id=int(parent.applicant_id),
            department=str(parent.department),
            title=str(parent.title),
            purpose_text=str(parent.purpose_text),
            purpose_masked_text=str(parent.purpose_masked_text),
            attendees_json=dict(parent.attendees_json),
            selected_account_code=str(parent.selected_account_code),
            total_amount=int(parent.total_amount),
            status=ClaimStatus.DRAFT.value,
            version=1,
            resubmit_seq=int(parent.resubmit_seq) + 1,
            parent_claim_id=claim_id,
        )
        db.add(child)
        await db.flush()
        _assign_claim_no(child)
        parent_items = list(
            await db.scalars(
                select(ReceiptItem).where(ReceiptItem.claim_id == claim_id).order_by(ReceiptItem.id)
            )
        )
        for item in parent_items:
            values = {
                column.name: getattr(item, column.name)
                for column in ReceiptItem.__table__.columns  # §4.3 の全列をそのまま引き継ぐ
                if column.name not in {"id", "claim_id"}  # 子は自分の ID で作り直す
            }
            db.add(ReceiptItem(claim_id=int(child.id), **values))
        parent.status = ClaimStatus.SUPERSEDED.value
        parent.version = int(parent.version) + 1
        await _append_human_event(
            db,
            user=user,
            claim=parent,
            trace_id=trace_id,
            event_code=AUDIT_EVENT_CLAIM_RESUBMITTED,
            comment=None,
            diff={
                "from_status": str(current),
                "to_status": parent.status,
                "new_claim_id": int(child.id),
                "resubmit_seq": int(child.resubmit_seq),
            },
        )
        await db.flush()
        await _append_human_event(
            db,
            user=user,
            claim=child,
            trace_id=trace_id,
            event_code=AUDIT_EVENT_CLAIM_CREATED,
            comment=None,
            diff={
                "from_status": None,
                "to_status": child.status,
                "parent_claim_id": claim_id,
                "resubmit_seq": int(child.resubmit_seq),
            },
        )
        await db.commit()
        return _ResubmitResult(body=_resubmit_body(child), replayed=False)


def _resubmit_body(child: ExpenseClaim) -> ClaimResubmitResponse:
    """§6.5 の 201 本文（`inherited` に「何を引き継いだか」を必ず载せる）。"""
    return ClaimResubmitResponse(
        new_claim_id=int(child.id),
        parent_claim_id=int(child.parent_claim_id or 0),
        resubmit_seq=int(child.resubmit_seq),
        inherited=[
            "items",
            "receipt_file_references",
            "attendees",
            "purpose_text",
            "title",
            "selected_account_code",
            "total_amount",
        ],
    )


async def _reprocess_in_transaction(
    *,
    claim_id: int,
    user: CurrentUser,
    comment: str,
    idempotency_key: str,
    trace_id: str,
    version: int,
) -> pipeline.SubmitResult:
    """§3.3 #12 の再判定（run を 1 行作り、親の §3.3 #12 条件である comment を監査に残す）。"""
    async with session_scope() as db:
        claim = await _load_visible_claim_or_404(db, claim_id=claim_id, user=user)
        # 再実行も SoD の対象（§6.10）。判定は `deps.py` に集約されたものだけを呼ぶ。
        require_not_self_approve(int(claim.applicant_id), user)
        current = ClaimStatus(str(claim.status))
        # §3.3 # 12（AUTO_APPROVED のみ）と遷移表の二重チェック。`submit` と同じ遷移先なので
        # 開始状態を操作単位で確かめないと `DRAFT` が通ってしまう。
        assert_operation_source(current, REPROCESS_ALLOWED_SOURCE_STATES, operation="再判定")
        assert_state_transition(current, ClaimStatus.PROCESSING)
        _require_version(claim, version, "再判定")
        busy = await db.scalar(
            select(PipelineRun.id).where(
                PipelineRun.claim_id == claim_id,
                PipelineRun.status.in_(
                    [PipelineRunStatus.QUEUED.value, PipelineRunStatus.RUNNING.value]
                ),
            )
        )
        if busy is not None:
            raise AppError(
                "PIPELINE_BUSY",
                "この伝票は判定中です。完了後にもう一度お試しください。",
                status_code=409,
                retryable=True,
            )
        run = PipelineRun(
            claim_id=claim_id,
            trace_id=trace_id,
            idempotency_key=idempotency_key,
            triggered_by=user.user_id,
            kind=PipelineRunKind.REPROCESS.value,
            status=PipelineRunStatus.QUEUED.value,
            stage_progress=pipeline.build_stage_progress("STAGE0"),
        )
        db.add(run)
        try:
            await db.flush()
        except IntegrityError as exc:  # §4.11 の一意識に反する到着（M3-R2 の最終防衛線）
            raise AppError(
                "PIPELINE_BUSY",
                "この伝票は判定中です。完了後にもう一度お試しください。",
                status_code=409,
                retryable=True,
            ) from exc
        claim.status = ClaimStatus.PROCESSING.value
        claim.version = int(claim.version) + 1
        claim.status_detail = None
        await _append_human_event(
            db,
            user=user,
            claim=claim,
            trace_id=trace_id,
            event_code=AUDIT_EVENT_CLAIM_REPROCESS,
            comment=comment,
            diff={
                "from_status": str(current),
                "to_status": claim.status,
                "pipeline_run_id": int(run.id),
            },
            pipeline_run_id=int(run.id),
        )
        run_id = int(run.id)
        claim_id_value = int(claim.id)
        await db.commit()
    pipeline.schedule_run(run_id)
    return pipeline.SubmitResult(
        claim_id=claim_id_value, pipeline_run_id=run_id, trace_id=trace_id, replayed=False
    )


async def _append_human_event(
    db: AsyncSession,
    *,
    user: CurrentUser,
    claim: ExpenseClaim,
    trace_id: str,
    event_code: str,
    comment: str | None,
    diff: dict[str, Any],
    pipeline_run_id: int | None = None,
) -> AuditLog:
    """人間操作の監査を追記する（§4.13 / §6.6。書き方は `api/v1/_human_audit.py` に集約した）。"""
    return await append_human_action(
        db,
        user=user,
        claim=claim,
        trace_id=trace_id,
        event_code=event_code,
        comment=comment,
        diff=diff,
        pipeline_run_id=pipeline_run_id,
    )


async def _build_detail(db: AsyncSession, claim: ExpenseClaim) -> ClaimDetail:
    """§7.5 の詳細応答（明細・原本プロパティ・監査タイムライン・チェーンを含む）。"""
    items = list(
        (
            await db.scalars(
                select(ReceiptItem)
                .where(ReceiptItem.claim_id == claim.id)
                .order_by(ReceiptItem.id)
            )
        ).all()
    )
    receipt_ids = {int(item.receipt_file_id) for item in items if item.receipt_file_id is not None}
    receipts: list[ReceiptFile] = []
    if receipt_ids:
        receipts = list(
            (
                await db.scalars(
                    select(ReceiptFile).where(ReceiptFile.id.in_(receipt_ids))
                )
            ).all()
        )
    timeline = await _timeline_rows(db, claim_id=int(claim.id))
    chain = await _chain_nodes(db, claim)
    names = await _applicant_map(db, [claim])
    user_code, display_name = names.get(int(claim.applicant_id), ("", ""))
    return ClaimDetail(
        id=int(claim.id),
        claim_no=str(claim.claim_no),
        title=str(claim.title),
        applicant_user_code=user_code,
        applicant_display_name=display_name,
        department=str(claim.department),
        status=str(claim.status),
        status_detail=claim.status_detail,
        triage_tier=claim.triage_tier,
        confidence_score=claim.confidence_score,
        total_amount=int(claim.total_amount),
        selected_account_code=str(claim.selected_account_code),
        recommended_account_code=claim.recommended_account_code,
        account_matched=None if claim.account_matched is None else bool(claim.account_matched),
        # 生（purpose_text）は返さない（captain 決定・§4.2/§5.1）。マスク済みのみ。
        purpose_masked_text=str(claim.purpose_masked_text),
        attendees_json=dict(claim.attendees_json),
        ai_reasoning_summary=claim.ai_reasoning_summary,
        return_guidance_text=claim.return_guidance_text,
        resubmit_seq=int(claim.resubmit_seq),
        parent_claim_id=claim.parent_claim_id,
        version=int(claim.version),
        submitted_at=claim.submitted_at,
        decided_at=claim.decided_at,
        created_at=claim.created_at,
        updated_at=claim.updated_at,
        items=[_to_item_out(item) for item in items],
        receipt_files=[_to_receipt_meta(receipt) for receipt in receipts],
        timeline=timeline,
        parent=chain[0],
        children=chain[1],
    )


def _to_item_out(item: ReceiptItem) -> ClaimItemOut:
    return ClaimItemOut(
        id=int(item.id),
        receipt_file_id=item.receipt_file_id,
        item_kind=str(item.item_kind),
        vendor_name=str(item.vendor_name),
        receipt_date=item.receipt_date,
        stay_start_date=item.stay_start_date,
        nights=item.nights,
        meal_breakfast_amount=item.meal_breakfast_amount,
        amount_excl_tax=int(item.amount_excl_tax),
        tax_amount=int(item.tax_amount),
        amount_incl_tax=int(item.amount_incl_tax),
        tax_rate=int(item.tax_rate),
        invoice_t_number=item.invoice_t_number,
        is_invoice_valid=item.is_invoice_valid,
        is_transitional_80=bool(item.is_transitional_80),
        invoice_status_note=item.invoice_status_note,
        masked_ocr_text=str(item.masked_ocr_text),
        ocr_confidence=item.ocr_confidence,
    )


def _to_receipt_meta(receipt: ReceiptFile) -> ReceiptFileMeta:
    return ReceiptFileMeta(
        id=int(receipt.id),
        sha256=str(receipt.sha256),
        mime_type=str(receipt.mime_type),
        byte_size=int(receipt.byte_size),
        image_width=receipt.image_width,
        image_height=receipt.image_height,
        quality_status=str(receipt.quality_status),
        quality_detail=receipt.quality_detail,
        ocr_source=str(receipt.ocr_source),
        uploaded_at=receipt.uploaded_at,
    )


async def _timeline_rows(
    db: AsyncSession, *, claim_id: int, limit: int = CLAIM_TIMELINE_MAX_ROWS
) -> list[ClaimTimelineEntry]:
    """§7.5 のタイムライン（追記専用をそのまま読む。`chain_seq` 順。最後 N 件で打ち切る）。"""
    rows = (
        await db.execute(
            select(AuditLog, User.user_code)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(AuditLog.claim_id == claim_id)
            .order_by(AuditLog.chain_seq.desc())
            .limit(limit)
        )
    ).all()
    entries = [
        ClaimTimelineEntry(
            id=int(log.id),
            chain_seq=int(log.chain_seq),
            trace_id=str(log.trace_id),
            stage=str(log.stage),
            event_code=str(log.event_code),
            actor_type=str(log.actor_type),
            actor_user_code=user_code,
            rule_code=log.rule_code,
            model=log.model,
            prompt_version=log.prompt_version,
            llm_mode=log.llm_mode,
            execution_time_ms=int(log.execution_time_ms),
            output_snapshot=log.output_snapshot,
            row_hash=str(log.row_hash),
            created_at=log.created_at,
        )
        for log, user_code in rows
    ]
    return list(reversed(entries))


async def _chain_nodes(
    db: AsyncSession, claim: ExpenseClaim
) -> tuple[ClaimChainNode | None, list[ClaimChainNode]]:
    """§7.5 の親→子チェーン（`resubmit_seq` 付き。自分自身は除いて读む）。"""
    parent: ClaimChainNode | None = None
    if claim.parent_claim_id is not None:
        parent_claim = await db.get(ExpenseClaim, int(claim.parent_claim_id))
        if parent_claim is not None:
            parent = _to_chain_node(parent_claim)
    children = list(
        (
            await db.scalars(
                select(ExpenseClaim)
                .where(ExpenseClaim.parent_claim_id == claim.id)
                .order_by(ExpenseClaim.resubmit_seq)
            )
        ).all()
    )
    return parent, [_to_chain_node(child) for child in children]


def _to_chain_node(claim: ExpenseClaim) -> ClaimChainNode:
    return ClaimChainNode(
        id=int(claim.id),
        claim_no=str(claim.claim_no),
        resubmit_seq=int(claim.resubmit_seq),
        status=str(claim.status),
        created_at=claim.created_at,
    )
