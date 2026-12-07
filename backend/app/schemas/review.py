"""経理 HITL レビュー API の入出力スキーマ（設計書 §6.6）。

- `reviewer_id` は本文から削除済み（セッションで解決し、職務分掌で判定する。§6.0(a ADR-01）。
- 要求する本文は `action` / `comment` / `version` と Header の `Idempotency-Key`（§6.6）。
  `RETURN`（差戻し）と `REJECT`（却下）は comment 必須だが、Pydantic では必須にしない
  （入力不足は §6.0(b に従い 422 で返すため。400 は Pydantic の形式エラーだけにあてる）。
- 応答には判定差分（before → after）を载せる（UI は §7.3 のアクションバーからそれを見る）。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.claims import REVIEW_ACTION_LITERAL


class ReviewRequest(BaseModel):
    """`POST /api/v1/claims/{id}/review` の本文（§6.6 の Request と同じ形）。"""

    model_config = ConfigDict(extra="forbid")

    action: REVIEW_ACTION_LITERAL
    #: AI 推奨科目を適用する場合だけ渡す（§6.6 の表の `override_account_code`。任意）
    override_account_code: str | None = Field(default=None, min_length=1, max_length=20)
    #: RETURN / REJECT では必須にする（判定は API 側で行う。上の説明を参照）
    comment: str | None = Field(default=None, min_length=1, max_length=2000)
    version: int = Field(strict=True, ge=1)


class ReviewDecisionDiff(BaseModel):
    """判定差分（§6.6「`audit_logs` に判定差分を書く」の応答形）。"""

    model_config = ConfigDict(extra="forbid")

    from_status: str
    to_status: str
    #: AI 判定（`triage_tier`）は書き換えないため、同じ値であることが確認できる形にする
    from_triage_tier: str | None
    to_triage_tier: str | None
    from_account_code: str | None
    to_account_code: str | None


class ReviewResponse(BaseModel):
    """レビュー実行の結果（§6.6。再送時は同じ本文を 200 で返す。§6.0(a）。"""

    model_config = ConfigDict(extra="forbid")

    claim_id: int
    action: REVIEW_ACTION_LITERAL
    status: str
    triage_tier: str | None
    version: int
    comment: str | None
    decision_diff: ReviewDecisionDiff
    decided_at: datetime | None
    #: 追記した `audit_logs` の行 ID（UI は論拠パネルとしてここを辿れる。§6.6）
    audit_log_id: int
