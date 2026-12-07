"""監査 API の入出力スキーマ（設計書 §6.8）。

`POST /audit/verify` は `{claim_id}` または `{from_id}` を受け、連鎖の整合を返す。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class AuditVerifyRequest(BaseModel):
    """検証範囲（両方省略なら全行を検証する）。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    claim_id: int | None = Field(default=None, gt=0)
    from_id: int = Field(default=0, ge=0)


class AuditVerifyResponse(BaseModel):
    """`{valid, first_mismatch_id, checked_rows, chain_length}`（§6.8）。"""

    model_config = ConfigDict(extra="forbid")

    valid: bool
    first_mismatch_id: int | None
    checked_rows: int
    chain_length: int


# ---------------------------------------------------------------------------
# M4: §6.8 / §6.9 の監査検索・詳細・書き出し
# ---------------------------------------------------------------------------


class AuditEventItem(BaseModel):
    """監査イベント 1 行（§6.8「各行の `row_hash` 表示（コピー可能）」。§4.13 の列を公開する）。

    時系列は §7.4「監査タイムライン」にそのまま載る形（`trace_id` をコピーできる）。`llm_calls`
    の本文・トークンは別の行（§4.12）なので、ここでは id だけを返す（列分離を保ったまま出す）。
    """

    model_config = ConfigDict(extra="forbid")

    id: int
    chain_seq: int
    trace_id: str
    claim_id: int | None
    claim_no: str | None = None
    pipeline_run_id: int | None
    entity_type: str | None
    entity_id: str | None
    stage: str
    event_code: str
    actor_type: str
    actor_user_code: str | None = None
    rule_code: str | None
    model: str | None
    prompt_version: str | None
    llm_mode: str | None
    input_snapshot: dict[str, object] | None = None
    output_snapshot: dict[str, object] | None = None
    execution_time_ms: int
    prev_hash: str
    row_hash: str
    created_at: datetime


class AuditEventDetail(AuditEventItem):
    """単一イベントの詳細（§6.8「`llm_calls` 参照 ID 付き」。本文は §7.4 の別パネルが正）。"""

    llm_call_ids: list[int] = Field(default_factory=list)


class AuditEventsResponse(BaseModel):
    """`GET /api/v1/audit/events` の応答（§6.9）。ページ区切りは一覧 API と同じ形。"""

    model_config = ConfigDict(extra="forbid")

    items: list[AuditEventItem]
    next_cursor: str | None = None
    #: 実際に検索に使った UTC 境界（JST 境界変換の結果。§6.9 / NFR-T1）
    period_from: datetime
    period_to: datetime
    period_timezone: str
    limit: int
    sort: str


class AuditExportResponse(BaseModel):
    """`GET /api/v1/audit/export`（§6.8「JSON で出力（件数上限 10,000・秘密値は除外）」）。"""

    model_config = ConfigDict(extra="forbid")

    items: list[AuditEventItem]
    count: int
    max_rows: int
    #: 上限で打ち切ったか（打ち切りを黙らせないための語）
    truncated: bool
