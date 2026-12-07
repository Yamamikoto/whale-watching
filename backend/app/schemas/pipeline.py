"""パイプライン（submit・ポーリング）の入出力スキーマ（設計書 §6.0(f) / §4.11）。

- リクエストは `extra="forbid"`（§6.0(a)）。**ユーザー ID は本文に含めない**。
- 応答は `stage_progress` に `stage` と `percent` を含む（UI が 2 秒以内に追える。NFR-M1）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

#: `pipeline_runs.status`（§4.11 の 4 値）
PipelineRunStatusLiteral = Literal["QUEUED", "RUNNING", "SUCCESS", "FAILED"]


class ClaimSubmitRequest(BaseModel):
    """`POST /claims/{id}/submit` の本文（楽観ロックの `version` は任意。§6.0(d)）。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    version: int | None = Field(default=None, ge=1)


class SubmitResponse(BaseModel):
    """202 の応答（§6.0(f)）。再送時は同じ本文を 200 で返す。"""

    model_config = ConfigDict(extra="forbid")

    claim_id: int
    status: Literal["PROCESSING"]
    pipeline_run_id: int
    trace_id: str
    poll_url: str


class PipelineRunResponse(BaseModel):
    """`GET /pipeline-runs/{id}` の応答（`stage_progress` がポーリングの正）。"""

    model_config = ConfigDict(extra="forbid")

    pipeline_run_id: int
    claim_id: int
    kind: str
    status: PipelineRunStatusLiteral
    trace_id: str
    stage_progress: dict[str, Any]
    error_code: str | None = None
    deterministic_latency_ms: int | None = None
    llm_latency_ms: int | None = None
    total_latency_ms: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
