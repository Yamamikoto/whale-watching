"""R-6 電帳法要件チェック（模し）（設計書 §5.2 の表の R-6 / §5.3(4) の判定ロジック）。純粋関数。

`§5.3(4)` の疑似コードをそのまま実装する（v1 の「`is_transitional_80` が False かつ T 番号が
無効なときだけエラー」という抜け道を塞ぐ）:

1. 80% 経過措置は「登録未取得の適格請求書発行業者（または免税事業者）」を意図した特例
   - 有効登録がある者が 80% を使っている → `ERR_TRANSITIONAL_80_MISUSE`
   - 状態が `NOT_FOUND` / `INVALID_FORMAT` / `MOCK` 以外 → 同じく `ERR_TRANSITIONAL_80_MISUSE`
   - 控除可能額 = `floor(tax × 0.8)`（**「税抜 × 20%」ではない**。§5.3(4)）
   - 控除額の入力がある場合だけ一致を検査する（入力は v2 の API 欄に無い＝派生値を返す）
2. 80% を適用しないのに T 番号が無効かつ 1,000 円以上の課税仕入れ → 経理が判定不能として BLOCK

T 番号のモック仕様は v1 を維持する（§5.3 の注記）。`llm_mode` とは無関係に決定的であること。
"""

from __future__ import annotations

import re

from app.constants import (
    INVOICE_T_DIGITS,
    INVOICE_T_PREFIX,
    INVOICE_T_UNREGISTERED_PLACEHOLDER,
    INVOICE_TAX_CREDIT_THRESHOLD_YEN,
    TAX_FLOOR_TOLERANCE_YEN,
    InvoiceStatusNote,
)
from app.services.rules import (
    ITEM_FIELD_INVOICE_T_NUMBER,
    ITEM_FIELD_IS_INVOICE_VALID,
    ITEM_FIELD_IS_TRANSITIONAL_80,
    ITEM_FIELD_RECEIPT_DATE,
    ITEM_FIELD_RECEIPT_FILE_ID,
    ITEM_FIELD_TAX_AMOUNT,
    RuleCode,
    RuleEvaluationInput,
    RuleGroup,
    RuleItem,
    RuleLevel,
    RuleResult,
    expected_deductible_amount,
    find_receipt_file,
    item_field,
    non_deductible_amount,
)

_GROUP = RuleGroup.R6_EINVOICE

#: 「80% 経過措置を使える側」の状態（§5.3(4) の判定式と同じ集合。§4.3 の `invoice_status_note`）
_TRANSITIONAL_ELIGIBLE_NOTES: tuple[str, ...] = (
    InvoiceStatusNote.NOT_FOUND.value,
    InvoiceStatusNote.INVALID_FORMAT.value,
    InvoiceStatusNote.MOCK.value,
)

_T_NUMBER_FORMAT: re.Pattern[str] = re.compile(
    rf"{INVOICE_T_PREFIX}[0-9]{{{INVOICE_T_DIGITS}}}$"
)


def _t_number_format_valid(invoice_t_number: str) -> bool:
    """形式（`T` + 13 桁）を満たすか。§4.3 の桁数は定数から読む（D4-19）。"""
    return bool(_T_NUMBER_FORMAT.match(invoice_t_number))


def _is_unregistered_placeholder(invoice_t_number: str) -> bool:
    """未登録を表す固定値（§5.3 の「`T9999999999999` を無効とする」モック仕様）。"""
    return invoice_t_number == INVOICE_T_UNREGISTERED_PLACEHOLDER


def _status_note(item: RuleItem) -> str | None:
    return item.invoice_status_note


def _evaluate_transitional_80(item: RuleItem) -> list[RuleResult]:
    """§5.3(4) の 1 番。80% 経過措置の誤用と、控除額の一致を見る。"""
    results: list[RuleResult] = []
    field_80 = item_field(item.index, ITEM_FIELD_IS_TRANSITIONAL_80)
    note = _status_note(item)

    if item.is_invoice_valid is True:
        # 有効登録がある者が 80% を使うのは誤り（D4-09 の回帰）
        results.append(
            RuleResult(
                error_code=RuleCode.TRANSITIONAL_80_MISUSE,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=field_80,
                details={"reason": "registered_invoice"},
            )
        )
    elif note is not None and note not in _TRANSITIONAL_ELIGIBLE_NOTES:
        # 同じコードを 2 本立てない（申請者にはいちばん具体的な理由だけを返す。§6.3 の UI）
        results.append(
            RuleResult(
                error_code=RuleCode.TRANSITIONAL_80_MISUSE,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=field_80,
                details={"reason": "invoice_status_note", "invoice_status_note": note},
            )
        )

    deductible = expected_deductible_amount(item.tax_amount)
    if item.deductible_amount is not None and abs(
        int(item.deductible_amount) - deductible
    ) > TAX_FLOOR_TOLERANCE_YEN:
        results.append(
            RuleResult(
                error_code=RuleCode.TAX_AMOUNT_FLOOR_MISMATCH,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=item_field(item.index, ITEM_FIELD_TAX_AMOUNT),
                details={
                    "expected_deductible_amount": deductible,
                    "non_deductible_amount": non_deductible_amount(item.tax_amount),
                },
            )
        )
    return results


