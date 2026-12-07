"""PII マスキングの**単一の正**（設計書 §5.1 / NFR-S2 / `.agents/07-security.md` §2）。

他モジュールに正規表現を書かない。層 1（保存・表示の前）と層 2（AI 送信の前）は
**同じ関数**を使う（層 2 は層 1 を通った本文をもう一度この関数に通す。
同じ規則が二度適用されても結果は変わらない）。

## 対象とトークン（設計書 §5.1 の表）

| 対象 | トークン |
| :--- | :--- |
| クレジットカード番号（13〜16 桁・下 4 桁表記を含む） | `[MASKED_CARD]` |
| 個人電話・携帯（`090-XXXX-XXXX` 等） | `[MASKED_PHONE]` |
| 個人メール（RFC 形式） | `[MASKED_EMAIL]` |
| 個人氏名（ユーザーマスタの `display_name` 辞書） | `[MASKED_PERSON]` |
| 日付の一部（生年月日らしき値。文脈付きのみ） | `[MASKED_DATE]` |

- **会社名・部署名・勘定科目名などのマスタ語は置換しない**（判定の文脈を落とさないため。§5.1）。
- 辞書に無い個人名（同席者の別表記など）は**検出できない**。検出できないものを黙って
  「安全」と数えないための下限は Stage 2 の `ERR_ATTENDEE_NAMES_REQUIRED`（R-3）と
  Stage 4 の RED 寄与（fail-closed）に置く。`masking.py` は推測で語を削らない（§5.1・§7 §2）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final

MASKED_CARD: Final[str] = "[MASKED_CARD]"
MASKED_PHONE: Final[str] = "[MASKED_PHONE]"
MASKED_EMAIL: Final[str] = "[MASKED_EMAIL]"
MASKED_PERSON: Final[str] = "[MASKED_PERSON]"
MASKED_DATE: Final[str] = "[MASKED_DATE]"

#: 置換トークン一覧（網羅性の検査に使う）
MASK_TOKENS: Final[tuple[str, ...]] = (
    MASKED_CARD,
    MASKED_PHONE,
    MASKED_EMAIL,
    MASKED_PERSON,
    MASKED_DATE,
)

# クレジットカード: 13〜16 桁（スペース・ハイフン区切りを許す）と下 4 桁表記（`*` / `＊` 付き）。
# 先頭に文字が続く語（=`T` + 13 桁の登録番号）はカードとして見ない（§4.3 の書式。PII ではない）。
_CARD_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"(?<![A-Za-z0-9])(?:\d[ \-]{0,1}){12,15}\d"),
    re.compile(r"[＊*]{2,4}(?:[ \-]?[＊*]{2,4}){1,3}[ \-]?\d{3,4}"),
)

# 電話: 携帯（070/080/090）と市外番号（0XX-XXXX-XXXX など）。
_PHONE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?<!\d)0[5789]0[-\s]?\d{4}[-\s]?\d{4}(?!\d)"
    r"|(?<!\d)0\d{1,3}[-\s]?\d{2,4}[-\s]?\d{4}(?!\d)"
)

# メール: RFC 形式の簡易検査（メールアドレスらしい語だけを置換する）。
_EMAIL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
)

# 生年月日: ラベル（脈）があるときだけ値を消す（§5.1「脈付きのみ」）。
_BIRTH_DATE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(生年月日|生年月|生年|生月日|生後)[^\d\n]{0,4}"
    r"(\d{2,4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*日?"
)

# 辞書名を敬称付きで拾うための接尾辞（表記ゆれの吸収下限。ここで語を推測追加はしない）。
_PERSON_HONORIFICS: Final[tuple[str, ...]] = ("様", "さん", "氏", "くん", "君")

#: 名前断片として扱う最小長（1 文字検索は誤爆が大きいため使わない）
_MIN_NAME_PART_LENGTH: Final[int] = 2

_KIND_TO_REPLACEMENT: Final[dict[str, str]] = {
    "card": MASKED_CARD,
    "phone": MASKED_PHONE,
    "email": MASKED_EMAIL,
    "person": MASKED_PERSON,
    "birth_date": MASKED_DATE,
}


@dataclass(frozen=True)
class MaskingResult:
    """マスキング適用結果。`masked_text` だけが UI・DB・LLM に送れる本文である。"""

    masked_text: str
    #: 置換したトークン種別ごとの件数（決定論の検査・件数検査に使う）
    applied: dict[str, int] = field(default_factory=dict)

    @property
    def masked_token_count(self) -> int:
        """置換総数（0 件なら「伏せる情報が無かった」ことの決定的な証拠になる）。"""
        return sum(self.applied.values())


def person_name_dictionary(display_names: Iterable[str]) -> tuple[str, ...]:
    """`users.display_name` から個人名の検索辞書を組み立てる（§5.1 の名辞書の正）。

    「山田 太郎」のような表記ゆれ（スペースあり・なし）と、敬称付きの部分一致まで拾う。
    短い断片（1 文字）は検索しない（誤爆を防ぐ。`_MIN_NAME_PART_LENGTH`）。
    """
    candidates: dict[str, None] = {}
    for display_name in display_names:
        name = display_name.strip()
        if not name:
            continue
        for variant in _name_variants(name):
            candidates.setdefault(variant, None)
    # 長い語から先に置換する（短い語が先に勝って取りこぼすのを防ぐ）
    return tuple(sorted(candidates, key=lambda item: (-len(item), item)))


def _name_variants(name: str) -> tuple[str, ...]:
    """検索語の候補（表記ゆれ）を作る。会社名・部署名などのマスタ語はここへ入れない。

    表記ゆれの作り方は `display_name` の表記（スペース区切り）を正とする（§4.1）。
    「山田 太郎」→ 素値 / 空白除去 / 姓・名それぞれ + 敬称、を作る。
    """
    variants: list[str] = []
    compact = "".join(name.split())
    for candidate in (name, compact):
        if len(candidate) >= _MIN_NAME_PART_LENGTH:
            variants.append(candidate)
    for part in name.split():
        if len(part) < _MIN_NAME_PART_LENGTH:
            continue
        variants.append(part)
        for honorific in _PERSON_HONORIFICS:
            variants.append(f"{part}{honorific}")
    return tuple(dict.fromkeys(variants))


def _person_pattern(person_names: Iterable[str]) -> re.Pattern[str] | None:
    """名前辞書から結合正規表現を作る（辞書が空なら一致する語は無い＝None を返す）。"""
    names = [name for name in person_names if name]
    if not names:
        return None
    ordered = sorted(dict.fromkeys(names), key=lambda item: (-len(item), item))
    return re.compile("|".join(re.escape(name) for name in ordered))


def mask_text(text: str, *, person_names: Iterable[str] = ()) -> MaskingResult:
    """層 1（保存・表示の前）のマスキング。設計書 §5.1 の表を上から順に適用する。

    `person_names` は `person_name_dictionary()` で組み立てた辞書（`users.display_name` が正）。
    置換後の本文だけを返す。元の生テキスト（`raw_ocr_text`）を戻り値に含めない。
    """
    remaining = text
    applied: dict[str, int] = {}

    def apply(kind: str, pattern: re.Pattern[str] | None, value: str) -> None:
        nonlocal remaining
        if pattern is None:
            return
        replaced, count = pattern.subn(_KIND_TO_REPLACEMENT[kind], value)
        if count:
            applied[kind] = applied.get(kind, 0) + count
        remaining = replaced

    # 順序が重要: 先にカードを潰してからでないと、電話番号の一部と混ざって二重置換になる。
    for card_pattern in _CARD_PATTERNS:
        apply("card", card_pattern, remaining)
    apply("birth_date", _BIRTH_DATE_PATTERN, remaining)
    apply("person", _person_pattern(person_names), remaining)
    apply("email", _EMAIL_PATTERN, remaining)
    apply("phone", _PHONE_PATTERN, remaining)
    return MaskingResult(masked_text=remaining, applied=applied)


def llm_safe_text(text: str, *, person_names: Iterable[str] = ()) -> str:
    """層 2（AI 送信の前）。「層 1 を通った本文だけを送る」という条件を関数でも担保する。

    層 1 を飛ばした入力でも同じ規則で置換するため、結果は常にマスク済みになる。
    （`llm_calls.request_masked` に保存するのはマスク済み本文のみ。§4.12 / §5.5）
    """
    return mask_text(text, person_names=person_names).masked_text
