"""認証 API（設計書 §5.8 / §6.0(e)）: login / logout / me / csrf-token + Access 拡張。

- `POST /auth/login`: ロック判定 → パスワード検証 → セッション発行 → CSRF 発行 → Cookie 設定。
  ユーザー不明とパスワード不一致は**同一メッセージ・同一 401**（ユーザー列挙を防ぐ）。
  5 回失敗で 15 分ロックし、ロック中の試行は 429 `LOGIN_LOCKED` + `Retry-After`。
  `AUTH_MODE=access` のデプロイでは **403 `AUTH_MODE_ACCESS`**（パスワードログインを無効化）。
- `POST /auth/logout`: `sessions.revoked_at` を立てる（CSRF 検証つき＝書き込み API）。
- `GET /auth/me`: 自分・ロール・権限・氏名。
- `GET /auth/csrf-token`: 二重送信トークンの再発行（非 HttpOnly Cookie と本文の両方に返す）。
- `GET /auth/config`: 認証方式の公開（§8.2 表。`auth_mode` に加え、セッション絶対時間の
  `session_ttl_hours` と `access_logout_url` も返す＝F3・C3。秘密値は返さない）。
- `POST /auth/access`: Access JWT を検証し、メール対応付けでアプリセッションを発行する
  （§8.2 の bootstrap。ユーザー未登録は 403 `ACCESS_USER_NOT_PROVISIONED`）。

エラーコードは §6.0(b) の 401/403/429 の系統に合わせる（`AUTH_FAILED` は 401 の詳細コード）。
パスワード・ハッシュ・セッショントークンは応答にもログにも出さない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select

from app.config import Settings, get_settings
from app.constants import (
    AUDIT_EVENT_AUTH_LOCKED,
    AUDIT_EVENT_AUTH_LOGIN,
    AUDIT_EVENT_AUTH_LOGIN_FAILED,
    AUDIT_EVENT_AUTH_LOGOUT,
    AUTH_ACCESS_RATE_LIMIT_PER_MINUTE,
    CACHE_CONTROL_NO_STORE,
    CF_ACCESS_LOGOUT_PATH,
    CSRF_COOKIE_NAME,
    LOGIN_LOCK_MINUTES,
    LOGIN_MAX_FAILED_ATTEMPTS,
    SESSION_COOKIE_NAME,
    SESSION_COOKIE_PATH,
    ActorType,
    AuditStage,
    RoleCode,
)
from app.db.models import Session, User
from app.db.session import session_scope
from app.errors import AppError
from app.schemas.auth import (
    AuthConfigResponse,
    CsrfTokenResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    MeResponse,
    UserSummary,
)
from app.security.csrf import issue_csrf_token, revoke_csrf_token
from app.security.deps import (
    ACCESS_UNAVAILABLE_CODE,  # noqa: F401  （API のレスポンス記述に使うため import を保つ）
    ACCESS_USER_NOT_PROVISIONED_CODE,
    AUTH_MODE_ACCESS_CODE,
    CurrentUser,
    authenticate_access_request,
    get_current_user,
    permissions_for_role,
    require_csrf,
)
from app.security.password import dummy_verify, verify_password
from app.security.ratelimit import anonymous_rate_limit
from app.security.session_cookie import set_session_cookie
from app.security.session_policy import resolve_session_policy
from app.security.session_store import (
    create_session,
    purge_expired_sessions,
    revoke_session,
    sign_session_id,
    utc_now,
)
from app.services import audit_chain

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

# ユーザー不明・パスワード不一致で**同じ**文言を返す（§8.2 A1-02）
_LOGIN_FAILED_MESSAGE = "ユーザーIDまたはパスワードが正しくありません。"
_LOCKED_MESSAGE = "試行回数の上限に達したため、しばらくロックされています。"


@dataclass(frozen=True)
class _LoginOutcome:
    """成功時の Cookie 値と応答本文（`session_scope` の外へ持ち出すため）。

    `cookie_max_age_seconds` は発効時点の実効期限ぶん（§9 C3「Cookie Max-Age は動的」。
    local=8 時間 / access=無操作時間ぶん）。値そのものなので本文には載せない。
    """

    signed_session_id: str
    csrf_token: str
    body: LoginResponse
    cookie_max_age_seconds: int


def _user_summary(user: CurrentUser) -> UserSummary:
    return UserSummary(
        user_code=user.user_code,
        display_name=user.display_name,
        department=user.department,
        role_code=user.role_code.value,
    )


def _csrf_cookie_max_age() -> int:
    """CSRF Cookie の Max-Age はアプリセッションの**絶対時間**に揃える（スライドなし。§8.3・C3。
    絶対時間は `AUTH_MODE` ごとの方針（session_policy）に集約。local は従来どおり 8 時間。
    """
    return resolve_session_policy().cookie_max_age_seconds


def _set_csrf_cookie(response: Response, csrf_token: str) -> None:
    """`csrf_token` は JS から読む必要があるため **HttpOnly にしない**（二重送信）。"""
    response.set_cookie(
        CSRF_COOKIE_NAME,
        csrf_token,
        max_age=_csrf_cookie_max_age(),
        httponly=False,
        samesite="strict",
        path=SESSION_COOKIE_PATH,
        secure=get_settings().app_env == "prod",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE_NAME, path=SESSION_COOKIE_PATH)
    response.delete_cookie(CSRF_COOKIE_NAME, path=SESSION_COOKIE_PATH)


@dataclass(frozen=True)
class _AuthAudit:
    """認証イベントの監査内容（R-1: パスワード・ハッシュ・PII を含めない）。"""

    event_code: str
    actor_user_id: int | None
    output: dict[str, Any]


async def _record_auth_audit(
    *, request: Request, audit: _AuthAudit, user_code: str
) -> None:
    """`STAGE0_AUTH` の認証イベントを 1 行追記する（§5.7 / M1 レビュー R-1）。"""
    trace_id = str(getattr(request.state, "trace_id", None) or "")
    async with session_scope() as db:
        await audit_chain.append_audit_event(
            db,
            trace_id=trace_id or "n/a",
            stage=AuditStage.STAGE0_AUTH.value,
            event_code=audit.event_code,
            actor_type=ActorType.HUMAN.value,
            actor_user_id=audit.actor_user_id,
            input_snapshot={"user_code": user_code},
            output_snapshot=audit.output,
            execution_time_ms=0,
        )


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="ログイン（セッション Cookie と CSRF トークンを発行）",
    responses={
        401: {"description": "認証失敗（ユーザー不明・パスワード不一致を区別しない）"},
        429: {"description": "ロック中（Retry-After 付き）"},
    },
)
async def login(payload: LoginRequest, request: Request, response: Response) -> LoginResponse:
    """認証してセッションを開始する（§5.8）。認証イベントは `STAGE0_AUTH` に残す。"""
    if get_settings().auth_mode == "access":
        # Access デプロイではパスワードログインを作らない（フロントは /auth/config で分岐する）
        raise AppError(
            AUTH_MODE_ACCESS_CODE,
            "このデプロイでは Cloudflare Access を使います（パスワードログインはありません）。",
            status_code=403,
        )
    now = utc_now()
    outcome: _LoginOutcome | None = None
    failure: AppError | None = None
    locked: AppError | None = None
    audit: _AuthAudit | None = None

    async with session_scope() as db:
        user = await db.scalar(select(User).where(User.user_code == payload.user_code))

        if user is not None and user.locked_until is not None and user.locked_until > now:
            retry_after = max(1, int((user.locked_until - now).total_seconds()) + 1)
            locked = AppError(
                "LOGIN_LOCKED",
                _LOCKED_MESSAGE,
                status_code=429,
                retryable=True,
                headers={"Retry-After": str(retry_after)},
            )
            audit = _AuthAudit(
                event_code=AUDIT_EVENT_AUTH_LOCKED,
                actor_user_id=int(user.id),
                output={"retry_after_seconds": retry_after, "outcome": "locked"},
            )
        elif user is None or not user.is_active:
            # ユーザー不明でも同じだけ時間をかける（応答時間から列挙されないように）
            dummy_verify(payload.password)
            failure = AppError("AUTH_FAILED", _LOGIN_FAILED_MESSAGE, status_code=401)
            audit = _AuthAudit(
                event_code=AUDIT_EVENT_AUTH_LOGIN_FAILED,
                actor_user_id=None,
                output={"reason": "invalid_credentials", "outcome": "failure"},
            )
        elif not verify_password(payload.password, user.password_hash):
            user.failed_login_count = (user.failed_login_count or 0) + 1
            if user.failed_login_count >= LOGIN_MAX_FAILED_ATTEMPTS:
                user.locked_until = now + timedelta(minutes=LOGIN_LOCK_MINUTES)
            failure = AppError("AUTH_FAILED", _LOGIN_FAILED_MESSAGE, status_code=401)
            audit = _AuthAudit(
                event_code=AUDIT_EVENT_AUTH_LOGIN_FAILED,
                actor_user_id=int(user.id),
                output={
                    "reason": "invalid_credentials",
                    "outcome": "failure",
                    "failed_login_count": int(user.failed_login_count),
                    "locked": user.locked_until is not None,
                },
            )
        else:
            user.failed_login_count = 0
            user.locked_until = None
            # 方針は 1 箇所（session_policy）。local は 8 時間固定のまま（=従来と同一の値）
            policy = resolve_session_policy()
            session_id, session_row = await create_session(
                db,
                user_id=user.id,
                ip=request.client.host if request.client else None,
                user_agent=request.headers.get("user-agent"),
                now=now,
            )
            csrf_token, _csrf_expires_at = await issue_csrf_token(
                db, user_id=user.id, now=now, expires_at=policy.absolute_expiry(now)
            )
            outcome = _LoginOutcome(
                signed_session_id=sign_session_id(session_id),
                csrf_token=csrf_token,
                body=LoginResponse(
                    user=UserSummary(
                        user_code=user.user_code,
                        display_name=user.display_name,
                        department=user.department,
                        role_code=RoleCode(user.role_code).value,
                    ),
                    csrf_token=csrf_token,
                    session_expires_at=session_row.expires_at,
                ),
                cookie_max_age_seconds=policy.remaining_cookie_seconds(
                    created_at=session_row.created_at, now=now
                ),
            )
            audit = _AuthAudit(
                event_code=AUDIT_EVENT_AUTH_LOGIN,
                actor_user_id=int(user.id),
                output={
                    "outcome": "success",
                    "session_expires_at": session_row.expires_at.isoformat(),
                },
            )

    trace_id = getattr(request.state, "trace_id", None)
    if audit is not None:
        await _record_auth_audit(request=request, audit=audit, user_code=payload.user_code)

    if locked is not None:
        logger.info("auth.login", outcome="locked", trace_id=trace_id)
        raise locked
    if failure is not None:
        logger.info("auth.login", outcome="failure", trace_id=trace_id)
        raise failure

    assert outcome is not None  # 成功時は必ず設定される（失敗時は上の分岐で raise）
    set_session_cookie(
        response,
        outcome.signed_session_id,
        max_age_seconds=outcome.cookie_max_age_seconds,
    )
    _set_csrf_cookie(response, outcome.csrf_token)
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    logger.info("auth.login", outcome="success", trace_id=trace_id)
    return outcome.body


@router.post(
    "/logout",
    response_model=LogoutResponse,
    summary="ログアウト（セッション失効）",
    responses={403: {"description": "CSRF トークンの不一致"}},
    dependencies=[Depends(require_csrf)],
)
async def logout(
    request: Request,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> LogoutResponse:
    """自セッションを失効させ、Cookie を破棄する（物理削除しない。§5.8）。"""
    async with session_scope() as db:
        session_row = await db.scalar(
            select(Session).where(Session.session_id_hash == user.session_id_hash)
        )
        if session_row is not None:
            await revoke_session(db, session_row)
        await revoke_csrf_token(db, request.cookies.get(CSRF_COOKIE_NAME))

    await _record_auth_audit(
        request=request,
        audit=_AuthAudit(
            event_code=AUDIT_EVENT_AUTH_LOGOUT,
            actor_user_id=user.user_id,
            output={"outcome": "logout"},
        ),
        user_code=user.user_code,
    )
    _clear_auth_cookies(response)
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    logger.info("auth.logout", trace_id=getattr(request.state, "trace_id", None))
    return LogoutResponse(revoked=True)


@router.get(
    "/me",
    response_model=MeResponse,
    summary="自分の情報・ロール・権限",
    responses={401: {"description": "未ログイン・セッション失効"}},
)
async def read_me(
    response: Response, user: Annotated[CurrentUser, Depends(get_current_user)]
) -> MeResponse:
    """セッションから確定した自分自身を返す（本文の ID は使わない）。"""
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return MeResponse(
        user=_user_summary(user),
        permissions=permissions_for_role(user.role_code),
    )


@router.get(
    "/csrf-token",
    response_model=CsrfTokenResponse,
    summary="CSRF トークンの再発行（二重送信）",
    responses={401: {"description": "未ログイン・セッション失効"}},
)
async def read_csrf_token(
    response: Response, user: Annotated[CurrentUser, Depends(get_current_user)]
) -> CsrfTokenResponse:
    """新しい CSRF トークンを発行し、Cookie（非 HttpOnly）と本文の両方に返す。"""
    # 有効期限はアプリセッションの絶対時間に揃う（スライドしない。§8.3・C3）
    policy = resolve_session_policy()
    now = utc_now()
    async with session_scope() as db:
        csrf_token, expires_at = await issue_csrf_token(
            db, user_id=user.user_id, now=now, expires_at=policy.absolute_expiry(now)
        )
    _set_csrf_cookie(response, csrf_token)
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return CsrfTokenResponse(csrf_token=csrf_token, expires_at=expires_at)


def _access_logout_url(settings: Settings) -> str | None:
    """Access logout URL を作る（§8.1・§8.4。`returnTo=/login` を付ける）。

    access モードで `ACCESS_APP_ORIGIN` が設定されているときだけ返す（C3。
    local や設定無しは `None`＝フロントは従来どおり /login に寄せる）。
    """
    if settings.auth_mode != "access" or not settings.access_app_origin:
        return None
    origin = settings.access_app_origin.rstrip("/")
    return f"{origin}{CF_ACCESS_LOGOUT_PATH}?returnTo=/login"


@router.get(
    "/config",
    response_model=AuthConfigResponse,
    summary="認証方式の公開（local / access）",
)
async def read_auth_config(response: Response) -> AuthConfigResponse:
    """ログイン前から呼べる認証方式の公開設定（§8.2 表。秘密値は無し。C3 で F3 拡張）。

    `session_ttl_hours` は方針の絶対時間（local=8 / access=12。§8.3 の session_policy が正）、
    `access_logout_url` は access モード + `ACCESS_APP_ORIGIN` 設定時のみ生成（それ以外は null）。
    """
    settings = get_settings()
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    return AuthConfigResponse(
        auth_mode=settings.auth_mode,
        access_team_domain=settings.access_team_domain or None,
        session_ttl_hours=resolve_session_policy(settings).absolute_hours,
        access_logout_url=_access_logout_url(settings),
    )


@router.post(
    "/access",
    response_model=LoginResponse,
    summary="Access bootstrap（JWT 検証 → アプリセッション発行）",
    responses={
        401: {"description": "Access JWT が不正・未提供"},
        403: {"description": "ローカルモード / 未登録メール（ACCESS_USER_NOT_PROVISIONED）"},
        429: {"description": "1 分あたりの bootstrap 上限超過（RATE_LIMITED）"},
        503: {"description": "JWKS 取得不可（ACCESS_UNAVAILABLE）"},
    },
)
async def access_bootstrap(
    request: Request,
    response: Response,
    # §8.5 のアプリ側制限（10 回/分/IP。認証前のエンドポイントなので IP 基準）。
    _: Annotated[
        None, Depends(anonymous_rate_limit("auth_access", AUTH_ACCESS_RATE_LIMIT_PER_MINUTE))
    ],
) -> LoginResponse:
    """`Cf-Access-Jwt-Assertion` を検証し、メール対応付けでセッションと CSRF を発行する（§8.2）。

    監査にはメール・トークン値を載せない。対応付けできなかった失敗のみ `user_code` は `n/a` とし、
    成功時は実 user_code を残す（§8.2:299「監査には user_code のみ」）。成功時の
    応答はログインと同一形（`LoginResponse`）で、フロントはこれを bootstrap 応答として扱う。
    """
    settings = get_settings()
    if settings.auth_mode != "access":
        raise AppError(
            AUTH_MODE_ACCESS_CODE,
            "Access 認証はこのデプロイで有効ではありません。",
            status_code=403,
        )
    identity = await authenticate_access_request(request)  # 401/503 は deps 側で写す

    now = utc_now()
    outcome: _LoginOutcome | None = None
    audit: _AuthAudit | None = None

    async with session_scope() as db:
        # §8.3「期限切れセッションの掃除を bootstrap 時に実行」（C3。access のこの経路のみ。
        # `idx_sessions_expires_at`（0010）で走る。`sessions` を FK 参照するテーブルは無い）
        await purge_expired_sessions(db, now=now)
        user = await db.scalar(
            select(User).where(func.lower(User.email) == identity.email_normal)
        )
        if user is None or not user.is_active:
            # メールは PII なのでスナップショットに置かない（対応付け失敗だけを記録する）
            audit = _AuthAudit(
                event_code=AUDIT_EVENT_AUTH_LOGIN_FAILED,
                actor_user_id=None,
                output={"method": "access", "reason": "not_provisioned", "outcome": "failure"},
            )
        else:
            policy = resolve_session_policy(settings)
            # 初期の実効期限もスライドと同じ 1 式で作る（§8.3・C3。発効直後の無操作=30 分で
            # 切れる。以降の活動で deps（get_current_user）が同じ式で進め、絶対 12 時間で切る）
            session_id, session_row = await create_session(
                db,
                user_id=user.id,
                ip=request.client.host if request.client else None,
                user_agent=request.headers.get("user-agent"),
                now=now,
                expires_at=policy.effective_expiry(created_at=now, now=now),
            )
            csrf_token, _csrf_expires_at = await issue_csrf_token(
                db, user_id=user.id, now=now, expires_at=policy.absolute_expiry(now)
            )
            outcome = _LoginOutcome(
                signed_session_id=sign_session_id(session_id),
                csrf_token=csrf_token,
                body=LoginResponse(
                    user=UserSummary(
                        user_code=user.user_code,
                        display_name=user.display_name,
                        department=user.department,
                        role_code=RoleCode(user.role_code).value,
                    ),
                    csrf_token=csrf_token,
                    session_expires_at=session_row.expires_at,
                ),
                cookie_max_age_seconds=policy.remaining_cookie_seconds(
                    created_at=session_row.created_at, now=now
                ),
            )
            audit = _AuthAudit(
                event_code=AUDIT_EVENT_AUTH_LOGIN,
                actor_user_id=int(user.id),
                output={
                    "method": "access",
                    "outcome": "success",
                    "session_expires_at": session_row.expires_at.isoformat(),
                },
            )

    if audit is not None:
        # 監査には user_code のみを載せる（§8.2:299）。成功時は実 user_code、
        # 対応付け失敗（未登録）は本人特定前のため n/a のまま残す
        actor_code = outcome.body.user.user_code if outcome is not None else "n/a"
        await _record_auth_audit(request=request, audit=audit, user_code=actor_code)

    if outcome is None:
        logger.info("auth.access", outcome="not_provisioned")
        raise AppError(
            ACCESS_USER_NOT_PROVISIONED_CODE,
            "このメールアドレスはアプリに登録されていません。管理者にご確認ください。",
            status_code=403,
        )

    set_session_cookie(
        response,
        outcome.signed_session_id,
        max_age_seconds=outcome.cookie_max_age_seconds,
    )
    _set_csrf_cookie(response, outcome.csrf_token)
    response.headers["Cache-Control"] = CACHE_CONTROL_NO_STORE
    logger.info("auth.access", outcome="success", trace_id=getattr(request.state, "trace_id", None))
    return outcome.body
