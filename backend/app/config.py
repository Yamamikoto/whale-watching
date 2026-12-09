"""アプリ設定（NFR-S3 / NFR-T1 / 設計書 §2.4）。

値の集約先は「環境変数（`backend/.env`）と本モジュール」である。
**業務値（閾値・期限・金額上限）はここに書かない**。正は `system_configs` / `role_limits` /
`account_codes`（設計書 §4.14 / §4.19）であり、本モジュールは接続先・パス・実行環境のみを持つ。
"""

from __future__ import annotations

import logging
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# パスは「どこから起動しても同じ DB を指す」ように絶対パスで導出する（設計書 §2.2 / §2.4）
BACKEND_DIR: Path = Path(__file__).resolve().parents[1]
REPO_ROOT: Path = BACKEND_DIR.parent
DATA_DIR: Path = REPO_ROOT / "data"
RECEIPT_ORIGINALS_DIR: Path = DATA_DIR / "receipt_originals"
DEFAULT_DB_PATH: Path = DATA_DIR / "app.db"


class Settings(BaseSettings):
    """環境変数から読み込む設定。秘密値は値を持たず、名前だけを `.env.example` に載せる。"""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["dev", "prod", "test"] = "dev"
    database_url: str = f"sqlite+aiosqlite:///{DEFAULT_DB_PATH.as_posix()}"
    app_timezone: str = "Asia/Tokyo"
    log_level: str = "INFO"

    # Cloudflare デプロイ（デプロイ計画書 §8.3 / §14.2 Q7）。local = 自前セッション（現状の正）。
    # access は Access JWT を毎回検証し、アプリセッションは 30 分スライド / 12 時間絶対になる
    auth_mode: Literal["local", "access"] = "local"
    # 以下は `AUTH_MODE=access` のときだけ必須になる（prod で fail-fast。値は Worker Secrets）
    access_team_domain: str = ""
    access_aud: str = ""
    access_app_origin: str = ""
    # Access ユーザー対応付けファイル（Git 管理外。`backend/access_users.local.json` 配置）
    access_users_file: str = str(BACKEND_DIR / "access_users.local.json")

    # セッション方針の上書き。有効になるのは **`AUTH_MODE=access` のときだけ**（§8.3。local は
    # 無視されて常に 8 時間固定＝現状のまま。非正値も既定に寄せる。解像は session_policy が正）
    session_inactivity_minutes: int | None = None
    session_absolute_hours: int | None = None

    # 認証（M1）・LLM（M3）で使う。M0 では値を参照しない（未設定で起動できることを保証する）
    session_secret_key: str = ""
    openai_api_key: str = ""

    # LLM の接続先（設計書 §2.1 は「OpenAI 互換 API」を要求し、接続先そのものは指定していない。
    # §12.1 U-1 の「接続先を設定で選ぶ」を、本書を変更せずに満たすための実装上の受け口）。
    # ローカルの vLLM 等にも向けられる。ホスト名は文書・ログ・UI に出さない。
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    # auto: 鍵がある、または接続先が既定以外なら REAL。real / mock で明示的に固定できる（§3.2 G5）
    llm_mode: Literal["auto", "real", "mock"] = "auto"

    # デモ用ユーザーの初期パスワード（値は `backend/.env` にのみ置き、コード・文書・ログに書かない。
    # 未設定なら `app.db.seed` は users を投入しない＝M0 のシードは従来どおり動く）
    demo_user_password: str = ""

    # §6.1: 既定は Next.js からのリバースプロキシ（同一オリジン）で CORS 不要。
    # 直接結ぶ場合のみ `CORS_ORIGINS` に明示的なオリジンを設定する（ワイルドカードは不可）
    cors_origins: tuple[str, ...] = ()


# `auto` 判定の基準になる既定の接続先（Settings.llm_base_url の既定値と同じ）
DEFAULT_LLM_BASE_URL: str = "https://api.openai.com/v1"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """設定の単一インスタンスを返す（テストは `cache_clear()` で差し替える）。"""
    return Settings()


