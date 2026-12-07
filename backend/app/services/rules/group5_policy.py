"""R-5 規程上限・事前申請・予算枠（設計書 §5.2 の表の R-5 / §5.3(1) の再実装）。純粋関数。

宿泊上限は **明細単位・泊数按分 + 朝食代控除後**で判定する（§5.3(1) の修正後挙動）。
`1 泊あたり額 = (amount_incl_tax − meal_breakfast_amount) / nights` を上限と比較し、
**丸めによる誤差が出ないよう総額のまま比較する**（`上限 × 泊数` との比較。端数の再計算をしない）。
有効な `pre_approvals` の特例がある場合は自動差戻しせず **WARN** で経理レビューへ回す。

- `ERR_HOTEL_LIMIT_EXCEEDED`（BLOCK / 特例ありは WARN）
- `ERR_HOTEL_ITEMIZATION_REQUIRED`（BLOCK。`nights`・朝食代が空。§5.3(1)「泊数なし明細は BLOCK」）
- `ERR_HOTEL_BREAKFAST_UNCLASSIFIED`（WARN）
- `ERR_ENTERTAIN_PER_PERSON_EXCEEDED`（WARN）= 1 人あたり基準額の超過（既定は WARN。§5.2）
- `ERR_PRE_APPROVAL_REQUIRED` / `ERR_PRE_APPROVAL_EXPIRED` /
  `ERR_PRE_APPROVAL_AMOUNT_EXCEEDED`（BLOCK）
- `ERR_BUDGET_QUOTA_EXCEEDED`（WARN。予算枠は v2 はモック）

上限値は `role_limits` / `user_limits_override` / `pre_approvals` / `account_codes` の設定値のみ。
コード側の `RuleLimits` に解決済み値を渡してもらう（D4-19）。"""

from __future__ import annotations

from datetime import date

from app.constants import AccountCategory, ItemKind, PreApprovalKind
from app.services.rules import (
    FIELD_PRE_APPROVAL_NO,
    FIELD_RECEIPT_ITEMS,
    ITEM_FIELD_AMOUNT_INCL_TAX,
    ITEM_FIELD_MEAL_BREAKFAST_AMOUNT,
    ITEM_FIELD_NIGHTS,
    RuleCode,
    RuleEvaluationInput,
    RuleGroup,
    RuleLevel,
    RulePreApproval,
    RuleResult,
    attendee_total_count,
    effective_limit,
    item_field,
    items_total_incl_tax,
    valid_pre_approvals,
)

_GROUP = RuleGroup.R5_POLICY
#: 特例として扱う事前申請の種別（§4.5。旅費・規程超過の特例のみ）
_SPECIAL_APPROVAL_KINDS: tuple[str, ...] = (
    PreApprovalKind.TRIP.value,
    PreApprovalKind.EXPENSE_OVERRIDE.value,
)

#: 1 人あたり上限を持つのは食事の科目だけ（§4.6 の `person_limit_amount` を持つ語に寄せる）
_PERSON_LIMIT_CATEGORIES: frozenset[str] = frozenset(
    {AccountCategory.MEAL_EXTERNAL.value, AccountCategory.MEAL_INTERNAL.value}
)


def _reference_date(inputs: RuleEvaluationInput) -> date | None:
    """有効期間の突合基準日（§4.5）。`claim_date` が無いときは明細の最も新しい発行日に寄せる。"""
    if inputs.claim_date is not None:
        return inputs.claim_date
    dates = [item.receipt_date for item in inputs.items if item.receipt_date is not None]
    if not dates:
        return None
    return max(dates)


def _hotel_special_approval(
    inputs: RuleEvaluationInput, reference_date: date | None
) -> RulePreApproval | None:
    """宿泊上限の特例になれる有効な事前申請（`allowed_amount` を持つもの。§5.3(1)）。"""
    for approval in valid_pre_approvals(inputs.pre_approvals, reference_date):
        if approval.kind in _SPECIAL_APPROVAL_KINDS and approval.allowed_amount:
            return approval
    return None


