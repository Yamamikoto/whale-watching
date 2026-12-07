"""R-4 数値整合（設計書 §5.2 の表の R-4 / §5.3(2)(3) の再実装）。純粋関数。

扱うコード:

- `ERR_TAX_CALC_MISMATCH`（BLOCK）= `amount_excl_tax + tax_amount != amount_incl_tax`（金額の破綻）
- `ERR_TAX_AMOUNT_FLOOR_MISMATCH`（BLOCK）= 期待税額 `floor(excl × rate / 100)` と違う
  （切捨ての無視）
- `ERR_TAX_RATE_MISMATCH`（BLOCK）= 税率が項目種別（勘定科目）の期待値と違う
- `ERR_RECEIPT_EXPIRED`（BLOCK）= **`system_configs.receipt_expiry_days` を参照**し、JST の
  カレンダー日 / 提出日時基準で判定する（§5.3(3)。`submitted_jst_date` を使う）
- `ERR_CLAIM_TOTAL_MISMATCH`（BLOCK）= `total_amount != Σ明細`
- `ERR_DUPLICATE_RECEIPT`（BLOCK）= SHA-256 完全一致の重複（§5.1 の重複検知を含む）
- `ERR_DUPLICATE_SUSPECT`（WARN）= (vendor, date, incl_tax) の候補

数値は `app.constants` と設定値（`RuleLimits` / `RuleAccount`）からのみ読む（D4-19）。"""

from __future__ import annotations

from app.constants import TAX_FLOOR_TOLERANCE_YEN
from app.services.rules import (
    FIELD_TOTAL_AMOUNT,
    ITEM_FIELD_AMOUNT_INCL_TAX,
    ITEM_FIELD_RECEIPT_DATE,
    ITEM_FIELD_RECEIPT_FILE_ID,
    ITEM_FIELD_TAX_AMOUNT,
    ITEM_FIELD_TAX_RATE,
    ITEM_FIELD_VENDOR_NAME,
    RuleCode,
    RuleEvaluationInput,
    RuleGroup,
    RuleLevel,
    RuleResult,
    days_between,
    expected_tax_amount,
    find_receipt_file,
    item_field,
    items_total_incl_tax,
)

_GROUP = RuleGroup.R4_NUMERIC


def _duplicate_key(
    vendor_name: str, receipt_date_iso: str, amount_incl_tax: int
) -> tuple[str, str, int]:
    """重複候補を照合するためのキー（§5.2 R-4 の `(vendor, date, incl_tax)`）。"""
    return (vendor_name, receipt_date_iso, amount_incl_tax)


def _evaluate_tax(inputs: RuleEvaluationInput) -> list[RuleResult]:
    """税額・税率の整合（§5.3(2)。`ERR_TAX_CALC_MISMATCH` と `ERR_TAX_AMOUNT_FLOOR_MISMATCH`
    を分離する。"""
    results: list[RuleResult] = []
    for item in inputs.items:
        expected = expected_tax_amount(item.amount_excl_tax, item.tax_rate)
        sum_matches = item.amount_excl_tax + item.tax_amount == item.amount_incl_tax

        if not sum_matches:
            # 金額の組み立てが破綻している（申請者の説明は「内訳の足し合わせ」側へ寄せる）
            results.append(
                RuleResult(
                    error_code=RuleCode.TAX_CALC_MISMATCH,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_AMOUNT_INCL_TAX),
                    details={
                        "amount_excl_tax": item.amount_excl_tax,
                        "tax_amount": item.tax_amount,
                        "amount_incl_tax": item.amount_incl_tax,
                    },
                )
            )
        elif item.tax_amount != expected:
            # 足し合わせは合うが、期待税額（1 円未満切捨て）と違う。D4-05 の回帰をここで固定する。
            results.append(
                RuleResult(
                    error_code=RuleCode.TAX_AMOUNT_FLOOR_MISMATCH,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_TAX_AMOUNT),
                    details={
                        "expected_tax_amount": expected,
                        "tax_amount": item.tax_amount,
                        "difference_yen": abs(item.tax_amount - expected),
                        "within_rounding_tolerance": abs(item.tax_amount - expected)
                        <= TAX_FLOOR_TOLERANCE_YEN,
                    },
                )
            )

        if (
            inputs.account.default_tax_rate is not None
            and item.tax_rate != int(inputs.account.default_tax_rate)
        ):
            results.append(
                RuleResult(
                    error_code=RuleCode.TAX_RATE_MISMATCH,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_TAX_RATE),
                    details={"expected_tax_rate": int(inputs.account.default_tax_rate)},
                )
            )
    return results


