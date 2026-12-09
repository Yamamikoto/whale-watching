"""サーバー側セッション（設計書 §5.8 / §4.19）。

- ブラウザには**ランダムな `session_id` を署名付き Cookie**（`SESSION_SECRET_KEY` の
  HMAC-SHA256）で発行する。DB には `session_id` の **SHA-256 だけ**を保存する（平文を保存しない）。
- 有効期限はモード別（デプロイ計画書 §8.3・C3。方針の判定は
  `security/session_policy.py` が只一箇所）。
  - local（dev・test）: 発行から 8 時間固定（スライドなし。`session_expires_at()` が正）。
  - access: 実効期限 = `min(now + 無操作, created + 絶対)`。アクティブなリクエストのたびに
    `slide_session_expiry()` へ動かし、絶対上限（12 時間）は超えて伸びない。
- ログアウトは `revoked_at` を立てる（物理削除しない）。ユーザー無効化時は一括失効させる。
- 期限切れ行の掃除は `purge_expired_sessions()`（§8.3: bootstrap 時に実行。
  `idx_sessions_expires_at` を使う）。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast

from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_session_secret
from app.constants import SESSION_TOKEN_BYTES, SESSION_TTL_HOURS
from app.db.models import Session, User

# 署名の区切り文字（`<raw>.<sig>`）
_SIGNATURE_SEPARATOR: Final[str] = "."


def utc_now() -> datetime:
    """UTC の naive datetime（SQLite の DATETIME は tz を落として保存・復元するため統一する）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def session_expires_at(now: datetime | None = None) -> datetime:
    """セッションの有効期限（発行時刻 + 8 時間。§5.8 の `Max-Age=8時間` と一致）。"""
    return (now or utc_now()) + timedelta(hours=SESSION_TTL_HOURS)


def hash_session_id(session_id: str) -> str:
    """`session_id` の SHA-256（hex 64 桁）。DB にはこの値だけを保存する。"""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def sign_session_id(session_id: str) -> str:
    """`session_id` に HMAC-SHA256 署名を付け、Cookie 値を組み立てる。"""
    signature = hmac.new(
        get_session_secret().encode("utf-8"), session_id.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{session_id}{_SIGNATURE_SEPARATOR}{signature}"


def unsign_session_id(cookie_value: str | None) -> str | None:
    """Cookie 値を検証して `session_id` を返す。改ざん・形式不正なら None。"""
    if not cookie_value:
        return None
    session_id, separator, signature = cookie_value.rpartition(_SIGNATURE_SEPARATOR)
    if not separator or not session_id or not signature:
        return None
    expected = hmac.new(
        get_session_secret().encode("utf-8"), session_id.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return None
    return session_id


async def create_session(
    db: AsyncSession,
    *,
    user_id: int,
    ip: str | None = None,
    user_agent: str | None = None,
    now: datetime | None = None,
    ttl_hours: int | None = None,
    expires_at: datetime | None = None,
) -> tuple[str, Session]:
    """新しいセッション行を作り、`(署名前の session_id, Session)` を返す（commit は呼び出し側）。

    `expires_at` を渡すのが access モードの正（`session_policy.effective_expiry` で算出した
    実効期限。§8.3・C3）。`ttl_hours` は後方互換の絶対時間指定で、どちらも無い場合は
    現状どおり 8 時間を使う（local のデフォルト）。
    """
    issued_at = now or utc_now()
    session_id = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
    if expires_at is None:
        expires_at = (
            session_expires_at(issued_at)
            if ttl_hours is None
            else issued_at + timedelta(hours=ttl_hours)
        )
    row = Session(
        session_id_hash=hash_session_id(session_id),
        user_id=user_id,
        ip=(ip[:45] if ip else None),
        user_agent=(user_agent[:400] if user_agent else None),
        expires_at=expires_at,
        created_at=issued_at,
    )
    db.add(row)
    await db.flush()
    return session_id, row


async def find_active_session(
    db: AsyncSession, cookie_value: str | None, *, now: datetime | None = None
) -> tuple[Session, User] | None:
    """Cookie 値から有効なセッションとユーザーを引く（失効・期限切れ・無効ユーザーは None）。"""
    session_id = unsign_session_id(cookie_value)
    if session_id is None:
        return None
    current = now or utc_now()
    result = await db.execute(
        select(Session, User)
        .join(User, User.id == Session.user_id)
        .where(Session.session_id_hash == hash_session_id(session_id))
    )
    found = result.first()
    if found is None:
        return None
    session, user = found
    if session.revoked_at is not None or session.expires_at <= current:
        return None
    if not user.is_active:
        return None
    return session, user


async def slide_session_expiry(
    db: AsyncSession, session_id_hash: str, *, new_expiry: datetime
) -> int:
    """access モードのスライド（§8.3「アクティブなリクエストで期限を延ばす」。C3）。

    呼び出し側が `session_policy.effective_expiry` で算出した**実効期限へ設定し直す**。
    無操作タイマを現在時刻ぶん進めるため、直近の期限より**短くなることもあれば伸びることもある**
    （どちらも実効値への一致であって、絶対上限 `created + 絶対時間` は式側で超えない）。
    戻り値は更新件数（同一セッションへの並行リクエストでは最終書き込みが実効になる）。
    """
    result = await db.execute(
        update(Session)
        .where(Session.session_id_hash == session_id_hash)
        .values(expires_at=new_expiry)
    )
    return int(cast(CursorResult[Any], result).rowcount or 0)


async def purge_expired_sessions(db: AsyncSession, *, now: datetime | None = None) -> int:
    """期限切れセッション行をハード削除する（§8.3「期限切れセッションの掃除」）。C3）。

    実行箇所は `/auth/access`（bootstrap）の 1 経路のみ。`idx_sessions_expires_at`（0010）で
    走査する。`sessions` を外部キーで参照するテーブルは無いため削除は安全。
    戻り値は削除件数。
    """
    result = await db.execute(delete(Session).where(Session.expires_at <= (now or utc_now())))
    return int(cast(CursorResult[Any], result).rowcount or 0)


async def revoke_session(
    db: AsyncSession, session: Session, *, now: datetime | None = None
) -> None:
    """ログアウト（`revoked_at` を立てる。物理削除しない）。"""
    if session.revoked_at is None:
        session.revoked_at = now or utc_now()
        await db.flush()


async def revoke_user_sessions(
    db: AsyncSession, user_id: int, *, now: datetime | None = None
) -> int:
    """ユーザー無効化時の一括失効。戻り値は失効させた件数。"""
    result = await db.execute(
        update(Session)
        .where(Session.user_id == user_id, Session.revoked_at.is_(None))
        .values(revoked_at=now or utc_now())
    )
    return int(cast(CursorResult[Any], result).rowcount or 0)
