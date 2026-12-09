"""認証・セッション・CSRF の入出力スキーマ（Pydantic v2、設計書 §5.8 / §6.0(a)(b)(e)）。

- リクエストは `extra="forbid"` + `strict=True`（本文に `applicant_id` / `reviewer_id` を
  混ぜたら 400）。
- 応答は秘密値（パスワード・ハッシュ・セッショントークン）を含めない。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RoleCodeLiteral = Literal["APPLICANT", "ACCOUNTING", "ADMIN", "AUDITOR"]


class LoginRequest(BaseModel):
    """`POST /auth/login` の本文（`user_code` と `password` の 2 つだけ）。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    user_code: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=256)


class AuthConfigResponse(BaseModel):
    """`GET /auth/config` の応答（デプロイ計画書 §6.0 追記・認証方式の公開）。

    秘密値は返さない。フロントは `auth_mode` でログイン導線（Access か自前画面か）を分ける。
    """

    model_config = ConfigDict(extra="forbid")

    auth_mode: Literal["local", "access"]
    access_team_domain: str | None = None


class UserSummary(BaseModel):
    """画面に出す最小のユーザー情報（内部 `id` は出さない＝§4.0 公開 ID の方針）。"""

    model_config = ConfigDict(extra="forbid")

    user_code: str
    display_name: str
    department: str
    role_code: RoleCodeLiteral


class LoginResponse(BaseModel):
    """`POST /auth/login` の応答。`csrf_token` は Cookie と同値（二重送信のため）。"""

    model_config = ConfigDict(extra="forbid")

    user: UserSummary
    csrf_token: str
    session_expires_at: datetime


class MeResponse(BaseModel):
    """`GET /auth/me` の応答（自分・ロール・権限・氏名）。"""

    model_config = ConfigDict(extra="forbid")

    user: UserSummary
    permissions: dict[str, bool]


class CsrfTokenResponse(BaseModel):
    """`GET /auth/csrf-token` の応答。"""

    model_config = ConfigDict(extra="forbid")

    csrf_token: str
    expires_at: datetime


class LogoutResponse(BaseModel):
    """`POST /auth/logout` の応答。"""

    model_config = ConfigDict(extra="forbid")

    revoked: bool