def _matches_vendor(approval: RulePreApproval, vendors: list[str]) -> bool:
    """想定金先の突合（§4.5 の 3 点突合のうち取引先。未設定なら条件なしとみなす）。"""
    if not approval.expected_vendor:
        return True
    return any(approval.expected_vendor in vendor for vendor in vendors)


def _item_vendors(inputs: RuleEvaluationInput) -> list[str]:
    return [item.vendor_name for item in inputs.items]


def _evaluate_hotel(inputs: RuleEvaluationInput) -> list[RuleResult]:
    """宿泊明細の上限判定（§5.3(1) の表の「修正後」どおり。D4-11〜D4-13 をここで固定する）。"""
    results: list[RuleResult] = []
    reference_date = _reference_date(inputs)
    special = _hotel_special_approval(inputs, reference_date)
    role_limit = inputs.limits.hotel_per_night_limit

    for item in inputs.items:
        if item.item_kind != ItemKind.HOTEL.value:
            continue

        if item.nights is None or int(item.nights) <= 0:
            results.append(
                RuleResult(
                    error_code=RuleCode.HOTEL_ITEMIZATION_REQUIRED,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_NIGHTS),
                )
            )
            continue
        if item.meal_breakfast_amount is None:
            results.append(
                RuleResult(
                    error_code=RuleCode.HOTEL_ITEMIZATION_REQUIRED,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_MEAL_BREAKFAST_AMOUNT),
                )
            )
            continue
        if int(item.meal_breakfast_amount) <= 0:
            # 朝食代を 0 と申告しているのは「内訳を分けていない」状態として確認を求める（§5.2 R-5）
            results.append(
                RuleResult(
                    error_code=RuleCode.HOTEL_BREAKFAST_UNCLASSIFIED,
                    level=RuleLevel.WARN,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_MEAL_BREAKFAST_AMOUNT),
                )
            )

        nights = int(item.nights)
        adjusted_total = int(item.amount_incl_tax) - int(item.meal_breakfast_amount)
        per_night_amount = adjusted_total // nights

        over_role = role_limit is not None and adjusted_total > int(role_limit) * nights
        if special is not None and special.allowed_amount:
            allowed = int(special.allowed_amount)
            if adjusted_total > allowed * nights:
                results.append(
                    RuleResult(
                        error_code=RuleCode.HOTEL_LIMIT_EXCEEDED,
                        level=RuleLevel.BLOCK,
                        group=_GROUP,
                        field=item_field(item.index, ITEM_FIELD_AMOUNT_INCL_TAX),
                        details={
                            "per_night_amount": per_night_amount,
                            "limit_amount": allowed,
                            "nights": nights,
                        },
                    )
                )
            elif over_role:
                # 特例承認があるため自動差戻しはしない（§5.3(1)。経理レビューへ回す）
                results.append(
                    RuleResult(
                        error_code=RuleCode.HOTEL_LIMIT_EXCEEDED,
                        level=RuleLevel.WARN,
                        group=_GROUP,
                        field=item_field(item.index, ITEM_FIELD_AMOUNT_INCL_TAX),
                        details={
                            "per_night_amount": per_night_amount,
                            "limit_amount": int(role_limit) if role_limit is not None else None,
                            "special_approval_no": special.pre_approval_no,
                            "nights": nights,
                        },
                    )
                )
        elif over_role and role_limit is not None:
            results.append(
                RuleResult(
                    error_code=RuleCode.HOTEL_LIMIT_EXCEEDED,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=item_field(item.index, ITEM_FIELD_AMOUNT_INCL_TAX),
                    details={
                        "per_night_amount": per_night_amount,
                        "limit_amount": int(role_limit),
                        "nights": nights,
                    },
                )
            )
    return results


