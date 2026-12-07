"""エラーコード → 日本語メッセージと提案アクションの対応表（設計書 §5.4 の役割 1 / §6.3）。

**LLM は使わない。** precheck の場で必要なのは「申請者に何が足りないかを伝え、何を
させればよいかを決める」だけなので、§5.4 が「エラーコード→メッセージの対応表だけを
参照する」と定めているとおり、ここでは静的な表を引くだけである。

- `message` は API・UI・差戻し文面に使う（PII・生 OCR・秘密値を含めない。§6.0(b)）
- `suggested_action` は UI 側の操作を決める語（§6.3 の `suggested_action` と同じ語を使う）
- §5.4 の役割 2（差戻し文面を LLM で組み立てる経路）は M3 のためここでは扱わない

表は §5.2 に挙げたエラーコード**すべて**を覆う（網羅性は
`tests/unit/test_stage2_feedback.py` で検査する。§8.2 D4-18）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.services.rules import RuleCode, RuleResult

#: 網羅性検査に使う、RuleCode の全構文（この表のキーと同一でなければならない）
ALL_RULE_CODES: Final[tuple[RuleCode, ...]] = tuple(RuleCode)


class SuggestedAction(StrEnum):
    """提案アクション（§6.3 の `suggested_action`。UI がボタン・リンクを決める語）。"""

    UPLOAD_ORIGINAL = "UPLOAD_ORIGINAL"
    RETAKE_PHOTO = "RETAKE_PHOTO"
    REUPLOAD_FILE = "REUPLOAD_FILE"
    REUPLOAD_PDF_OR_INPUT = "REUPLOAD_PDF_OR_INPUT"
    INPUT_PURPOSE_TEXT = "INPUT_PURPOSE_TEXT"
    INPUT_ATTENDEE_COUNT = "INPUT_ATTENDEE_COUNT"
    INPUT_CLIENT_NAME = "INPUT_CLIENT_NAME"
    INPUT_ATTENDEE_NAMES = "INPUT_ATTENDEE_NAMES"
    INPUT_ATTENDEE_RATIO = "INPUT_ATTENDEE_RATIO"
    RECHECK_AMOUNT_BREAKDOWN = "RECHECK_AMOUNT_BREAKDOWN"
    RECALCULATE_TAX_FLOOR = "RECALCULATE_TAX_FLOOR"
    SELECT_TAX_RATE = "SELECT_TAX_RATE"
    SUBMIT_WITHIN_DEADLINE = "SUBMIT_WITHIN_DEADLINE"
    RECHECK_TOTAL_AMOUNT = "RECHECK_TOTAL_AMOUNT"
    REMOVE_DUPLICATE = "REMOVE_DUPLICATE"
    CONFIRM_DUPLICATE = "CONFIRM_DUPLICATE"
    INPUT_STAY_DETAIL = "INPUT_STAY_DETAIL"
    INPUT_BREAKF_AMOUNT = "INPUT_BREAKF_AMOUNT"
    REDUCE_HOTEL_OR_SUBMIT_PRE_APPROVAL = "REDUCE_HOTEL_OR_SUBMIT_PRE_APPROVAL"
    CONFIRM_ATTENDEE_COUNT = "CONFIRM_ATTENDEE_COUNT"
    SUBMIT_PRE_APPROVAL = "SUBMIT_PRE_APPROVAL"
    RESELECT_PRE_APPROVAL = "RESELECT_PRE_APPROVAL"
    REDUCE_AMOUNT_OR_EXTEND_PRE_APPROVAL = "REDUCE_AMOUNT_OR_EXTEND_PRE_APPROVAL"
    CONFIRM_BUDGET = "CONFIRM_BUDGET"
    INPUT_T_NUMBER = "INPUT_T_NUMBER"
    CHECK_TRANSITIONAL_80 = "CHECK_TRANSITIONAL_80"
    UNCHECK_TRANSITIONAL_80 = "UNCHECK_TRANSITIONAL_80"
    INPUT_RECEIPT_DATE = "INPUT_RECEIPT_DATE"
    VERIFY_INVOICE_T = "VERIFY_INVOICE_T"
    ATTACH_TIMESTAMP_EVIDENCE = "ATTACH_TIMESTAMP_EVIDENCE"


@dataclass(frozen=True)
class FeedbackEntry:
    """API に載せるメッセージと提案アクション（§5.2 の error_codes 表記の元になる静的データ）。"""

    message: str
    suggested_action: SuggestedAction


def _entry(message: str, action: SuggestedAction) -> FeedbackEntry:
    return FeedbackEntry(message=message, suggested_action=action)


#: §5.2 の表の全エラーコードを覆う対応表（網羅性は test_stage2_feedback で固定する）
FEEDBACK_BY_CODE: Final[Mapping[RuleCode, FeedbackEntry]] = {
    # R-1 画像・OCR 不備
    RuleCode.IMAGE_MISSING: _entry(
        "原本が添付されていません。領収書（画像・PDF）をアップロードしてください。",
        SuggestedAction.UPLOAD_ORIGINAL,
    ),
    RuleCode.IMAGE_LOW_RESOLUTION: _entry(
        "解像度が低く、文字が判読できません。同じ大きさでよいので撮り直してください。",
        SuggestedAction.RETAKE_PHOTO,
    ),
    RuleCode.IMAGE_BLUR: _entry(
        "ピントがぼえています。手振れを解消して、まぶしくない照明で撮り直してください。",
        SuggestedAction.RETAKE_PHOTO,
    ),
    RuleCode.IMAGE_CROP_EDGE: _entry(
        "領収書の端が写真から切れています。周囲に余白ができるように撮り直してください。",
        SuggestedAction.RETAKE_PHOTO,
    ),
    RuleCode.OCR_FIELD_EXTRACT: _entry(
        "項目を取り出せませんでした。文字入力できる PDF か、手入力に切り替えてください。",
        SuggestedAction.REUPLOAD_PDF_OR_INPUT,
    ),
    RuleCode.RECEIPT_FILE_UNREADABLE: _entry(
        "ファイルを読み取れませんでした。もう一度アップロードし直してください。",
        SuggestedAction.REUPLOAD_FILE,
    ),
    # R-2 使途・目的の欠落
    RuleCode.PURPOSE_EMPTY: _entry(
        "何にいくら使ったか（目的）が入力されていません。",
        SuggestedAction.INPUT_PURPOSE_TEXT,
    ),
    RuleCode.PURPOSE_TOO_SHORT: _entry(
        "目的が短すぎます。相手先・用件がわかるように一文で入力してください。",
        SuggestedAction.INPUT_PURPOSE_TEXT,
    ),
    RuleCode.PURPOSE_NO_SPECIFIC_TERM: _entry(
        "目的に具体的な語が見当たりません。相手先・用件（会食・会合・出張・会議費など）を加えてください。",
        SuggestedAction.INPUT_PURPOSE_TEXT,
    ),
    # R-3 同席者・取引先
    RuleCode.ATTENDEE_COUNT_MISSING: _entry(
        "同席した人数（社内・社外）が入力されていません。",
        SuggestedAction.INPUT_ATTENDEE_COUNT,
    ),
    RuleCode.MISSING_CLIENT_INFO: _entry(
        "社外の方がいるのに会社名が入力されていません。",
        SuggestedAction.INPUT_CLIENT_NAME,
    ),
    RuleCode.ATTENDEE_NAMES_REQUIRED: _entry(
        "この金額の飲食代は、同席した方の氏名入力が必要です。",
        SuggestedAction.INPUT_ATTENDEE_NAMES,
    ),
    RuleCode.EXTERNAL_RATIO_UNKNOWN: _entry(
        "社外と社内の区別が確認できないため、接待の内容を確認できません。",
        SuggestedAction.INPUT_ATTENDEE_RATIO,
    ),
    # R-4 数値整合
    RuleCode.TAX_CALC_MISMATCH: _entry(
        "税抜・消費税・税込の合計が合いません。内訳を確認してください。",
        SuggestedAction.RECHECK_AMOUNT_BREAKDOWN,
    ),
    RuleCode.TAX_RATE_MISMATCH: _entry(
        "税率が登録した科目の想定と違います。税率または科目を選び直してください。",
        SuggestedAction.SELECT_TAX_RATE,
    ),
    RuleCode.TAX_AMOUNT_FLOOR_MISMATCH: _entry(
        "消費税額が計算結果（1 円未満は切り捨て）と一致しません。"
        "計算値に合わせて入力してください。",
        SuggestedAction.RECALCULATE_TAX_FLOOR,
    ),
    RuleCode.RECEIPT_EXPIRED: _entry(
        "この領収書は申請期限を過ぎています。経理へ相談する場合を除き、期限内にご提出ください。",
        SuggestedAction.SUBMIT_WITHIN_DEADLINE,
    ),
    RuleCode.CLAIM_TOTAL_MISMATCH: _entry(
        "伝票の合計額と明細の合計が一致しません。",
        SuggestedAction.RECHECK_TOTAL_AMOUNT,
    ),
    RuleCode.DUPLICATE_RECEIPT: _entry(
        "すでに登録済みの領収書と同一です（二重登録の可能性があります）。",
        SuggestedAction.REMOVE_DUPLICATE,
    ),
    RuleCode.DUPLICATE_SUSPECT: _entry(
        "同じ支払先・日付・金額の登録があります。二重でないかご確認ください。",
        SuggestedAction.CONFIRM_DUPLICATE,
    ),
    # R-5 規程上限・事前申請・予算枠
    RuleCode.HOTEL_LIMIT_EXCEEDED: _entry(
        "宿泊代の上限（1 泊あたり、朝食代を除いた額）を超えています。",
        SuggestedAction.REDUCE_HOTEL_OR_SUBMIT_PRE_APPROVAL,
    ),
    RuleCode.HOTEL_ITEMIZATION_REQUIRED: _entry(
        "宿泊代は泊数と朝食代の内訳の入力が必要です。",
        SuggestedAction.INPUT_STAY_DETAIL,
    ),
    RuleCode.HOTEL_BREAKFAST_UNCLASSIFIED: _entry(
        "朝食代の内訳が入力されていません（上限判定に必要なため）。",
        SuggestedAction.INPUT_BREAKF_AMOUNT,
    ),
    RuleCode.ENTERTAIN_PER_PERSON_EXCEEDED: _entry(
        "1 人あたり基準額を超えています。同席者の人数と金額をご確認ください。",
        SuggestedAction.CONFIRM_ATTENDEE_COUNT,
    ),
    RuleCode.PRE_APPROVAL_REQUIRED: _entry(
        "この金額は事前申請が必要です。事前申請番号を入力するか、先に事前申請をご提出ください。",
        SuggestedAction.SUBMIT_PRE_APPROVAL,
    ),
    RuleCode.PRE_APPROVAL_EXPIRED: _entry(
        "事前申請の有効期間外です。期間と金額をご確認ください。",
        SuggestedAction.RESELECT_PRE_APPROVAL,
    ),
    RuleCode.PRE_APPROVAL_AMOUNT_EXCEEDED: _entry(
        "事前申請の特例金額を超えています。",
        SuggestedAction.REDUCE_AMOUNT_OR_EXTEND_PRE_APPROVAL,
    ),
    RuleCode.BUDGET_QUOTA_EXCEEDED: _entry(
        "予算枠（モック）を超えています。部門の予算状況をご確認ください。",
        SuggestedAction.CONFIRM_BUDGET,
    ),
    # R-6 電帳法要件チェック（模し）
    RuleCode.INVOICE_T_INVALID: _entry(
        "T 番号が国税庁（モック）で有効と確認できませんでした。"
        "80% 経過措置にチェックを入れてください",
        SuggestedAction.CHECK_TRANSITIONAL_80,
    ),
    RuleCode.INVOICE_T_MISSING_FOR_TAX_CREDIT: _entry(
        "税額控除には T 番号が必要です。未取得の場合は 80% 経過措置の確認をお願いします。",
        SuggestedAction.CHECK_TRANSITIONAL_80,
    ),
    RuleCode.TRANSITIONAL_80_MISUSE: _entry(
        "登録済みの適格請求書に 80% 経過措置は使えません。チェックを外してください。",
        SuggestedAction.UNCHECK_TRANSITIONAL_80,
    ),
    RuleCode.ORIGINAL_IMAGE_REQUIRED: _entry(
        "保存が必要な原本が添付されていません。",
        SuggestedAction.UPLOAD_ORIGINAL,
    ),
    RuleCode.RECEIPT_DATE_MISSING: _entry(
        "領収書の日付が入力されていません。",
        SuggestedAction.INPUT_RECEIPT_DATE,
    ),
    RuleCode.INVOICE_STATUS_UNVERIFIED: _entry(
        "T 番号の確認結果が未取得のままです。確認してからご提出ください。",
        SuggestedAction.VERIFY_INVOICE_T,
    ),
    RuleCode.TIMESTAMP_REQUIRED: _entry(
        "タイムスタンプの証跡がありません。電子保存の条件をご確認ください。",
        SuggestedAction.ATTACH_TIMESTAMP_EVIDENCE,
    ),
}


def feedback_for(error_code: RuleCode) -> FeedbackEntry:
    """対応表の 1 件を返す（対応の無い語は `KeyError` とする。既定値を黙って作らない。§5.4）。"""
    return FEEDBACK_BY_CODE[error_code]


def missing_feedback_codes() -> tuple[RuleCode, ...]:
    """網羅性検査用: 対応表に無いエラーコードを返す（常に空でなければならない）。"""
    return tuple(code for code in ALL_RULE_CODES if code not in FEEDBACK_BY_CODE)


def format_findings(results: Sequence[RuleResult]) -> list[dict[str, str]]:
    """ルール判定を §6.3 の `blocking` / `warnings` の形へ整える（静的な表だけを引く。LLM 不使用）。

    §6.3 の応答例とおなじキー（`error_code` / `field` / `group` / `message` /
    `suggested_action`）だけを出す。BLOCK か WARN かは配列の位置が示すため、`level` は載せない。
    """
    findings: list[dict[str, str]] = []
    for result in results:
        entry = feedback_for(result.error_code)
        findings.append(
            {
                "error_code": result.error_code.value,
                "field": result.field,
                "group": result.group.value,
                "message": entry.message,
                "suggested_action": entry.suggested_action.value,
            }
        )
    return findings
