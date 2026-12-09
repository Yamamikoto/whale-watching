"""Cloudflare Access の JWT 検証（デプロイ計画書 §8.2 / §5.8）。

`Cf-Access-Jwt-Assertion` ヘッダの JWT を、Access の JWKS（RS256）で検証する。

- アルゴリズムは **RS256 に固定**する（HS256 混同攻撃の防御。公開鍵を秘密鍵として検証された
  トークンは通さない）。
- `aud` は `ACCESS_AUD` と一致必須。`iss` は `https://<ACCESS_TEAM_DOMAIN>` と一致を見る。
  `exp`/`nbf` は ±60 秒のスキレ込み（§14.2 Q7 改訂でアプリ側の寿命とは別に Access 寿命を検証する）。
  クレームの `type` はアプリートークンのみ接受（`type=app` 必須。§8.1 / §8.5）。
- JWKS はチーム単位で 1 時間キャッシュし、kid 不明のときだけ 1 回だけ再取得する。
- **失敗の区別を外に出さない**（401 に寄せる）ため、詳細は例外の `code` で持ち、API 側で
  `AUTH_REQUIRED` / `ACCESS_UNAVAILABLE` に写す。

ネットワーク（JWKS 取得）は httpx を使う。テストは `set_transport()` で差し替える（§8.1 規律:
テストは外へ出ない）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Final

import httpx
import jwt
import structlog

from app.config import Settings, get_settings
from app.constants import (
    CF_ACCESS_CLOCK_SKEW_SECONDS,
    CF_ACCESS_JWKS_CACHE_TTL_SECONDS,
    CF_ACCESS_JWKS_PATH,
    CF_ACCESS_JWKS_TIMEOUT_SECONDS,
)

logger = structlog.get_logger(__name__)

# API 層へ渡す内部コード（外側のエラーコードは deps / auth で決める）
CODE_INVALID: Final[str] = "invalid"
CODE_UNAVAILABLE: Final[str] = "unavailable"


class AccessJwtError(Exception):
    """検証不能。`code` は `invalid` / `unavailable` の 2 種だけ（情報漏れの粒度を固定する）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code: Final = code
        self.message: Final = message


@dataclass(frozen=True)
class AccessIdentity:
    """検証済みの Access アイデンティティ（PII はメールのみ。他はログに出さない）."""

    email: str
    sub: str
    aud: str

    @property
    def email_normal(self) -> str:
        """対応付けに使う正規化メール（デプロイ計画書 §7.4 の lowercase 規則と同じ形に寄せる）。"""
        return self.email.strip().lower()


@dataclass
class _JwksCache:
    fetched_at: float
    jwks: dict[str, dict[str, Any]]
    # 1 更新（kid 不明の再取得フラグ: 1 エンドポイントにつき 1 回だけ更新する）
    refreshed: bool = False


# チームドメイン単位のキャッシュ（単一プロセス前提。複数コンテナでは別々に温まるだけ）
_jwks_cache: dict[str, _JwksCache] = {}
_transport: httpx.AsyncBaseTransport | None = None


def set_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    """テスト用: JWKS 取得のトランスポート差し替え（None で通常経路）。"""
    global _transport
    _transport = transport
    # 別設定のテストにキャッシュを漏らさない
    _jwks_cache.clear()


def _reset_jwks_cache() -> None:
    """テスト用フック（テスト間でのキャッシュ混入を防ぐ）。"""
    _jwks_cache.clear()


def _jwk_to_key(jwk: dict[str, Any]) -> Any:
    try:
        return jwt.PyJWK(jwk).key
    except Exception as exc:  # PyJWKError を含む（型の寄せ方が不安定なため広げる）
        raise AccessJwtError(CODE_INVALID, f"JWKS の鍵が不正です: {exc!r}") from exc