def _evaluate_expiry(inputs: RuleEvaluationInput) -> list[RuleResult]:  # §5.3(3)
    """申請期限（§5.3(3)）。`receipt_expiry_days` を参照し、提出日時・JST 境界で見る。

    `submitted_jst_date` が無い（= 提出前・DRAFT）ときは判定しない。期限ちょうどは PASS、
    1 日でも超えたら BLOCK である（§8.2 D4-08 の回帰をここで固定する）。
    """
    results: list[RuleResult] = []
    if inputs.submitted_jst_date is None:
        return results
    expiry_days = int(inputs.limits.receipt_expiry_days)
    for item in inputs.items:
        if item.receipt_date is None:
            continue
        elapsed_days = days_between(item.receipt_date, inputs.submitted_jst_date)
        if elapsed_days > expiry_days:
            results.append(
                RuleResult(
                    error_code=RuleCode.RECEIPT_EXPIRED,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_RECEIPT_DATE),
                    details={
                        "elapsed_days": elapsed_days,
                        "expiry_days": expiry_days,
                        "days_over": elapsed_days - expiry_days,
                    },
                )
            )
    return results


def _evaluate_total(inputs: RuleEvaluationInput) -> list[RuleResult]:
    """伝票合計と明細の合計（§6.4「total_amount はサーバーが再計算」。不一致は R-4）。"""
    if inputs.claim_total_amount is None:
        return []
    calculated = items_total_incl_tax(inputs.items)
    if inputs.claim_total_amount != calculated:
        return [
            RuleResult(
                error_code=RuleCode.CLAIM_TOTAL_MISMATCH,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=FIELD_TOTAL_AMOUNT,
                details={"sum_items": calculated},
            )
        ]
    return []


def _evaluate_duplicates(inputs: RuleEvaluationInput) -> list[RuleResult]:  # §5.2 R-4 / §5.1
    """SHA-256 完全一致の重複と、重複候補（同一伝票内の複数登録を含む）。"""
    results: list[RuleResult] = []
    seen_in_claim: set[str] = set()
    used_sha = inputs.used_receipt_sha256s
    for item in inputs.items:
        state = find_receipt_file(inputs, item)
        if state is None:
            continue
        sha256 = state.sha256
        if sha256 in seen_in_claim or sha256 in used_sha:
            duplicate_source = "other_claim" if sha256 in used_sha else "same_claim"
            results.append(
                RuleResult(
                    error_code=RuleCode.DUPLICATE_RECEIPT,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_RECEIPT_FILE_ID),
                    details={"duplicate_source": duplicate_source},
                )
            )
        seen_in_claim.add(sha256)

        if item.receipt_date is None:
            continue
        key = _duplicate_key(
            item.vendor_name, item.receipt_date.isoformat(), item.amount_incl_tax
        )
        if key in inputs.duplicate_suspect_keys:
            results.append(
                RuleResult(
                    error_code=RuleCode.DUPLICATE_SUSPECT,
                    level=RuleLevel.WARN,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_VENDOR_NAME),
                )
            )
    return results


def evaluate(inputs: RuleEvaluationInput) -> tuple[RuleResult, ...]:
    """R-4 を評価する（§5.2 の表の順。内訳 → 合計 → 重複の順に並べる）。"""
    results = _evaluate_tax(inputs)
    results.extend(_evaluate_expiry(inputs))
    results.extend(_evaluate_total(inputs))
    results.extend(_evaluate_duplicates(inputs))
    return tuple(results)
