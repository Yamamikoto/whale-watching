"""`POST /api/v1/claims/{id}/review`（設計書 §6.6 / §6.10 / §3.3 の # 9〜11）。

- 実行ロールは ACCOUNTING のみ（`require_reviewer`）。ADMIN・AUDITOR・APPLICANT は 403（§6.10）。
- **職務分掌（SoD）の判定はこのファイルに書かない**（§6.10「強制箇所は `deps.py`」）。
  伝票の `applicant_id` を読む → `require_not_self_approve` に渡すだけに留める。
- `action` は `APPROVE` / `RETURN` / `REJECT`（§3.3 # 9〜11）。`triage_tier` は **書き換えない**
  （AI 判定の記録は不変で、人間操作だけが増える。§6.6 の注記）。
- 実行は `audit_logs` へ `HUMAN_ACTION`（`actor_user_id` / comment / 判定差分）を書き、`version` を
 上げる（§6.6）。**単一トランザクション**・楽観ロック・状態機械の二重チェック（§6.0(d）を通る。
- 同一 `Idempotency-Key` の再送は初回本文を 200 で返す（§6.0(a）。初回は 201。
"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1._human_audit import append_human_action
from app.api.v1._idempotency import lookup as replay_lookup
from app.api.v1._idempotency import remember, replay_key
from app.constants import (
    AUDIT_EVENT_HUMAN_ACTION,
    CACHE_CONTROL_NO_STORE,
    REVIEW_ALLOWED_SOURCE_STATES,
    ClaimStatus,
    assert_operation_source,
    assert_state_transition,
)
from app.db.models import AccountCode, ExpenseClaim
from app.db.session import session_scope
from app.errors import AppError
from app.schemas.review import ReviewDecisionDiff, ReviewRequest, ReviewResponse
from app.security.deps import (
    CurrentUser,
    get_current_user,
    require_csrf,
    require_not_self_approve,
    require_reviewer,
)
from app.trace import get_trace_id, new_trace_id

router = APIRouter(prefix="/claims", tags=["review"])

_NOT_FOUND_MESSAGE = "対象が見つかりません。"
_UNKNOWN_ACCOUNT_MESSAGE = "指定された勘定科目が見つかりません。科目を選び直してください。"

#: §6.6 の表（action → 結果ステータス）。§3.3 の遷移表と照合して通す
_ACTION_TARGET_STATUS: Final[dict[str, ClaimStatus]] = {
    "APPROVE": ClaimStatus.APPROVED,
    "RETURN": ClaimStatus.RETURNED_BY_HUMAN,
    "REJECT": ClaimStatus.REJECTED,
}
#: コメント・理由が必須の action（§6.6 の表。「編集可能」が RETURN、「理由必須」が REJECT）
_COMMENT_REQUIRED_ACTIONS: Final[frozenset[str]] = frozenset({"RETURN", "REJECT"})


@router.post(
    "/{claim_id}/review",
    response_model=ReviewResponse,
    status_code=201,
    summary="経理 HITL（承認／人手差戻し／却下）。version・CSRF・職務分掌が必須",
    responses={
        200: {"description": "同一 Idempotency-Key の再送（初回応答のコピー）"},
        403: {
            "description": "ロール違反（`FORBIDDEN_ROLE`）と職務分掌違反（`SoD_RULE_VIOLATION`）"
        },
        409: {"description": "状態機械の二重チェック・楽観ロック"},
        422: {"description": "RETURN / REJECT で comment 未指定"},
    },
)
async def review_claim(
    claim_id: int,
    payload: ReviewRequest,
    request: Request,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _reviewer: Annotated[None, Depends(require_reviewer)],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", description="UUID（§6.0(a））")
    ] = None,
) -> ReviewResponse:
    """§6.6 の HITL 操作（本文に `reviewer_id` は無く、セッションで解決する。ADR-01）。"""
    key = _require_idempotency_key(idempotency_key)
    _check_comment_required(payload)

    cache_key = replay_key("review", claim_id, key)
    cached = replay_lookup(cache_key)
    if cached is not None:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
        response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
        return ReviewResponse.model_validate(cached)

    trace_id = str(getattr(request.state, "trace_id", None) or get_trace_id() or new_trace_id())
    body = await _review_in_transaction(
        claim_id=claim_id,
        user=user,
        payload=payload,
        trace_id=trace_id,
    )
    remember(cache_key, body.model_dump(mode="json"))
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return body


def _require_idempotency_key(raw: str | None) -> str:
    """§6.0(a（作成・提出・レビュー・再提出の POST で必須）。§6.6 の Header 指定に対応する。"""
    key = (raw or "").strip()
    if not key:
        raise AppError(
            "VALIDATION_ERROR",
            "Idempotency-Key ヘッダが必要です。",
            status_code=400,
            details=[{"field": "Idempotency-Key", "message": "必須です", "type": "missing"}],
        )
    return key


def _check_comment_required(payload: ReviewRequest) -> None:
    """§6.6 の表にある「コメント必須・理由必須」（入力不足は §6.0(b) の 422 に寄せる）。"""
    if payload.action in _COMMENT_REQUIRED_ACTIONS and not (payload.comment or "").strip():
        raise AppError(
            "MISSING_REVIEW_COMMENT",
            "差戻し・却下には理由（comment）を入力してください。",
            status_code=422,
            details=[{"field": "comment", "message": "必須です", "type": "required"}],
        )


async def _review_in_transaction(
    *,
    claim_id: int,
    user: CurrentUser,
    payload: ReviewRequest,
    trace_id: str,
) -> ReviewResponse:
    """review の実作業（単一トランザクション。楽観ロックと状態機械の両方を通す。§6.0(d））。"""
    async with session_scope() as db:
        claim = await db.get(ExpenseClaim, claim_id)
        if claim is None:
            raise AppError("NOT_FOUND", _NOT_FOUND_MESSAGE, status_code=404)

        # SoD の判定をここに書かない（§6.10）。`applicant_id` を読む → deps へ渡すだけ。
        require_not_self_approve(int(claim.applicant_id), user)

        target = _ACTION_TARGET_STATUS[payload.action]
        current = ClaimStatus(str(claim.status))
        # §3.3 # 9〜11 の開始状態と遷移表の二重チェック（§6.0(d「楽観ロックと状態機械」）。
        assert_operation_source(current, REVIEW_ALLOWED_SOURCE_STATES, operation="判定")
        assert_state_transition(current, target)
        _require_version(claim, payload.version)

        override = payload.override_account_code
        # 判定差分は「変わる前」と「変わった後」の両方を载せる（§6.6 の audit と同じ順で見る）。
        # 科目の適用より前に読むことで、from / to が入れ替わらないようにする。
        diff = _decision_diff(claim, target=target, override=override)
        if override is not None:
            await _apply_account_override(db, claim=claim, code=override)

        claim.status = target.value
        claim.status_detail = None
        claim.version = int(claim.version) + 1
        # `decided_at` は AI 判定の完了時刻として残る（§4.2 の列の意味）。人間操作の時刻は
        # §4.13 の `created_at` と `chain_seq` で辿れるため、ここでは書き換えない。

        audit_log = await append_human_action(
            db,
            user=user,
            claim=claim,
            trace_id=trace_id,
            event_code=AUDIT_EVENT_HUMAN_ACTION,
            comment=payload.comment,
            diff={"action": payload.action, **diff.model_dump()},
        )
        await db.flush()
        body = ReviewResponse(
            claim_id=int(claim.id),
            action=payload.action,
            status=str(claim.status),
            triage_tier=claim.triage_tier,
            version=int(claim.version),
            comment=payload.comment,
            decision_diff=diff,
            decided_at=claim.decided_at,
            audit_log_id=int(audit_log.id),
        )
        await db.commit()
        return body


def _decision_diff(
    claim: ExpenseClaim, *, target: ClaimStatus, override: str | None
) -> ReviewDecisionDiff:
    """判定差分（§6.6 の「`audit_logs` に判定差分を書く」に対応させる）。

    `triage_tier` は書き換えないので、同じ値のまま変わらないことを確認できる形になる。
    """
    return ReviewDecisionDiff(
        from_status=str(claim.status),
        to_status=target.value,
        from_triage_tier=claim.triage_tier,
        to_triage_tier=claim.triage_tier,
        from_account_code=str(claim.selected_account_code),
        to_account_code=override if override is not None else str(claim.selected_account_code),
    )


def _require_version(claim: ExpenseClaim, version: int) -> None:
    """§6.0(d の楽観ロック（不一致は 409 `CONFLICT_VERSION`）。"""
    if int(claim.version) != int(version):
        raise AppError(
            "CONFLICT_VERSION",
            "他のユーザーがこの伝票を更新したため、レビューできませんでした。",
            status_code=409,
            retryable=True,
            details=[{"field": "version", "expected": int(claim.version), "actual": int(version)}],
        )


async def _apply_account_override(
    db: AsyncSession, *, claim: ExpenseClaim, code: str
) -> None:
    """`override_account_code` を適用する（§6.6 の表の「AI 推奨科目を適用する場合」だけ）。

    `recommended_account_code` と `account_matched` は Stage 3 の記録のまま残す（§6.6「AI 判定の
    記録は不変」。人間が選んだ科目だけを `selected_account_code` に反映する）。
    """
    if await db.get(AccountCode, code) is None:
        raise AppError("UNKNOWN_ACCOUNT_CODE", _UNKNOWN_ACCOUNT_MESSAGE, status_code=400)
    claim.selected_account_code = code
