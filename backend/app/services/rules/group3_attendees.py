"""R-3 同席者・取引先（設計書 §5.2 の表の R-3）。純粋関数。

- `ERR_ATTENDEE_COUNT_MISSING`（BLOCK）= 人数（社内・社外）が入力されていない
- `ERR_MISSING_CLIENT_INFO`（BLOCK）= 社外 ≥1 名なのに社外名が空
- `ERR_ATTENDEE_NAMES_REQUIRED`（**WARN**）= 交際費で金額が基準額（`account_codes
  .person_limit_amount`）超。
  同席者の個人名はユーザー辞書（§5.1）で照合できるため、辞書に無い個人名は
  **検出できない＝fail-closed で要確認**に寄せる根拠をここで作る（§5.1・`07` §2）
- `ERR_EXTERNAL_RATIO_UNKNOWN`（**WARN**）= 社外比率を判定できない

数値は `account_codes`（§4.6）からのみ読む（D4-19）。"""

from __future__ import annotations

from app.constants import AccountCategory
from app.services.rules import (
    FIELD_ATTENDEES_COMPANIES,
    FIELD_ATTENDEES_EXTERNAL,
    FIELD_ATTENDEES_INTERNAL,
    RuleCode,
    RuleEvaluationInput,
    RuleGroup,
    RuleLevel,
    RuleResult,
    items_total_incl_tax,
)

_GROUP = RuleGroup.R3_ATTENDEES


def _is_external_entertainment(inputs: RuleEvaluationInput) -> bool:
    """接待交際（社外との飲食）の勘定科目か（§4.6 の `category` を正とする）。"""
    return inputs.account.category == AccountCategory.MEAL_EXTERNAL.value


def _external_ratio_unknown(inputs: RuleEvaluationInput, companies: tuple[str, ...]) -> bool:
    """社外との飲食なのに社外名も人数も確認できず、社外比率を判定できない状態か。"""
    if not _is_external_entertainment(inputs) or companies:
        return False
    external = inputs.attendees.external
    return external is None or int(external) <= 0


def evaluate(inputs: RuleEvaluationInput) -> tuple[RuleResult, ...]:
    """R-3 を評価する（§5.2 の表の順）。"""
    results: list[RuleResult] = []
    attendees = inputs.attendees
    companies = tuple(name.strip() for name in attendees.external_companies if name.strip())

    if attendees.internal is None or attendees.external is None:
        results.append(
            RuleResult(
                error_code=RuleCode.ATTENDEE_COUNT_MISSING,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=(
                    FIELD_ATTENDEES_INTERNAL
                    if attendees.internal is None
                    else FIELD_ATTENDEES_EXTERNAL
                ),
            )
        )
    elif int(attendees.external) > 0 and not companies:
        results.append(
            RuleResult(
                error_code=RuleCode.MISSING_CLIENT_INFO,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=FIELD_ATTENDEES_COMPANIES,
            )
        )

    person_limit = inputs.account.person_limit_amount
    if (
        _is_external_entertainment(inputs)
        and person_limit is not None
        and items_total_incl_tax(inputs.items) > int(person_limit)
    ):
        # 個人名はユーザー辞書でしか確認できない。辞書外の別表記を黙って無視しないための WARN。
        results.append(
            RuleResult(
                error_code=RuleCode.ATTENDEE_NAMES_REQUIRED,
                level=RuleLevel.WARN,
                group=_GROUP,
                field=FIELD_ATTENDEES_COMPANIES,
                details={
                    "limit_amount": int(person_limit),
                    "total_amount_incl_tax": items_total_incl_tax(inputs.items),
                },
            )
        )

    if _external_ratio_unknown(inputs, companies):
        results.append(
            RuleResult(
                error_code=RuleCode.EXTERNAL_RATIO_UNKNOWN,
                level=RuleLevel.WARN,
                group=_GROUP,
                field=FIELD_ATTENDEES_EXTERNAL,
            )
        )
    return tuple(results)
