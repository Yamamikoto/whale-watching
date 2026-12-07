"""伝票 API の入出力スキーマ（設計書 §6.4 / §6.5 / §6.7 / §4.2）。

- リクエストは `extra="forbid"`（§6.0(a の「余分な語を黙って無視しない」）。**ユーザー ID は
  本文に含めない**（セッションから確定させる。§6.0(a ADR-01）。
- `PUT` では `status`・`triage_tier`・`total_amount` を編集不可フィールドとする（§6.4）。
  本文に含まれていれば **400** になる（`extra="forbid"` がそのまま 400 を作る。§6.0(b）。
- 一覧・詳細の応答には個人名・監査結果が載るため `Cache-Control` を付ける（§6.1。API 側で付ける）。
- 生 OCR（`raw_ocr_text`）は持たない（ADR-03。`masked_ocr_text` だけを返す）。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.constants import InvoiceStatusNote, ItemKind

REVIEW_ACTION_LITERAL = Literal["APPROVE", "RETURN", "REJECT"]


class ClaimAttendees(BaseModel):
    """同席者入力（§4.2 の `attendees_json` に入る語。§6.3 の `attendees` と同じ形に寄せる）。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    internal: int | None = Field(default=None, strict=True, ge=0, le=999)
    external: int | None = Field(default=None, strict=True, ge=0, le=999)
    external_companies: list[str] = Field(default_factory=list, max_length=50)
    #: 同席者名（辞書照合のため原文を受け取り、保存するときはマスクして載せる。§4.2）
    attendee_names: list[str] = Field(default_factory=list, max_length=50)


class ClaimItemInput(BaseModel):
    """申請する 1 明細（§4.3 の列のうち、申請時に入力があるものだけ。§6.3 と同じ形）。"""

    model_config = ConfigDict(extra="forbid")

    item_kind: ItemKind
    vendor_name: str = Field(min_length=1, max_length=200)
    #: `receipt_items.receipt_date` は NOT NULL（§4.3）。作成時は発行日を必須とする
    receipt_date: date
    amount_excl_tax: int = Field(strict=True, ge=0)
    tax_amount: int = Field(strict=True, ge=0)
    amount_incl_tax: int = Field(strict=True, ge=0)
    tax_rate: Literal[8, 10]
    invoice_t_number: str | None = Field(default=None, max_length=14)
    is_transitional_80: bool = False
    stay_start_date: date | None = None
    nights: int | None = Field(default=None, strict=True, ge=0, le=365)
    meal_breakfast_amount: int | None = Field(default=None, strict=True, ge=0)
    is_invoice_valid: bool | None = None
    invoice_status_note: InvoiceStatusNote | None = None
    #: アップロードした原本（§4.4）を指す ID。R-1 は未添付を「原本なし」として止める
    receipt_file_id: int | None = Field(default=None, strict=True, gt=0)


class ClaimCreateRequest(BaseModel):
    """`POST /api/v1/claims` の本文（§6.4）。申請者は本文に含めない（§6.0(a）。

    `total_amount` は申請値として受け取り、**サーバーは明細から再計算した値を正しい値として
    保存する**（§6.4「total_amount はサーバーが決める」。不一致は 422 で返す）。
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    purpose_text: str = Field(min_length=1, max_length=2000)
    selected_account_code: str = Field(min_length=1, max_length=20)
    attendees: ClaimAttendees = Field(default_factory=ClaimAttendees)
    receipt_items: list[ClaimItemInput] = Field(min_length=1, max_length=20)
    total_amount: int = Field(strict=True, ge=0)


class ClaimUpdateRequest(BaseModel):
    """`PUT /api/v1/claims/{id}` の本文（DRAFT のみ。§6.4）。`version` は必須（§6.0(d）。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    purpose_text: str = Field(min_length=1, max_length=2000)
    selected_account_code: str = Field(min_length=1, max_length=20)
    attendees: ClaimAttendees = Field(default_factory=ClaimAttendees)
    receipt_items: list[ClaimItemInput] = Field(min_length=1, max_length=20)
    version: int = Field(strict=True, ge=1)


class ClaimCancelRequest(BaseModel):
    """`POST /api/v1/claims/{id}/cancel` の本文（§3.3 #7 は理由必須。B2-09 は 422 を要求）。"""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)
    version: int = Field(strict=True, ge=1)


class ClaimReprocessRequest(BaseModel):
    """`POST /api/v1/claims/{id}/reprocess` の本文（§3.3 #12 は comment 必須）。"""

    model_config = ConfigDict(extra="forbid")

    comment: str | None = Field(default=None, max_length=2000)
    version: int = Field(strict=True, ge=1)


