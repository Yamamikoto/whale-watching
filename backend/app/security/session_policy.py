"""アプリセッション方針の解決（デプロイ計画書 §8.3 / §14.2 Q7 改訂・案 A）。

- `AUTH_MODE=local`（dev・test・従来構成）: **現状のまま**。発行から 8 時間固定（スライドなし）。
- `AUTH_MODE=access`: 無操作 30 分で失効（操作のたびにスライド）＋絶対 12 時間で必ず失効。
  上書きは `SESSION_INACTIVITY_MINUTES` / `SESSION_ABSOLUTE_HOURS`（未設定なら定数既定 30/12）。

**この方針を判定する箇所は本モジュール 1 箇所に集約する**（`.agents/08` の「設定値集約」）。
API 層・セッションストア・Cookie の Max-Age がすべてここを読む。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings, get_settings
from app.constants import (
    ACCESS_SESSION_ABSOLUTE_HOURS,
    ACCESS_SESSION_INACTIVITY_MINUTES,
    SESSION_TTL_HOURS,
)


@dataclass(frozen=True)
class SessionPolicy:
    """解像済みのセッション方針。

    - `absolute_hours`: 発行者からの絶対上限（Cookie の Max-Age はここを使う）
    - `inactivity_minutes`: 無操作で失効させる分数。None はスライドなし（local の現状動作）
    """

    absolute_hours: int
    inactivity_minutes: int | None

    @property
    def cookie_max_age_seconds(self) -> int:
        return self.absolute_hours * 3600

    @property
    def sliding_enabled(self) -> bool:
        return self.inactivity_minutes is not None


def resolve_session_policy(settings: Settings | None = None) -> SessionPolicy:
    """`AUTH_MODE` と上書き値から方針を決める（計画書 §8.3 の表が正）。"""
    current = settings if settings is not None else get_settings()
    if current.auth_mode == "access":
        return SessionPolicy(
            absolute_hours=current.session_absolute_hours or ACCESS_SESSION_ABSOLUTE_HOURS,
            inactivity_minutes=(
                current.session_inactivity_minutes
                if current.session_inactivity_minutes is not None
                else ACCESS_SESSION_INACTIVITY_MINUTES
            ),
        )
    # local: 現状の 8 時間固定。明示上書きがあるときだけ絶対時間を変えられる（テスト・運用調整用）
    return SessionPolicy(
        absolute_hours=current.session_absolute_hours or SESSION_TTL_HOURS,
        inactivity_minutes=None,
    )
