"""アプリセッション方針の解決（デプロイ計画書 §8.3 / §14.2 Q7 改訂・案 A）。

- `AUTH_MODE=local`（dev・test・従来構成）: **現状のまま**。発行から 8 時間固定（スライドなし）。
  `SESSION_INACTIVITY_MINUTES` / `SESSION_ABSOLUTE_HOURS` の上書きは local では**効かない**
  （§8.3「いずれも `AUTH_MODE=access` のときのみ有効」。レビュー F7 の残し対応）。
- `AUTH_MODE=access`: 無操作 30 分で失効（操作のたびに期限へ動く）＋絶対 12 時間で必ず失効。
  上書きは同上の変数（未設定・非正なら定数既定の 30/12）。

**この方針を判定する箇所は本モジュール 1 箇所に集約する**（`.agents/08` の「設定値集約」）。
API 層・セッションストア・Cookie の Max-Age がすべてここを読む。

有効期限の式は 1 つ only: `expires_at = effective_expiry(created, now)`。
アクティブなリクエストのたびにこれを再計算して書き込むため、無操作タイマは動き続けるが、
発行者からの上限（`created + absolute_hours`）は超えて伸びない（§8.3）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.config import Settings, get_settings
from app.constants import (
    ACCESS_SESSION_ABSOLUTE_HOURS,
    ACCESS_SESSION_INACTIVITY_MINUTES,
    SESSION_TTL_HOURS,
)


@dataclass(frozen=True)
class SessionPolicy:
    """解像済みのセッション方針。

    - `absolute_hours`: 発行者からの絶対上限（CSRF Cookie と `csrf_tokens` の期限はここへ
      揃える。§8.3）
    - `inactivity_minutes`: 無操作で失効させる分数。None はスライドなし（local の現状動作）
    """

    absolute_hours: int
    inactivity_minutes: int | None

    @property
    def cookie_max_age_seconds(self) -> int:
        """CSRF 用 Cookie の絶対 Max-Age（§8.3「CSRF はアプリセッションの絶対時間に揃える」）。
        セッション Cookie は `remaining_cookie_seconds` を使う。
        """
        return self.absolute_hours * 3600

    @property
    def sliding_enabled(self) -> bool:
        return self.inactivity_minutes is not None

    def absolute_expiry(self, now: datetime) -> datetime:
        """発行者からの絶対失効時刻（CSRF の有効期限はここへ揃える。§8.3）。"""
        return now + timedelta(hours=self.absolute_hours)

    def effective_expiry(self, *, created_at: datetime, now: datetime) -> datetime:
        """セッションの「実効期限」。スライド時は `min(now + 無操作, created + 絶対)`、
        local（スライドなし）は `created + 絶対`（現状の 8 時間固定）。
        """
        inactivity = self.inactivity_minutes
        if inactivity is None:
            return created_at + timedelta(hours=self.absolute_hours)
        return min(
            now + timedelta(minutes=inactivity),
            created_at + timedelta(hours=self.absolute_hours),
        )

    def remaining_cookie_seconds(self, *, created_at: datetime, now: datetime) -> int:
        """セッション Cookie の `Max-Age`（動的。§9 C3「無操作時間ぶん・活動ごとにリセット」）。
        実効期限までの残り秒数。負（未来誤使用）は 0 に丸める。
        """
        remaining = self.effective_expiry(created_at=created_at, now=now) - now
        return max(0, int(remaining.total_seconds()))


def _positive_override(value: int | None, default: int) -> int:
    """設定上書きは正の値だけ尊重する（未設定・0・負は既定へフォールバック）。"""
    return value if value is not None and value > 0 else default


def resolve_session_policy(settings: Settings | None = None) -> SessionPolicy:
    """`AUTH_MODE` と上書き値から方針を決める（計画書 §8.3 の表が正）。"""
    current = settings if settings is not None else get_settings()
    if current.auth_mode == "access":
        return SessionPolicy(
            absolute_hours=_positive_override(
                current.session_absolute_hours, ACCESS_SESSION_ABSOLUTE_HOURS
            ),
            inactivity_minutes=_positive_override(
                current.session_inactivity_minutes, ACCESS_SESSION_INACTIVITY_MINUTES
            ),
        )
    # local: 現状の 8 時間固定。SESSION_* の上書きは access のときだけ有効（§8.3。F7 の残し対応）
    return SessionPolicy(absolute_hours=SESSION_TTL_HOURS, inactivity_minutes=None)
