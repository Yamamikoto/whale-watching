"""レート制限（設計書 §5.8: precheck 30 回/分・一覧 240 回/分、メモリ窓）。

- **メモリの固定窓**（プロセス内）で数える。DB には残さない（`rate_limit_windows` は
  複数プロセスへ広げる場合の置き場として §4.19 に定義されているが、v2 の開発は 1 プロセス）。
- 窓・上限の値は `app.constants` に集約する。
- 上限超過は 429 `RATE_LIMITED` + `Retry-After`（§6.0(b)）。
- ログイン試行制限（5 回失敗で 15 分ロック）は `users.failed_login_count` / `locked_until` が正で、
  本モジュールではなく `app/api/v1/auth.py` が実装する（別の仕組み）。
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import Depends, Request

from app.constants import (
    LIST_RATE_LIMIT_PER_MINUTE,
    PRECHECK_RATE_LIMIT_PER_MINUTE,
    RATE_LIMIT_WINDOW_SECONDS,
)
from app.errors import AppError
from app.security.deps import CurrentUser, get_current_user


@dataclass(frozen=True)
class RateLimitDecision:
    """1 回の判定結果。`retry_after_seconds` は 429 の `Retry-After` にそのまま使う。"""

    allowed: bool
    remaining: int
    retry_after_seconds: int


class FixedWindowRateLimiter:
    """キーごとの固定窓カウンタ（テストのために時計を差し替えられる）。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._windows: dict[str, tuple[float, int]] = {}

    def check(
        self, key: str, *, limit: int, window_seconds: int = RATE_LIMIT_WINDOW_SECONDS
    ) -> RateLimitDecision:
        """`key` の窓を進め、上限内なら allowed=True を返す。"""
        now = self._clock()
        with self._lock:
            started_at, count = self._windows.get(key, (now, 0))
            if now - started_at >= window_seconds:
                started_at, count = now, 0
            count += 1
            self._windows[key] = (started_at, count)
            allowed = count <= limit
            remaining = max(limit - count, 0)
            retry_after = 0
            if not allowed:
                retry_after = max(1, math.ceil(window_seconds - (now - started_at)))
        return RateLimitDecision(
            allowed=allowed, remaining=remaining, retry_after_seconds=retry_after
        )

    def reset(self) -> None:
        """全キーの窓を破棄する（テスト・プロセス再起動相当）。"""
        with self._lock:
            self._windows.clear()

    def prune(self) -> None:
        """期限切れの窓を捨てる（キー数が増え続けないようにする）。"""
        now = self._clock()
        with self._lock:
            expired = [
                window_key
                for window_key, (started_at, _count) in self._windows.items()
                if now - started_at >= RATE_LIMIT_WINDOW_SECONDS
            ]
            for window_key in expired:
                del self._windows[window_key]


_LIMITER: Final[FixedWindowRateLimiter] = FixedWindowRateLimiter()


def get_rate_limiter() -> FixedWindowRateLimiter:
    """アプリが使う単一のリミッタ（テストは `reset()` で初期化する）。"""
    return _LIMITER


def reset_rate_limits() -> None:
    """全バケットを初期化する。"""
    _LIMITER.reset()


def rate_limit(bucket: str, limit_per_minute: int) -> Callable[..., Awaitable[None]]:
    """`bucket` ごとに「1 ユーザー 1 分あたり `limit_per_minute` 回」を強制する依存関数を作る。

    ルート側は `Depends(rate_limit("precheck", PRECHECK_RATE_LIMIT_PER_MINUTE))` の形で使う
    （`Depends(precheck_rate_limit)` の短縮版も用意している）。
    """

    async def dependency(
        user: Annotated[CurrentUser, Depends(get_current_user)],
    ) -> None:
        decision = get_rate_limiter().check(
            f"{bucket}:{user.user_id}",
            limit=limit_per_minute,
            window_seconds=RATE_LIMIT_WINDOW_SECONDS,
        )
        if not decision.allowed:
            raise AppError(
                "RATE_LIMITED",
                "試行回数が上限に達しました。時間をおいて再試行してください。",
                status_code=429,
                retryable=True,
                headers={"Retry-After": str(decision.retry_after_seconds)},
            )

    return dependency


# precheck（30 回/分）と一覧（240 回/分）。M2/M4 のルートはこれを Depends する。
precheck_rate_limit: Final[Callable[..., Awaitable[None]]] = rate_limit(
    "precheck", PRECHECK_RATE_LIMIT_PER_MINUTE
)
list_rate_limit: Final[Callable[..., Awaitable[None]]] = rate_limit(
    "list", LIST_RATE_LIMIT_PER_MINUTE
)


def anonymous_rate_limit(bucket: str, limit_per_minute: int) -> Callable[..., Awaitable[None]]:
    """認証前エンドポイント用の IP 基準レート制限（デプロイ計画書 §8.5: /auth/access 10 回/分/IP）。

    `rate_limit()` と違いセッション不要。`CF-Connecting-IP` を基準にする（§8.2 の構成どおり
    Worker 経由でしか来ないため、CF が必ず付けるヘッダを正とする。透過が無い開発時は
    `request.client` に落とす）。アプリ側制限は §8.5 の WAF（C9）と同一上限を維持する。
    """

    async def dependency(request: Request) -> None:
        client_ip = request.headers.get("cf-connecting-ip") or (
            request.client.host if request.client else "unknown"
        )
        decision = get_rate_limiter().check(
            f"{bucket}:{client_ip}",
            limit=limit_per_minute,
            window_seconds=RATE_LIMIT_WINDOW_SECONDS,
        )
        if not decision.allowed:
            raise AppError(
                "RATE_LIMITED",
                "試行回数が上限に達しました。時間をおいて再試行してください。",
                status_code=429,
                retryable=True,
                headers={"Retry-After": str(decision.retry_after_seconds)},
            )

    return dependency
