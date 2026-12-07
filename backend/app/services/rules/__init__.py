"""Stage 2 の共有型と数値ヘルパ（設計書 §5.2 / §5.3）。

`rules/` 配下のグループモジュール（group1_image〜group6_einvoice）は**純粋関数**
（副作用・DB 参照を持たない）でなければならない。評価に使う値はすべてこのモジュールの
dataclass に入れて受け渡し、組み立て（DB 参照）は `app/services/stage2_rules.py` だけが
行う（§5.2「`group*.py` は副作用・DB 参照を持たず、`stage2_rules.py` が評価コンテキストを
組み立てて渡す」）。

**判定式の数値は `app.constants` / `system_configs` / `role_limits` / `account_codes` からのみ**
読む（§5.2「実装上の必須事項」・D4-19）。本ディレクトリ配下に数値リテラルを書かないことは
`tests/unit/test_stage2_rules_group4.py`（D4-19）と `tests/unit/test_stage2_feedback.py`
の静的検査で固定する。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Final

from app.constants import (
    PERCENT_BASE,
    TRANSITIONAL_80_DEDUCT_RATIO,
    PreApprovalStatus,
)

# precheck / submit の場で共有する「どの項目を指しているか」の JSON パス（§6.3 の `field`）
FIELD_PURPOSE_TEXT: Final[str] = "purpose_text"
FIELD_SELECTED_ACCOUNT_CODE: Final[str] = "selected_account_code"
FIELD_TOTAL_AMOUNT: Final[str] = "total_amount"
FIELD_ATTENDEES_INTERNAL: Final[str] = "attendees.internal"
FIELD_ATTENDEES_EXTERNAL: Final[str] = "attendees.external"
FIELD_ATTENDEES_COMPANIES: Final[str] = "attendees.external_companies"
FIELD_PRE_APPROVAL_NO: Final[str] = "pre_approval_no"
#: 明細一覧そのものを指す（1 人あたり単価・予算枠のように「どの 1 項目か」が決まらない不備）
FIELD_RECEIPT_ITEMS: Final[str] = "receipt_items"

# 明細項目を指す接尾辞（`receipt_items[i].x`。§4.3 の列名を使う）
ITEM_FIELD_RECEIPT_FILE_ID: Final[str] = "receipt_file_id"
ITEM_FIELD_RECEIPT_DATE: Final[str] = "receipt_date"
ITEM_FIELD_ITEM_KIND: Final[str] = "item_kind"
ITEM_FIELD_VENDOR_NAME: Final[str] = "vendor_name"
ITEM_FIELD_AMOUNT_EXCL_TAX: Final[str] = "amount_excl_tax"
ITEM_FIELD_TAX_AMOUNT: Final[str] = "tax_amount"
ITEM_FIELD_AMOUNT_INCL_TAX: Final[str] = "amount_incl_tax"
ITEM_FIELD_TAX_RATE: Final[str] = "tax_rate"
ITEM_FIELD_NIGHTS: Final[str] = "nights"
ITEM_FIELD_STAY_START_DATE: Final[str] = "stay_start_date"
ITEM_FIELD_MEAL_BREAKFAST_AMOUNT: Final[str] = "meal_breakfast_amount"
ITEM_FIELD_INVOICE_T_NUMBER: Final[str] = "invoice_t_number"
ITEM_FIELD_IS_INVOICE_VALID: Final[str] = "is_invoice_valid"
ITEM_FIELD_IS_TRANSITIONAL_80: Final[str] = "is_transitional_80"


class RuleLevel(StrEnum):
    """判定レベル（設計書 §5.2 の「レベル意味」）。"""

    BLOCK = "BLOCK"
    WARN = "WARN"
    INFO = "INFO"


class RuleGroup(StrEnum):
    """ルール群（設計書 §5.2 の表。評価順はこの R-1 → R-6 の順である。§5.2 の冒頭 note）。"""

    R1_IMAGE = "R-1"
    R2_PURPOSE = "R-2"
    R3_ATTENDEES = "R-3"
    R4_NUMERIC = "R-4"
    R5_POLICY = "R-5"
    R6_EINVOICE = "R-6"


class RuleCode(StrEnum):
    """エラーコード（設計書 §5.2 の表の `code` と同一。§12 で語を増やさない）。"""

    # R-1 画像・OCR 不備
    IMAGE_MISSING = "ERR_IMAGE_MISSING"
    IMAGE_LOW_RESOLUTION = "ERR_IMAGE_LOW_RESOLUTION"
    IMAGE_BLUR = "ERR_IMAGE_BLUR"
    IMAGE_CROP_EDGE = "ERR_IMAGE_CROP_EDGE"
    OCR_FIELD_EXTRACT = "ERR_OCR_FIELD_EXTRACT"
    RECEIPT_FILE_UNREADABLE = "ERR_RECEIPT_FILE_UNREADABLE"
    # R-2 使途・目的の欠落
    PURPOSE_EMPTY = "ERR_PURPOSE_EMPTY"
    PURPOSE_TOO_SHORT = "ERR_PURPOSE_TOO_SHORT"
    PURPOSE_NO_SPECIFIC_TERM = "ERR_PURPOSE_NO_SPECIFIC_TERM"
    # R-3 同席者・取引先
    ATTENDEE_COUNT_MISSING = "ERR_ATTENDEE_COUNT_MISSING"
    MISSING_CLIENT_INFO = "ERR_MISSING_CLIENT_INFO"
    ATTENDEE_NAMES_REQUIRED = "ERR_ATTENDEE_NAMES_REQUIRED"
    EXTERNAL_RATIO_UNKNOWN = "ERR_EXTERNAL_RATIO_UNKNOWN"
    # R-4 数値整合
    TAX_CALC_MISMATCH = "ERR_TAX_CALC_MISMATCH"
    TAX_RATE_MISMATCH = "ERR_TAX_RATE_MISMATCH"
    TAX_AMOUNT_FLOOR_MISMATCH = "ERR_TAX_AMOUNT_FLOOR_MISMATCH"
    RECEIPT_EXPIRED = "ERR_RECEIPT_EXPIRED"
    CLAIM_TOTAL_MISMATCH = "ERR_CLAIM_TOTAL_MISMATCH"
    DUPLICATE_RECEIPT = "ERR_DUPLICATE_RECEIPT"
    DUPLICATE_SUSPECT = "ERR_DUPLICATE_SUSPECT"
    # R-5 規程上限・事前申請・予算枠
    HOTEL_LIMIT_EXCEEDED = "ERR_HOTEL_LIMIT_EXCEEDED"
    HOTEL_ITEMIZATION_REQUIRED = "ERR_HOTEL_ITEMIZATION_REQUIRED"
    HOTEL_BREAKFAST_UNCLASSIFIED = "ERR_HOTEL_BREAKFAST_UNCLASSIFIED"
    ENTERTAIN_PER_PERSON_EXCEEDED = "ERR_ENTERTAIN_PER_PERSON_EXCEEDED"
    PRE_APPROVAL_REQUIRED = "ERR_PRE_APPROVAL_REQUIRED"
    PRE_APPROVAL_EXPIRED = "ERR_PRE_APPROVAL_EXPIRED"
    PRE_APPROVAL_AMOUNT_EXCEEDED = "ERR_PRE_APPROVAL_AMOUNT_EXCEEDED"
    BUDGET_QUOTA_EXCEEDED = "ERR_BUDGET_QUOTA_EXCEEDED"
    # R-6 電帳法要件チェック（模し）
    INVOICE_T_INVALID = "ERR_INVOICE_T_INVALID"
    INVOICE_T_MISSING_FOR_TAX_CREDIT = "ERR_INVOICE_T_MISSING_FOR_TAX_CREDIT"
    TRANSITIONAL_80_MISUSE = "ERR_TRANSITIONAL_80_MISUSE"
    ORIGINAL_IMAGE_REQUIRED = "ERR_ORIGINAL_IMAGE_REQUIRED"
    RECEIPT_DATE_MISSING = "ERR_RECEIPT_DATE_MISSING"
    INVOICE_STATUS_UNVERIFIED = "ERR_INVOICE_STATUS_UNVERIFIED"
    TIMESTAMP_REQUIRED = "ERR_TIMESTAMP_REQUIRED"


# ルール発動を監査ログへ残すときの event_code（設計書 §5.2 の末尾 note・§4.13 の `event_code`）
AUDIT_EVENT_CODE_BY_LEVEL: Final[Mapping[RuleLevel, str]] = {
    RuleLevel.BLOCK: "RULE_BLOCK",
    RuleLevel.WARN: "RULE_WARN",
    RuleLevel.INFO: "RULE_INFO",
}


def item_field(index: int, name: str) -> str:
    """明細項目を指す JSON パス `receipt_items[i].<name>` を作る（§6.3 の `field` 形式）。"""
    return f"receipt_items[{index}].{name}"


@dataclass(frozen=True)
class RuleResult:
    """ルール 1 件の判定結果。`message` / 提案アクションは `stage2_feedback.py` が対応させる。"""

    error_code: RuleCode
    level: RuleLevel
    group: RuleGroup
    field: str
    #: 派生値（UI に添える数値。PII・生 OCR・秘密値は入れない）
    details: Mapping[str, object] = dataclasses.field(default_factory=dict)

    def audit_event_code(self) -> str:
        """`audit_logs.event_code` に書く値（RULE_BLOCK / RULE_WARN。§5.2 の末尾 note）。"""
        return AUDIT_EVENT_CODE_BY_LEVEL[self.level]

    def audit_rule_code(self) -> str:
        """`audit_logs.rule_code` に書く値（どのルールで止まったかを人間が特定できる。§5.2）。"""
        return self.error_code.value


@dataclass(frozen=True)
class ReceiptFileState:
    """`receipt_files` の評価に必要な部分（§4.4）。DB 参照は `stage2_rules.py` のみが行う。"""

    receipt_file_id: int
    sha256: str
    quality_status: str
    image_width: int | None = None
    image_height: int | None = None
    blur_score: float | None = None
    crop_edge_flag: bool | None = None
    mime_type: str = ""
    #: PDF のテキスト検知結果（§5.1 の `quality_detail` の語から読む。C3-07 の判定に使う）
    pdf_text_present: bool | None = None
    #: 電帳法のタイムスタンプ証跡の有無（§5.2 R-6 `ERR_TIMESTAMP_REQUIRED`）。v2 は付けない。
    timestamp_evidence_present: bool = False


@dataclass(frozen=True)
class RuleItem:
    """`receipt_items` 1 明細の評価入力（§4.3 の列を、判定に必要な形での値で渡す）。"""

    index: int
    item_kind: str
    vendor_name: str
    amount_excl_tax: int
    tax_amount: int
    amount_incl_tax: int
    tax_rate: int
    receipt_date: date | None = None
    stay_start_date: date | None = None
    nights: int | None = None
    meal_breakfast_amount: int | None = None
    invoice_t_number: str | None = None
    is_invoice_valid: bool | None = None
    is_transitional_80: bool = False
    invoice_status_note: str | None = None
    receipt_file_id: int | None = None
    #: 80% 経過措置の控除額の入力（§5.3(4)）。v2 の API 欄には無いため常に None。
    #: 入力が無い場合は派生値（`expected_deductible_amount`）を返す側で扱う。
    deductible_amount: int | None = None


@dataclass(frozen=True)
class RuleAttendees:
    """同席者情報（§6.3 の `attendees`。人数が未入力＝None の場合を区別する）。"""

    internal: int | None = None
    external: int | None = None
    external_companies: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleAccount:
    """`account_codes` の評価に必要な部分（§4.6）。人あたり基準額は `person_limit_amount` が正。"""

    code: str
    category: str
    requires_pre_approval: bool
    default_tax_rate: int | None = None
    person_limit_amount: int | None = None


@dataclass(frozen=True)
class RulePreApproval:
    """`pre_approvals` の突合に必要な部分（§4.5。有効期間・金額・取引先の 3 点突合）。"""

    pre_approval_no: str
    kind: str
    valid_from: date
    valid_to: date
    status: str
    allowed_amount: int | None = None
    expected_vendor: str | None = None


@dataclass(frozen=True)
class RuleLimits:
    """解決済みの上限値（`role_limits` / `user_limits_override` / `system_configs` から取る）。"""

    receipt_expiry_days: int
    hotel_per_night_limit: int | None = None
    per_person_limit: int | None = None
    budget_quota_amount: int | None = None


@dataclass(frozen=True)
class RuleEvaluationInput:
    """ルール関数へ渡す評価コンテキスト（`stage2_rules.py` が組み立てる。§5.2）。"""

    applicant_user_id: int
    applicant_role_code: str
    selected_account_code: str
    purpose_text: str
    attendees: RuleAttendees
    items: tuple[RuleItem, ...]
    account: RuleAccount
    limits: RuleLimits
    claim_date: date | None = None
    claim_total_amount: int | None = None
    pre_approval_no: str | None = None
    pre_approvals: tuple[RulePreApproval, ...] = ()
    receipt_files: Mapping[int, ReceiptFileState] = dataclasses.field(default_factory=dict)
    #: 自分の他の伝票で使われている SHA-256（§5.2 R-4 `ERR_DUPLICATE_RECEIPT`）
    used_receipt_sha256s: frozenset[str] = frozenset()
    #: 重複候補のキー（vendor, receipt_date, amount_incl_tax）= §5.2 R-4 `ERR_DUPLICATE_SUSPECT`
    duplicate_suspect_keys: frozenset[tuple[str, str, int]] = frozenset()
    #: §5.3(3) の起算基準。提出日時を **JST のカレンダー日**に変換したもの（未提出なら None）。
    #: precheck は「今提出したと仮定した時刻」を入れる（§6.3 の水際検知のため）。
    submitted_jst_date: date | None = None


# ---------------------------------------------------------------------------
# 数値ヘルパ（判定式が、このヘルパと定数・設定値以外に数値を持たないための共通部品）
# ---------------------------------------------------------------------------
def expected_tax_amount(amount_excl_tax: int, tax_rate: int) -> int:
    """期待税額 = `floor(amount_excl_tax × tax_rate / 100)`（1 円未満切捨て。§5.3(2)）。"""
    return amount_excl_tax * tax_rate // PERCENT_BASE


def expected_deductible_amount(tax_amount: int) -> int:
    """80% 経過措置の控除可能額 = `floor(tax × 0.8)`（§5.3(4)。「税抜 × 20%」ではない）。"""
    return int(tax_amount * TRANSITIONAL_80_DEDUCT_RATIO)


def non_deductible_amount(tax_amount: int) -> int:
    """80% 経過措置で控除できない 20% 分（経費計上額の根拠。§5.3(4)）。"""
    return tax_amount - expected_deductible_amount(tax_amount)


def items_total_incl_tax(items: Sequence[RuleItem]) -> int:
    """明細の税込合計（`total_amount` はサーバーが決める。§6.4）。"""
    return sum(item.amount_incl_tax for item in items)


def attendee_total_count(attendees: RuleAttendees) -> int | None:
    """同席者の総数。どちらかが未入力なら判定不能として None を返す（0 にしない）。"""
    if attendees.internal is None or attendees.external is None:
        return None
    return int(attendees.internal) + int(attendees.external)


def per_person_amount_incl_tax(
    items: Sequence[RuleItem], attendees: RuleAttendees
) -> int | None:
    """1 人あたり税込額（§6.3 の `derived.per_person_amount`）。人数が 0 では判定不能。"""
    total = attendee_total_count(attendees)
    if total is None or total <= 0:
        return None
    return items_total_incl_tax(items) // total


def find_receipt_file(
    inputs: RuleEvaluationInput, item: RuleItem
) -> ReceiptFileState | None:
    """明細が参照する原本（§4.4）。未参照・所有者以外・存在しない ID は None（fail-closed）。"""
    if item.receipt_file_id is None:
        return None
    return inputs.receipt_files.get(item.receipt_file_id)


def days_between(source: date, end: date) -> int:
    """JST のカレンダー日同士の日差（§5.3(3) 用。JST 換算は `stage2_rules` 側で行う）。"""
    return (end - source).days


def valid_pre_approvals(
    pre_approvals: Iterable[RulePreApproval], reference_date: date | None
) -> tuple[RulePreApproval, ...]:
    """承認中で、`reference_date` を含む有効期間にある事前申請だけを残す（§4.5 の下準備）。"""
    valid: list[RulePreApproval] = []
    for approval in pre_approvals:
        if approval.status != PreApprovalStatus.APPROVED.value:
            continue
        if reference_date is None:
            valid.append(approval)
            continue
        if approval.valid_from <= reference_date <= approval.valid_to:
            valid.append(approval)
    return tuple(valid)


def effective_limit(candidates: Sequence[int | None]) -> int | None:
    """設定値を複数受け取り、**最も厳しい（小さい）上限**を返す（fail-closed の寄せ方）。

    §4.6 の `person_limit_amount` と §4.19 の `role_limits` が併存するため、
    設定されているものだけを使い、全て未設定なら None（＝判定しない）を返す。
    """
    values = [value for value in candidates if value is not None]
    if not values:
        return None
    return min(values)
