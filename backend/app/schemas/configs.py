"""閾値・期限設定 API の入出力スキーマ（設計書 §4.14 / §6.0(e / §7.4 / §6.10）。

- 変更できるのは ADMIN だけ（§6.10「経理が自分で閾値を上げる運用を認めない」）。
- `PUT` の成否に関わらず、変更は **`thresholds_audit` と `audit_logs`（CONFIG_CHANGE）の両方に
  残す**（§4.14 / §8.2 F6-08）。
- 値は §4.14 の `allowed_min` / `allowed_max` の範囲外にできない（外は 400。黙って丸めない）。
- 応答に `comment` の原文が混ざるため `Cache-Control: no-store` を付ける（§6.1。API 側で付ける）。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ThresholdConfigItem(BaseModel):
    """`system_configs` の 1 行（§4.14 の列をそのまま公開する。値の正は設定データ）。"""

    model_config = ConfigDict(extra="forbid")

    key: str
    value: str
    value_type: str
    allowed_min: str | None = None
    allowed_max: str | None = None
    description: str | None = None
    updated_at: datetime | None = None
    updated_by_user_code: str | None = None


class ThresholdHistoryItem(BaseModel):
    """`thresholds_audit` の変更履歴 1 件（§4.14 の変更ログ。§7.4 で時系列に並べる）。"""

    model_config = ConfigDict(extra="forbid")

    id: int
    config_key: str
    old_value: str | None
    new_value: str
    effective_from: datetime
    updated_by_user_code: str | None
    comment: str | None
    created_at: datetime


class ThresholdsGetResponse(BaseModel):
    """`GET /api/v1/configs/thresholds`（§6.0(e「GET は認証」）。§7.4 の現在値と変更履歴。"""

    model_config = ConfigDict(extra="forbid")

    items: list[ThresholdConfigItem]
    history: list[ThresholdHistoryItem]


class ThresholdsUpdateRequest(BaseModel):
    """`PUT /api/v1/configs/thresholds` の本文（§6.0(e「更新は監査必須」）。"""

    model_config = ConfigDict(extra="forbid")

    #: 変更する設定キーと新しい値（文字列で受ける。§4.14 の `value` と同じ型表現に寄せる）
    thresholds: dict[str, str] = Field(min_length=1)
    #: 変更理由（§7.4 の「なぜ上げたか」。監査 comment に残す。省略できる）
    comment: str | None = Field(default=None, max_length=500)


class ThresholdsUpdateResponse(BaseModel):
    """更新後の設定一覧と、追記した監査の語（§4.14 / F6-08 の両方を返す）。"""

    model_config = ConfigDict(extra="forbid")

    items: list[ThresholdConfigItem]
    updated_keys: list[str]
    audit_log_id: int
    thresholds_audit_ids: list[int]
    history: list[ThresholdHistoryItem]