def resolve_llm_mode(settings: Settings | None = None) -> Literal["REAL", "MOCK"]:
    """LLM の実行経路を決める（設計書 §3.2 G5 / §5.5.2）。

    `LLM_MODE=auto`（既定）は「API キーがある」または「接続先が既定値以外」のとき REAL。
    どちらでもないときは MOCK（決定的フォールバックで、自動承認しない）。
    """
    current = settings if settings is not None else get_settings()
    if current.llm_mode == "mock":
        return "MOCK"
    if current.llm_mode == "real":
        return "REAL"
    if current.openai_api_key:
        return "REAL"
    if current.llm_base_url.rstrip("/") != DEFAULT_LLM_BASE_URL.rstrip("/"):
        return "REAL"
    return "MOCK"


_ephemeral_session_secret: str | None = None


def _reject_missing_secret_in_prod(settings: Settings) -> None:
    """prod で `SESSION_SECRET_KEY` が欠けていたら例外にする（M1 レビュー R-2 の fail-fast）。

    dev / test は一時鍵にフォールバックできるので、ここでは何も言わない。
    メッセージは値を書かない（秘密値をログ・応答・文書に載せない規則。§5.8 / `.agents/07`）。
    """
    if settings.app_env == "prod" and not settings.session_secret_key:
        raise RuntimeError(
            "APP_ENV=prod では SESSION_SECRET_KEY が必須です（NFR-S3 / §5.8）。"
            "開発・テストでは一時的な生成鍵にフォールバックします。"
        )


def _reject_access_mode_config(settings: Settings) -> None:
    """`AUTH_MODE=access` で接続に必要なのに欠けている設定を fail-fast する（計画書 §8.3）。

    メッセージに値は書かない（team ドメインは公開情報だが、欠け方を列挙して設定漏れを伝える）。
    """
    if settings.auth_mode != "access" or settings.app_env != "prod":
        return
    missing = [
        name
        for name, value in (
            ("ACCESS_TEAM_DOMAIN", settings.access_team_domain),
            ("ACCESS_AUD", settings.access_aud),
            ("ACCESS_APP_ORIGIN", settings.access_app_origin),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(
            f"APP_ENV=prod + AUTH_MODE=access には {', '.join(missing)} が必須です"
            "（デプロイ計画書 §8.3 / 付録 A）。"
        )


def validate_production_settings(settings: Settings | None = None) -> None:
    """起動前に確認する prod 用の設定検査（fail-fast）。dev / test では何もしない。

    `app.main.lifespan` と `get_session_secret()` の両地点から呼ぶ。
    """
    current = get_settings() if settings is None else settings
    _reject_missing_secret_in_prod(current)
    _reject_access_mode_config(current)


def get_session_secret() -> str:
    """Cookie 署名鍵を返す（設計書 §5.8: `SESSION_SECRET_KEY` で署名する）。

    `SESSION_SECRET_KEY` が未設定の**開発・テスト**では、プロセス内で 1 回だけ生成する一時鍵を使う。
    値はログにも応答にも出さない（再起動でセッションは失効する＝dev の割り切り）。
    `APP_ENV=prod` では一時鍵を作らず、その場で失敗する（M1 レビュー R-2）。
    """
    global _ephemeral_session_secret
    settings = get_settings()
    if settings.session_secret_key:
        return settings.session_secret_key
    _reject_missing_secret_in_prod(settings)
    if _ephemeral_session_secret is None:
        _ephemeral_session_secret = secrets.token_urlsafe(48)
        logging.getLogger(__name__).warning(
            "SESSION_SECRET_KEY is not set; using an ephemeral per-process key"
        )
    return _ephemeral_session_secret


def ensure_data_dirs() -> None:
    """`data/` と原本画像ディレクトリを作る（初回起動・シードの前後どちらでも安全）。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RECEIPT_ORIGINALS_DIR.mkdir(parents=True, exist_ok=True)