class ClaimItemOut(BaseModel):
    """明細の応答（§4.3。`raw_ocr_text` は持たない。ADR-03）。"""

    model_config = ConfigDict(extra="forbid")

    id: int
    receipt_file_id: int | None
    item_kind: str
    vendor_name: str
    receipt_date: date
    stay_start_date: date | None
    nights: int | None
    meal_breakfast_amount: int | None
    amount_excl_tax: int
    tax_amount: int
    amount_incl_tax: int
    tax_rate: int
    invoice_t_number: str | None
    is_invoice_valid: bool | None
    is_transitional_80: bool
    invoice_status_note: str | None
    masked_ocr_text: str
    ocr_confidence: float | None


class ReceiptFileMeta(BaseModel):
    """原本のプロパティ（§4.4。§7.5 の「原本表示不可」の判定に使う品質結果も載せる）。"""

    model_config = ConfigDict(extra="forbid")

    id: int
    sha256: str
    mime_type: str
    byte_size: int
    image_width: int | None
    image_height: int | None
    quality_status: str
    quality_detail: dict[str, Any] | None
    ocr_source: str
    uploaded_at: datetime


class ClaimSummaryCounts(BaseModel):
    """一覧に 1 つだけ付ける集計（§6.0(c）。`needs_human` は Yellow + Red + 人手差戻し。"""

    model_config = ConfigDict(extra="forbid")

    green: int
    yellow: int
    red: int
    returned: int
    approved: int
    needs_human: int


class ClaimChainNode(BaseModel):
    """チェーン表示用の親・子ノジ（§7.5 で番号付きリストとして出す最小の情報）。"""

    model_config = ConfigDict(extra="forbid")

    id: int
    claim_no: str
    resubmit_seq: int
    status: str
    created_at: datetime


class ClaimTimelineEntry(BaseModel):
    """監査タイムラインの 1 行（§7.5「Stage × 人間操作」。追記専用の語だけを出す）。"""

    model_config = ConfigDict(extra="forbid")

    id: int
    chain_seq: int
    trace_id: str
    stage: str
    event_code: str
    actor_type: str
    actor_user_code: str | None
    rule_code: str | None
    model: str | None
    prompt_version: str | None
    llm_mode: str | None
    execution_time_ms: int
    output_snapshot: dict[str, Any] | None
    row_hash: str
    created_at: datetime


class ClaimListItem(BaseModel):
    """一覧の 1 行（§6.0(c の「伝票番号・申請者・金額・AI スコア」。目的はマスク値だけ）。"""

    model_config = ConfigDict(extra="forbid")

    id: int
    claim_no: str
    title: str
    applicant_user_code: str
    applicant_display_name: str
    department: str
    status: str
    triage_tier: str | None
    confidence_score: float | None
    total_amount: int
    selected_account_code: str
    resubmit_seq: int
    parent_claim_id: int | None
    submitted_at: datetime | None
    decided_at: datetime | None
    created_at: datetime


class ClaimDetail(BaseModel):
    """`GET /claims/{id}`・作成/編集/再提出の応答（§6.7 の権限スコープで見た範囲だけを出す）。

    captain 決定（§12 記録）により **生の `purpose_text` は返さない**。§4.2「マスク後を正」、
    §5.1 の層 1、AGENTS ルール 7 による。返すのは `purpose_masked_text` のみで、氏名・連絡先・
    社名はマスク後の値だけが届く。編集画面もクライアント側が持つ入力を正とし、生は再表示しない。
    """

    model_config = ConfigDict(extra="forbid")

    id: int
    claim_no: str
    title: str
    applicant_user_code: str
    applicant_display_name: str
    department: str
    status: str
    status_detail: str | None
    triage_tier: str | None
    confidence_score: float | None
    total_amount: int
    selected_account_code: str
    recommended_account_code: str | None
    account_matched: bool | None
    purpose_masked_text: str
    attendees_json: dict[str, Any]
    ai_reasoning_summary: str | None
    return_guidance_text: str | None
    resubmit_seq: int
    parent_claim_id: int | None
    version: int
    submitted_at: datetime | None
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime
    items: list[ClaimItemOut] = Field(default_factory=list)
    receipt_files: list[ReceiptFileMeta] = Field(default_factory=list)
    timeline: list[ClaimTimelineEntry] = Field(default_factory=list)
    parent: ClaimChainNode | None = None
    children: list[ClaimChainNode] = Field(default_factory=list)


class ClaimListResponse(BaseModel):
    """一覧応答（§6.0(c）。`offset` は使わず `next_cursor` のみを返す。集計は 1 つだけ。"""

    model_config = ConfigDict(extra="forbid")

    items: list[ClaimListItem]
    next_cursor: str | None = None
    summary: ClaimSummaryCounts
    limit: int
    sort: str


class ClaimResubmitResponse(BaseModel):
    """§6.5 の 201 本文 `{ new_claim_id, parent_claim_id, resubmit_seq, inherited: [...] }`。"""

    model_config = ConfigDict(extra="forbid")

    new_claim_id: int
    parent_claim_id: int
    resubmit_seq: int
    inherited: list[str]