def _evaluate_invoice_t(item: RuleItem) -> list[RuleResult]:
    """§5.3(4) の 2 番と、T 番号の形式・未登録・失効（§5.2 R-6 の `ERR_INVOICE_T_*`）。"""
    results: list[RuleResult] = []
    field_t = item_field(item.index, ITEM_FIELD_INVOICE_T_NUMBER)
    number = item.invoice_t_number
    note = _status_note(item)
    applies_tax_credit = item.amount_incl_tax >= INVOICE_TAX_CREDIT_THRESHOLD_YEN

    if note == InvoiceStatusNote.EXPIRED.value:
        results.append(
            RuleResult(
                error_code=RuleCode.INVOICE_T_INVALID,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=field_t,
                details={"reason": "expired"},
            )
        )
        return results

    if number is None or not number.strip():
        if not item.is_transitional_80 and applies_tax_credit:
            results.append(
                RuleResult(
                    error_code=RuleCode.INVOICE_T_MISSING_FOR_TAX_CREDIT,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=field_t,
                    details={"threshold_yen": INVOICE_TAX_CREDIT_THRESHOLD_YEN},
                )
            )
        return results

    if not _t_number_format_valid(number):
        results.append(
            RuleResult(
                error_code=RuleCode.INVOICE_T_INVALID,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=field_t,
                details={"reason": "invalid_format"},
            )
        )
        return results

    if _is_unregistered_placeholder(number):
        # §6.3 の例のとおり「有効と確認できない」を返し、提案アクションは 80% の確認を選ぶ
        results.append(
            RuleResult(
                error_code=RuleCode.INVOICE_T_INVALID,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=field_t,
                details={"reason": "not_registered"},
            )
        )
        return results

    if note in (
        InvoiceStatusNote.NOT_FOUND.value,
        InvoiceStatusNote.INVALID_FORMAT.value,
    ):
        results.append(
            RuleResult(
                error_code=RuleCode.INVOICE_T_INVALID,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=field_t,
                details={"reason": note},
            )
        )
        return results

    if item.is_invoice_valid is None:
        # 照合結果が NULL のままの提出は、判定は通しても WARN で残す（§5.2 R-6）
        results.append(
            RuleResult(
                error_code=RuleCode.INVOICE_STATUS_UNVERIFIED,
                level=RuleLevel.WARN,
                group=_GROUP,
                field=item_field(item.index, ITEM_FIELD_IS_INVOICE_VALID),
            )
        )
    return results


def _evaluate_original_and_date(inputs: RuleEvaluationInput, item: RuleItem) -> list[RuleResult]:
    """原本の不在（§5.2 R-6 の `ERR_ORIGINAL_IMAGE_REQUIRED`）と発行日の欠落。"""
    results: list[RuleResult] = []
    if find_receipt_file(inputs, item) is None:
        results.append(
            RuleResult(
                error_code=RuleCode.ORIGINAL_IMAGE_REQUIRED,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=item_field(item.index, ITEM_FIELD_RECEIPT_FILE_ID),
            )
        )
    if item.receipt_date is None:
        results.append(
            RuleResult(
                error_code=RuleCode.RECEIPT_DATE_MISSING,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=item_field(item.index, ITEM_FIELD_RECEIPT_DATE),
            )
        )
    return results


def _evaluate_timestamp(inputs: RuleEvaluationInput, item: RuleItem) -> list[RuleResult]:
    """電帳法のタイムスタンプ証跡（§5.2 R-6 の `ERR_TIMESTAMP_REQUIRED` = WARN）。

    判定対象は PDF 原本のみとする（電子保存・改ざん除外の論点が実際に効くため。v2 では
    タイムスタンプの証跡を持たないので、PDF を参照したときは必ず WARN になる）。
    """
    state = find_receipt_file(inputs, item)
    if state is None or not state.mime_type.endswith("pdf"):
        return []
    if state.timestamp_evidence_present:
        return []
    return [
        RuleResult(
            error_code=RuleCode.TIMESTAMP_REQUIRED,
            level=RuleLevel.WARN,
            group=_GROUP,
            field=item_field(item.index, ITEM_FIELD_RECEIPT_FILE_ID),
        )
    ]


def evaluate(inputs: RuleEvaluationInput) -> tuple[RuleResult, ...]:
    """R-6 を評価する（§5.2 の表の順。原本 → 発行日 → 80% → T 番号 → タイムスタンプ）。"""
    results: list[RuleResult] = []
    for item in inputs.items:
        results.extend(_evaluate_original_and_date(inputs, item))
        if item.is_transitional_80:
            results.extend(_evaluate_transitional_80(item))
        else:
            results.extend(_evaluate_invoice_t(item))
        results.extend(_evaluate_timestamp(inputs, item))
    return tuple(results)
