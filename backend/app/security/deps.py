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

from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.constants import (
    CF_ACCESS_JWT_HEADER,
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    RoleCode,
)
from app.db.session import get_session, session_scope
from app.errors import AppError
from app.security import access_jwt
from app.security.access_jwt import AccessIdentity
from app.security.csrf import validate_csrf_token
from app.security.session_cookie import set_session_cookie
from app.security.session_policy import resolve_session_policy
from app.security.session_store import find_active_session, slide_session_expiry, utc_now

SOD_VIOLATION_CODE: Final[str] = "SoD_RULE_VIOLATION"
FORBIDDEN_ROLE_CODE: Final[str] = "FORBIDDEN_ROLE"
CSRF_INVALID_CODE: Final[str] = "CSRF_TOKEN_INVALID"

# Cloudflare Access 系のエラーコード（§6.0 追記。§14.3 の v2.3 メモと同じ名前）
AUTH_MODE_ACCESS_CODE: Final[str] = "AUTH_MODE_ACCESS"
ACCESS_USER_NOT_PROVISIONED_CODE: Final[str] = "ACCESS_USER_NOT_PROVISIONED"
ACCESS_UNAVAILABLE_CODE: Final[str] = "ACCESS_UNAVAILABLE"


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


async def authenticate_access_request(request: Request) -> AccessIdentity:
    """`Cf-Access-Jwt-Assertion` を検証して Access アイデンティティを返す（§8.2）。

 - 未取得・不正は 401 `AUTH_REQUIRED`（列挙の手掛かりを出さない）。
 - JWKS 取得の通信エラーは 503 `ACCESS_UNAVAILABLE`（Front は自動リトライの手掛かりにする）。

 `/auth/access`（bootstrap）と `get_current_user`（毎リクエスト）の**単一の入口**とする。
 """
    token = request.headers.get(CF_ACCESS_JWT_HEADER)
    if not token:
        raise AppError(
            "AUTH_REQUIRED",
            "Cloudflare Access の認証情報が必要です。画面を再読み込みしてください。",
            status_code=401,
        )
    try:
        return await access_jwt.verify_access_jwt(token)
    except access_jwt.AccessJwtError as exc:
        if exc.code == access_jwt.CODE_UNAVAILABLE:
            raise AppError(
                ACCESS_UNAVAILABLE_CODE,
                "認証サービスの応答が遅れています。少しおいて再試行してください。",
                status_code=503,
                retryable=True,
            ) from exc
        raise AppError(
            "AUTH_REQUIRED",
            "Cloudflare Access の認証を検出できませんでした。画面を再読み込みしてください。",
            status_code=401,
        ) from exc


def _unauthenticated() -> AppError:
    return AppError(
        "AUTH_REQUIRED",
        "ログインが必要です。",
        status_code=401,
    )


def _session_expired() -> AppError:
    # 署名不正・期限切れ・失効・ユーザー無効はすべて同じ 401（列挙の手掛かりを出さない）
    return AppError(
        "SESSION_EXPIRED",
        "セッションの有効期限が切れました。もう一度ログインしてください。",
        status_code=401,
    )


async def get_current_user(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
) -> CurrentUser:
    """現在のユーザーを解決する（未ログイン・失効は 401）。

    - local モード: 署名付きセッション Cookie のみ（現状の正そのまま）。
    - access モード: **毎回 Access JWT を検証**し、セッションのユーザーとメールが一致する
      ことまで見る（§8.3 / §14.2 Q7）。加えて C3 実装済み：アクティブなリクエストのたびに
      実効期限（`min(now + 無操作 30 分, created + 絶対 12 時間）`）へスライドし、
      Cookie も同じ残余ぶんの `Max-Age` で再設定する（§8.3。local はこの節を通らない）。
    """
    settings = get_settings()
    cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
    if settings.auth_mode == "access":
        identity = await authenticate_access_request(request)
    if not cookie_value:
        raise _unauthenticated()
    found = await find_active_session(db, cookie_value)
    if found is None:
        raise _session_expired()
    session, user = found
    if settings.auth_mode == "access":
        # セッション行と JWT の主体が違うならその Cookie は使わない（取り違え・移譲の拒否）
        if (user.email or "").strip().lower() != identity.email_normal:
            raise AppError(
                "AUTH_REQUIRED",
                "ログインしているユーザーが変更されました。再度認証してください。",
                status_code=401,
            )
        # §8.3 の無操作タイマ（C3）。アクティブ毎に実効期限へ設定し直すことで
        # 「30 分の無操作はスライド」「12 時間の絶対上限は超えて伸びない」を 1 式のまま実現する。
        # 読み取り用セッション（get_session）とは別に、書き込み専用の短いトランザクションで
        # 伸ばす（`.agents/08` の書き込みは session_scope の慣習どおり）。
        # 同一セッションへの並行リクエストは、いずれの順序で来ても同じ式による「その時点の実効値」で
        # 決定する（＝最後の書き込みが直近の活動ぶんになり、破棄されない）。
        policy = resolve_session_policy(settings)
        now = utc_now()
        new_expiry = policy.effective_expiry(created_at=session.created_at, now=now)
        async with session_scope() as write_db:
            await slide_session_expiry(write_db, session.session_id_hash, new_expiry=new_expiry)
        set_session_cookie(
            response,
            cookie_value,
            max_age_seconds=policy.remaining_cookie_seconds(
                created_at=session.created_at, now=now
            ),
        )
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
