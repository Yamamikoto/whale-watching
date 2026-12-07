"""ヘルスチェックの入出力スキーマ（Pydantic v2。`extra="forbid"`）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class HealthResponse(BaseModel):
    """`GET /api/v1/health` の応答。秘密値・PII を含めない。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    db: Literal["ok"]
    schema_revision: str
    app_env: Literal["dev", "prod", "test"]
    trace_id: str
