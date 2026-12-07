"""R-2 使途・目的の欠落（設計書 §5.2 の表の R-2）。純粋関数。

- `ERR_PURPOSE_EMPTY`（BLOCK）= 摘要・目的テキストが空
- `ERR_PURPOSE_TOO_SHORT`（BLOCK, 最小長は `constants.PURPOSE_MIN_LENGTH`）
- `ERR_PURPOSE_NO_SPECIFIC_TERM`（**WARN**）= 具体的な語（キーワード）が見つからない

最低長・キーワード語彙は `app.constants` からのみ読む（D4-19）。申請中のテキストに対する
判定なので、マスキングは施さない（保存するときは §5.1 に従い Stage 1 の規則でマスクする）。
"""

from __future__ import annotations

from app.constants import PURPOSE_KEYWORDS, PURPOSE_MIN_LENGTH
from app.services.rules import (
    FIELD_PURPOSE_TEXT,
    RuleCode,
    RuleEvaluationInput,
    RuleGroup,
    RuleLevel,
    RuleResult,
)

_GROUP = RuleGroup.R2_PURPOSE


def _contains_specific_term(purpose_text: str) -> bool:
    """目的テキストに具体的な語が含まれているか（§5.2 のキーワード照合）。"""
    return any(term in purpose_text for term in PURPOSE_KEYWORDS)


def evaluate(inputs: RuleEvaluationInput) -> tuple[RuleResult, ...]:
    """R-2 を評価する（§5.2 の表の順。空・短すぎる場合は WARN を重ねない）。"""
    results: list[RuleResult] = []
    purpose_text = inputs.purpose_text
    field_path = FIELD_PURPOSE_TEXT

    if not purpose_text.strip():
        results.append(
            RuleResult(
                error_code=RuleCode.PURPOSE_EMPTY,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=field_path,
            )
        )
        return tuple(results)

    if len(purpose_text) < PURPOSE_MIN_LENGTH:
        results.append(
            RuleResult(
                error_code=RuleCode.PURPOSE_TOO_SHORT,
                level=RuleLevel.BLOCK,
                group=_GROUP,
                field=field_path,
                details={"text_length": len(purpose_text)},
            )
        )
        return tuple(results)

    if not _contains_specific_term(purpose_text):
        results.append(
            RuleResult(
                error_code=RuleCode.PURPOSE_NO_SPECIFIC_TERM,
                level=RuleLevel.WARN,
                group=_GROUP,
                field=field_path,
            )
        )
    return tuple(results)
