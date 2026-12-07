"""`POST /api/v1/claims/precheck` の入出力スキーマ（設計書 §6.3）。

- リクエストは `extra="forbid"`（§6.0(a) の「余分な語を黙って無視しない」）。**ユーザー ID は
  本文に含めない**（セッションから確定させる。§8.2 A1-05 と同じ方針）。
- 応答は業務上の不備を **200 + `is_valid: false`** で返す（422・409 にしない。§6.3）。
- `derived` は計算過程そのもの（期限残日・1 人単価・期待税額）。生 OCR・PII・秘密値は載せない。
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.constants import InvoiceStatusNote, ItemKind


class PreCheckAttendees(BaseModel):
    """同席者（§6.3 の `attendees`。未入力を 0 として扱わないため `None` を許す）。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    internal: int | None = Field(default=None, strict=True, ge=0, le=999)
    external: int | None = Field(default=None, strict=True, ge=0, le=999)
    external_companies: list[str] = Field(default_factory=list, max_length=50)


class PreCheckItem(BaseModel):
    """`receipt_items` の 1 明細（§4.3 の列のうち、申請前に入力があるものだけ）。"""

    model_config = ConfigDict(extra="forbid")

    item_kind: ItemKind
    vendor_name: str = Field(min_length=1, max_length=200)
    receipt_date: date | None = None
    amount_excl_tax: int = Field(strict=True, ge=0)
    tax_amount: int = Field(strict=True, ge=0)
    amount_incl_tax: int = Field(strict=True, ge=0)
    tax_rate: Literal[8, 10]
    invoice_t_number: str | None = Field(default=None, max_length=14)
    is_transitional_80: bool = False
    # 宿泊の判定に必要な内訳（§5.3(1）。未入力のまま提出するケースをルール側で拾う
    stay_start_date: date | None = None
    nights: int | None = Field(default=None, strict=True, ge=0, le=365)
    meal_breakfast_amount: int | None = Field(default=None, strict=True, ge=0)
    # 電帳法（モック）の照合結果は、申請前の依頼では未入力でもよい（§4.3 の NULL と同じ）
    is_invoice_valid: bool | None = None
    invoice_status_note: InvoiceStatusNote | None = None
    #: アップロードした原本（§4.4）を指す ID。未添付なら R-1 が「原本なし」として止める
    receipt_file_id: int | None = Field(default=None, strict=True, gt=0)


class PreCheckRequest(BaseModel):
    """§6.3 の Request の本文（ユーザー ID を含まない）。"""

    model_config = ConfigDict(extra="forbid")

    selected_account_code: str = Field(min_length=1, max_length=20)
    claim_date: date | None = None
    attendees: PreCheckAttendees = Field(default_factory=PreCheckAttendees)
    purpose_text: str = Field(default="", max_length=2000)
    receipt_items: list[PreCheckItem] = Field(min_length=1, max_length=20)
    pre_approval_no: str | None = Field(default=None, max_length=32)


class PreCheckFinding(BaseModel):
    """§6.3 の `blocking` / `warnings` の 1 件（キーは応答例と同じ 5 つだけを使う）。"""

    model_config = ConfigDict(extra="forbid")

    error_code: str
    field: str
    group: str
    message: str
    suggested_action: str


class PreCheckDerived(BaseModel):
    """§6.3 の `derived`（計算過程をそのまま返す。判定に使った値そのもの）。"""

    model_config = ConfigDict(extra="forbid")

    expiry_days_left: int | None = None
    per_person_amount: int | None = None
    expected_tax_amount: int | None = None


class PreCheckResponse(BaseModel):
    """§6.3 の Response（**business 上の不備でも 200 のまま `is_valid=false`**）。"""

    model_config = ConfigDict(extra="forbid")

    is_valid: bool
    blocking: list[PreCheckFinding] = Field(default_factory=list)
    warnings: list[PreCheckFinding] = Field(default_factory=list)
    derived: PreCheckDerived
    rule_engine_version: str
    latency_ms: int
