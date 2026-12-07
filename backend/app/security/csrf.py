"""CSRF 二重送信（設計書 §5.8 / §4.19）。

- 書き込み API（POST / PUT / DELETE）は `X-CSRF-Token` ヘッダを必須とし、
  **非 HttpOnly の `csrf_token` Cookie とヘッダの一致**を検証する（JS メモリ保持にしない）。
- 発行したトークンは `csrf_tokens` に **SHA-256 のみ**保存し、ユーザー・有効期限に紐づける。
- 不一致・欠落・期限切れはすべて「無効」= 呼び出し側が 403 にする。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime
from typing import Any, Final, cast

from sqlalchemy import delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import CSRF_TOKEN_BYTES, SESSION_TTL_HOURS
from app.db.models import CsrfToken
from app.security.session_store import session_expires_at, utc_now

# Cookie の Max-Age はセッションと同じ 8 時間（設計書 §5.8）
CSRF_TOKEN_TTL_HOURS: Final[int] = SESSION_TTL_HOURS


def hash_csrf_token(token: str) -> str:
    """トークンの SHA-256（hex 64 桁）。DB にはこの値だけを保存する。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def issue_csrf_token(
    db: AsyncSession, *, user_id: int, now: datetime | None = None
) -> tuple[str, datetime]:
    """新しい CSRF トークンを発行し、`(生トークン, 有効期限)` を返す（commit は呼び出し側）。"""
    current = now or utc_now()
    expires_at = session_expires_at(current)
    await db.execute(delete(CsrfToken).where(CsrfToken.expires_at <= current))
    token = secrets.token_urlsafe(CSRF_TOKEN_BYTES)
    db.add(
        CsrfToken(
            token_hash=hash_csrf_token(token),
            user_id=user_id,
            expires_at=expires_at,
            created_at=current,
        )
    )
    await db.flush()
    return token, expires_at


async def validate_csrf_token(
    db: AsyncSession,
    *,
    user_id: int,
    cookie_token: str | None,
    header_token: str | None,
    now: datetime | None = None,
) -> bool:
    """Cookie とヘッダの一致、および DB 上の有効性を検証する（二重送信）。"""
    if not cookie_token or not header_token:
        return False
    if not hmac.compare_digest(cookie_token, header_token):
        return False
    current = now or utc_now()
    row = await db.scalar(
        select(CsrfToken).where(CsrfToken.token_hash == hash_csrf_token(cookie_token))
    )
    if row is None or row.user_id != user_id:
        return False
    return row.expires_at > current


async def revoke_csrf_token(db: AsyncSession, token: str | None) -> int:
    """ログアウト時にトークンを破棄する。戻り値は削除件数。"""
    if not token:
        return 0
    result = await db.execute(
        delete(CsrfToken).where(CsrfToken.token_hash == hash_csrf_token(token))
    )
    return int(cast(CursorResult[Any], result).rowcount or 0)
