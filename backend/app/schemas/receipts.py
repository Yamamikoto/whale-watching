"""`POST /api/v1/receipts` の応答スキーマ（設計書 §6.2）。

返すのは §6.2 に載った 5 つだけ（`receipt_file_id` / `sha256` / `quality_status` /
`quality_detail` / `detected_fields`）。`detected_fields` に **`raw_ocr_text` は含めない**
（§5.1・§6.2 の必須事項。マスク済みテキストと、モック OCR である旨のメタだけを出す）。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.constants import OcrSource


class DetectedFields(BaseModel):
    """モック OCR の検出結果（§6.2 の「モック OCR・マスク済み」。生 OCR を含まない）。"""

    model_config = ConfigDict(extra="forbid")

    masked_ocr_text: str
    #: 抽出できた項目（会社名はマスタ語なのでマスクされない。§5.1 の表）
    vendor_name: str | None = None
    receipt_date: date | None = None
    amount_excl_tax: int | None = None
    tax_amount: int | None = None
    amount_incl_tax: int | None = None
    tax_rate: int | None = None
    invoice_t_number: str | None = None
    #: 実 OCR ではない旨のメタ（§5.1 手順 3。`llm_mode` とは無系統な別領域であることを示す）
    ocr_source: OcrSource
    ocr_version: str
    ocr_confidence: float
    #: どのトークンがどれだけ適用されたか（件数のみ。氏名・値は載せない）
    masking_applied: dict[str, int] = Field(default_factory=dict)


class ReceiptUploadResponse(BaseModel):
    """§6.2 の 201 / 200（同一 SHA-256 の既存を返す）の本文。

    `detected_fields` は、他のユーザーが既に持つ原本を返す 200 のときだけ **省略する**
    （§6.0(b) の「PII を返さない」。その場合も `quality_status` は返す）。
    """

    model_config = ConfigDict(extra="forbid")

    receipt_file_id: int
    sha256: str
    quality_status: str
    quality_detail: dict[str, Any]
    detected_fields: DetectedFields | None = None