async def _fetch_jwks(team_domain: str) -> dict[str, dict[str, Any]]:
    """JWKS を取得し `{kid: jwk}` に畳む（取得失敗は unavailable に寄せる）。"""
    url = f"https://{team_domain}{CF_ACCESS_JWKS_PATH}"
    try:
        async with httpx.AsyncClient(
            transport=_transport, timeout=CF_ACCESS_JWKS_TIMEOUT_SECONDS
        ) as client:
            response = await client.get(url, headers={"accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        # 通信・HTTP ステータスだけでなく、200 でも中身が非 JSON（プロキシの HTML ページ等）の
        # JSONDecodeError も含めて「鍵取得失敗」と扱う（§8.5: 鍵なしは 503 fail-closed に寄せる）
        logger.warning(
            "access_jwks.fetch_failed", team_domain=team_domain, error=type(exc).__name__
        )
        raise AccessJwtError(CODE_UNAVAILABLE, "Access の鍵取得に失敗しました") from exc
    keys = payload.get("keys") if isinstance(payload, dict) else None
    if not isinstance(keys, list):
        raise AccessJwtError(CODE_UNAVAILABLE, "Access の鍵取得に失敗しました")
    return {
        str(entry["kid"]): entry
        for entry in keys
        if isinstance(entry, dict) and "kid" in entry
    }


async def _resolve_key(team_domain: str, kid: str) -> Any:
    cache = _jwks_cache.get(team_domain)
    now = time.monotonic()
    if cache is None or (now - cache.fetched_at > CF_ACCESS_JWKS_CACHE_TTL_SECONDS):
        cache = _JwksCache(fetched_at=now, jwks=await _fetch_jwks(team_domain))
        _jwks_cache[team_domain] = cache
    key = cache.jwks.get(kid)
    if key is None and not cache.refreshed:
        # kid 不明は鍵の入れ替わりが最も多い。1 回だけ取り直す（無限リロードにしない）
        cache.refreshed = True
        cache.jwks = await _fetch_jwks(team_domain)
        key = cache.jwks.get(kid)
    if key is None:
        raise AccessJwtError(CODE_INVALID, "既知の鍵がありません")
    return _jwk_to_key(key)


async def verify_access_jwt(token: str, settings: Settings | None = None) -> AccessIdentity:
    """JWT を検証し `AccessIdentity` を返す（失敗は `AccessJwtError`）。

    Cloudflare の claims: `sub` / `aud` / `email` / `iss`（チーム URL）。
    """
    current = settings if settings is not None else get_settings()
    if not current.access_team_domain:
        raise AccessJwtError(CODE_UNAVAILABLE, "Access 設定が未完成です")
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise AccessJwtError(CODE_INVALID, "JWT が不正です") from exc
    if header.get("alg") != "RS256" or header.get("typ") != "JWT":
        # RS256 固定（HS256 混同攻撃の防御）＋ typ 確認（計画書 §5.8 拡張）
        raise AccessJwtError(CODE_INVALID, "アルゴリズムまたは typ が不正です")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise AccessJwtError(CODE_INVALID, "kid が欠けています")
    try:
        key = await _resolve_key(current.access_team_domain, kid)
        claims: dict[str, Any] = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=current.access_aud,
            issuer=f"https://{current.access_team_domain}",
            leeway=CF_ACCESS_CLOCK_SKEW_SECONDS,
            # §8.5 は exp / nbf / aud を必須とする（nbf 無しトークンは通さない）
            options={"require": ["exp", "aud", "nbf"]},
        )
    except AccessJwtError:
        raise
    except jwt.PyJWTError as exc:
        # 期限切れ・aud 不一致・署名破損はまとめて invalid（外へ詳細を出さない）
        logger.info("access_jwt.rejected", reason=type(exc).__name__)
        raise AccessJwtError(CODE_INVALID, "Access の認証検証に失敗しました") from exc

    if claims.get("type") != "app":
        # §8.1 / §8.5: アプリートークン（`type=app`）のみ採用する。別種値・欠落も invalid に寄せる
        logger.info("access_jwt.rejected", reason="type_claim_mismatch")
        raise AccessJwtError(CODE_INVALID, "アプリートークンではありません")

    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email:
        raise AccessJwtError(CODE_INVALID, "メールが取得できません")
    return AccessIdentity(
        email=email,
        sub=str(claims.get("sub") or ""),
        aud=str(claims.get("aud") or ""),
    )
