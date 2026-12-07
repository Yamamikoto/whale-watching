"""認証・認可の依存関数（設計書 §5.8 / §6.10、ADR-01）。

**職務分掌（SoD）の判定はこのモジュールに集約する。** API ごとに別実装を作らない
（§6.10「強制箇所は `deps.py require_not_self_approve`」）。違反は 403 `SoD_RULE_VIOLATION`。

- `get_current_user`: セッション Cookie（署名付き）から `CurrentUser` を解決する。
  本文の `applicant_id` / `reviewer_id` は**受け付けない**（§5.8 / §6.0(a)）。
- `require_role`: ロールで制限する（`AUDITOR` は読み取り専用＝`review` 不可）。
- `require_csrf`: 書き込み API の二重送信検証。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME, RoleCode
from app.db.session import get_session
from app.errors import AppError
from app.security.csrf import validate_csrf_token
from app.security.session_store import find_active_session

SOD_VIOLATION_CODE: Final[str] = "SoD_RULE_VIOLATION"
FORBIDDEN_ROLE_CODE: Final[str] = "FORBIDDEN_ROLE"
CSRF_INVALID_CODE: Final[str] = "CSRF_TOKEN_INVALID"


@dataclass(frozen=True)
class CurrentUser:
    """セッションから確定した「現在のユーザー」。本文の ID は一切使わない。"""

    user_id: int
    user_code: str
    display_name: str
    department: str
    role_code: RoleCode
    session_id_hash: str


def permissions_for_role(role_code: RoleCode) -> dict[str, bool]:
    """§6.10 の権限マトリクス（`/auth/me` の応答と UI のボタン活性に使う）。"""
    if role_code is RoleCode.APPLICANT:
        return {
            "claim:write_own": True,
            "claim:review": False,
            "claim:reprocess": False,
            "config:update": False,
            "audit:read": True,
            "audit:verify": False,
            "receipt:read": True,
        }
    if role_code is RoleCode.ACCOUNTING:
        return {
            "claim:write_own": True,
            "claim:review": True,
            "claim:reprocess": True,
            "config:update": False,
            "audit:read": True,
            "audit:verify": True,
            "receipt:read": True,
        }
    if role_code is RoleCode.ADMIN:
        return {
            "claim:write_own": True,
            "claim:review": False,
            "claim:reprocess": False,
            "config:update": True,
            "audit:read": True,
            "audit:verify": True,
            "receipt:read": True,
        }
    # AUDITOR: 読み取り専用（review・設定変更・改ざん検証以外の書き込みは不可）
    return {
        "claim:write_own": False,
        "claim:review": False,
        "claim:reprocess": False,
        "config:update": False,
        "audit:read": True,
        "audit:verify": True,
        "receipt:read": True,
    }


async def get_current_user(
    request: Request, db: Annotated[AsyncSession, Depends(get_session)]
) -> CurrentUser:
    """署名付きセッション Cookie から現在のユーザーを解決する（未ログイン・失効は 401）。"""
    cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
    if not cookie_value:
        raise AppError(
            "AUTH_REQUIRED",
            "ログインが必要です。",
            status_code=401,
        )
    found = await find_active_session(db, cookie_value)
    if found is None:
        # 署名不正・期限切れ・失効・ユーザー無効はすべて同じ 401（列挙の手掛かりを出さない）
        raise AppError(
            "SESSION_EXPIRED",
            "セッションの有効期限が切れました。もう一度ログインしてください。",
            status_code=401,
        )
    session, user = found
    return CurrentUser(
        user_id=user.id,
        user_code=user.user_code,
        display_name=user.display_name,
        department=user.department,
        role_code=RoleCode(user.role_code),
        session_id_hash=session.session_id_hash,
    )


async def require_csrf(
    request: Request,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """書き込み API の二重送信検証（`csrf_token` Cookie と `X-CSRF-Token` の一致）。"""
    valid = await validate_csrf_token(
        db,
        user_id=user.user_id,
        cookie_token=request.cookies.get(CSRF_COOKIE_NAME),
        header_token=request.headers.get(CSRF_HEADER_NAME),
    )
    if not valid:
        raise AppError(
            CSRF_INVALID_CODE,
            "セッションの検証に失敗しました。画面を再読み込みして再試行してください。",
            status_code=403,
        )


def require_role(*roles: RoleCode) -> Callable[..., Awaitable[CurrentUser]]:
    """指定ロールだけを許可する依存関数を作る（§6.10）。"""
    allowed: frozenset[str] = frozenset(str(role) for role in roles)

    async def dependency(
        user: Annotated[CurrentUser, Depends(get_current_user)],
    ) -> CurrentUser:
        if str(user.role_code) not in allowed:
            raise AppError(
                FORBIDDEN_ROLE_CODE,
                "この操作は許可されていません。",
                status_code=403,
            )
        return user

    return dependency


def require_not_self_approve(applicant_id: int, user: CurrentUser) -> None:
    """自分の伝票を承認させない（**SoD の唯一の判定箇所**。§5.8 / §6.10）。

    承認・却下・人手差戻し・再実行の各 API は、対象伝票の `applicant_id` を読み出した直後に
    本関数を必ず呼ぶ（`ACCOUNTING` にも適用される）。
    """
    if applicant_id == user.user_id:
        raise AppError(
            SOD_VIOLATION_CODE,
            "自分の申請は承認できません（職務分掌）。",
            status_code=403,
        )


# よく使うロール束（API 側は `Depends(require_reviewer)` の形で使う）
REVIEWER_ROLES: Final[tuple[RoleCode, ...]] = (RoleCode.ACCOUNTING,)
ADMIN_ROLES: Final[tuple[RoleCode, ...]] = (RoleCode.ADMIN,)
AUDIT_VERIFY_ROLES: Final[tuple[RoleCode, ...]] = (
    RoleCode.ACCOUNTING,
    RoleCode.ADMIN,
    RoleCode.AUDITOR,
)

require_reviewer: Final[Callable[..., Awaitable[CurrentUser]]] = require_role(
    *REVIEWER_ROLES
)
require_admin: Final[Callable[..., Awaitable[CurrentUser]]] = require_role(*ADMIN_ROLES)
require_audit_verifier: Final[Callable[..., Awaitable[CurrentUser]]] = require_role(
    *AUDIT_VERIFY_ROLES
)