def _evaluate_pre_approval(inputs: RuleEvaluationInput) -> list[RuleResult]:
    """要事前申請科目と有効な事前申請の突合（§5.2 R-5。§4.5 の有効期間・金額・取引先の 3 点）。"""
    if not inputs.account.requires_pre_approval:
        return []

    reference_date = _reference_date(inputs)
    valid = [
        approval
        for approval in valid_pre_approvals(inputs.pre_approvals, reference_date)
        if _matches_vendor(approval, _item_vendors(inputs))
    ]
    specified = inputs.pre_approval_no
    if specified is not None:
        matched = any(
            approval.pre_approval_no == specified for approval in inputs.pre_approvals
        )
        if not matched:
            return [
                RuleResult(
                    error_code=RuleCode.PRE_APPROVAL_REQUIRED,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=FIELD_PRE_APPROVAL_NO,
                )
            ]
        if not valid:
            return [
                RuleResult(
                    error_code=RuleCode.PRE_APPROVAL_EXPIRED,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=FIELD_PRE_APPROVAL_NO,
                )
            ]
    elif not valid:
        return [
            RuleResult(
                error_code=RuleCode.PRE_APPROVAL_REQUIRED,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=FIELD_PRE_APPROVAL_NO,
            )
        ]
    return _evaluate_allowed_amount(inputs, valid)


def _evaluate_allowed_amount(
    inputs: RuleEvaluationInput, valid: list[RulePreApproval]
) -> list[RuleResult]:
    """特例金額（`allowed_amount`）を超える預かりがないか（§5.2 の該当コード）。"""
    total = items_total_incl_tax(inputs.items)
    for approval in valid:
        if approval.allowed_amount is not None and total > int(approval.allowed_amount):
            return [
                RuleResult(
                    error_code=RuleCode.PRE_APPROVAL_AMOUNT_EXCEEDED,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=FIELD_PRE_APPROVAL_NO,
                    details={"allowed_amount": int(approval.allowed_amount), "total_amount": total},
                )
            ]
    return []


def _evaluate_per_person_limit(inputs: RuleEvaluationInput) -> list[RuleResult]:
    """1 人あたり基準額の超過（§5.2 R-5。基準額は §4.6 / §4.19 の設定値が正）。

    設定は `account_codes.person_limit_amount`（科目別の基準額）と `role_limits`（役職別の上限）の
    2 所にあるので、**いちばん厳しいほう**を採る（緩い方で緩めて通してしまうミスを防ぐ。
   `effective_limit` を使うので、判定式が設定値以外を読まない方針は変わらない）。

    §4.6 の人あたり上限を持つのは食事（会議費・交際費）の科目だけなので、宿泊や旅費の明細を
    この判定に混ぜない（§5.2 の表も食事について語っている）。
    """
    if inputs.account.category not in _PERSON_LIMIT_CATEGORIES:
        return []
    limit = effective_limit([inputs.account.person_limit_amount, inputs.limits.per_person_limit])
    if limit is None:
        return []
    attendees_count = attendee_total_count(inputs.attendees)
    if attendees_count is None or attendees_count <= 0:
        return []
    per_person = items_total_incl_tax(inputs.items) // attendees_count
    if per_person <= int(limit):
        return []
    return [
        RuleResult(
            error_code=RuleCode.ENTERTAIN_PER_PERSON_EXCEEDED,
            level=RuleLevel.WARN,
            group=_GROUP,
            field=FIELD_RECEIPT_ITEMS,
            details={
                "per_person_amount": per_person,
                "limit_amount": int(limit),
                "attendee_count": attendees_count,
            },
        )
    ]


def _evaluate_budget_quota(inputs: RuleEvaluationInput) -> list[RuleResult]:
    """予算枠（v2 はモック。§5.2 R-5 は WARNどまり）。上限を設定している場合だけ発動する。"""
    quota = inputs.limits.budget_quota_amount
    if quota is None:
        return []
    total = items_total_incl_tax(inputs.items)
    if total <= int(quota):
        return []
    return [
        RuleResult(
            error_code=RuleCode.BUDGET_QUOTA_EXCEEDED,
            level=RuleLevel.WARN,
            group=_GROUP,
            field=FIELD_RECEIPT_ITEMS,
            details={"budget_quota_amount": int(quota), "total_amount": total},
        )
    ]


def evaluate(inputs: RuleEvaluationInput) -> tuple[RuleResult, ...]:
    """R-5 を評価する（§5.2 の表の順。宿泊 → 事前申請 → 1 人あたり → 予算枠）。"""
    results = _evaluate_hotel(inputs)
    results.extend(_evaluate_pre_approval(inputs))
    results.extend(_evaluate_per_person_limit(inputs))
    results.extend(_evaluate_budget_quota(inputs))
    return tuple(results)
