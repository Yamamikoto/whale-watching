"""セッション Cookie の設定（デプロイ計画書 §8.5。属性はここに只一箇所で書く）。

発行時（`api/v1/auth.py`）も、アクティブ時リクエストでの再設定（`security/deps.py` の
スライド。C3）も、**同じ属性・同じ関数**を通す（属性の二重定義を作らない＝§8.5 の
`Secure / HttpOnly / SameSite=Strict` と設計書 §5.8 の `Path=/` の一致を保証する）。
`Max-Age` だけ方針側（`session_policy.remaining_cookie_seconds`）が渡す動的値とする。
"""

from __future__ import annotations

from fastapi import Response

from app.config import get_settings
from app.constants import SESSION_COOKIE_NAME, SESSION_COOKIE_PATH


def set_session_cookie(response: Response, signed_session_id: str, *, max_age_seconds: int) -> None:
    """`HttpOnly / SameSite=Strict / Path=/`（+prod は `Secure`）で設定する。
    値・署名済み文字列をログに出さない（既存 §5.8 の規則のまま）。
    """
    response.set_cookie(
        SESSION_COOKIE_NAME,
        signed_session_id,
        max_age=max_age_seconds,
        httponly=True,
        samesite="strict",
        path=SESSION_COOKIE_PATH,
        secure=get_settings().app_env == "prod",
    )
