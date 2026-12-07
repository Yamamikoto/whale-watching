"""Stage 1: 画像検証・モック OCR・PII マスキング（設計書 §5.1 / §6.2）。

**決定的であること**（§5.1 の見出し）がいちばんの要件なので、外部の乱数・時刻・DB 参照は
使わない。入力が同じなら同じ結果を返す（実行日の時計にも依存させない）。

処理順も §5.1 とおなじにする（OCR 生成 → マスキング → `masked_ocr_text`）。

1. SHA-256 と重複検知（API 側。§5.1 手順 1）
2. 画像プロパティの抽出と `quality_status` 判定（§5.1 手順 2。`FAIL` は 422 で拒否）
3. モック OCR の生成（§5.1 手順 3。`ocr_source = MOCK` / 実 OCR ではない旨をメタに持つ）
4. PII マスキング（§5.1 手順 4。`masking.py` が唯一の正）

**`raw_ocr_text` は返さない**（§5.1・§6.2）。`OcrOutcome` はマスク済みテキストと抽出値だけを持つ。
境界値は `app.constants` からのみ読む（`IMAGE_MIN_DIMENSION` / `IMAGE_BLUR_MIN`）。
"""

from __future__ import annotations

import hashlib
import io
import re
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Final

from PIL import Image

from app.constants import (
    IMAGE_BLUR_MIN,
    IMAGE_BLUR_PROBE_MAX_DIMENSION,
    IMAGE_DECODE_MAX_PIXELS,
    IMAGE_EDGE_CONTENT_MIN_VARIANCE,
    IMAGE_EDGE_MARGIN_PX,
    IMAGE_MIN_DIMENSION,
    INVOICE_T_DIGITS,
    INVOICE_T_PREFIX,
    MOCK_OCR_CONFIDENCE,
    MOCK_OCR_VERSION,
    MOCK_RECEIPT_AMOUNT_SPAN_YEN,
    MOCK_RECEIPT_AMOUNT_UNIT_YEN,
    MOCK_RECEIPT_ANCHOR_ISO_DATE,
    MOCK_RECEIPT_BASE_AMOUNT_YEN,
    MOCK_RECEIPT_DATE_SPAN_DAYS,
    MOCK_RECEIPT_TAX_RATE,
    PDF_STREAM_PREVIEW_MAX_BYTES,
    PERCENT_BASE,
    QUALITY_DETAIL_PDF_TEXT,
    QualityStatus,
)
from app.services.masking import mask_text

# Pillow の安全装置（§6.0(b) の「拡張子と MIME を照合する」と同じ趣旨）。既定値に任せず
# 明示的に設定する。上限超過は DecompressionBombError になり、ここでは PASS にしない。
Image.MAX_IMAGE_PIXELS = IMAGE_DECODE_MAX_PIXELS

_PDF_BEGIN_TEXT: bytes = b"BT"
_PDF_SHOW_TEXT_OPERATORS: tuple[bytes, ...] = (b"Tj", b"TJ", b"'")
#: 圧縮されている可能性のある PDF stream の zlib ヘッダ（§5.1 の「テキスト層を見る」検査で使う）
_ZLIB_HEADERS: tuple[bytes, ...] = (b"\x78\x9c", b"\x78\x01", b"\x78\xda")
#: 展開してよい stream 数（展開しすぎないための上限。定数だけを参照する）
_PDF_STREAM_MAX_COUNT: Final[int] = 32

# §6.2 の 422 details に載せる理由コードと、撮り直しのガイド（UI にそのまま見せる文言）
REASON_TOO_LARGE: str = "too_large"
REASON_UNREADABLE: str = "unreadable"
REASON_LOW_RESOLUTION: str = "low_resolution"
REASON_BLUR: str = "blur"
REASON_CROP_EDGE: str = "crop_edge"
REASON_PDF_NO_TEXT: str = "pdf_no_text"

_GUIDE_TOO_LARGE: str = "ファイルが大きすぎます。6MB 以下に収まるサイズで撮り直してください。"
_GUIDE_UNREADABLE: str = (
    "ファイルを読み取れませんでした。読み込める形式でもう一度アップロードしてください。"
)
_GUIDE_LOW_RESOLUTION: str = (
    "解像度が足りません。文字が判読できる大きさで、同じ構図のまま撮り直してください。"
)
_GUIDE_BLUR: str = "ピントがぼえています。手振れを防ぎ、照明を均一にして撮り直してください。"
_GUIDE_CROP_EDGE: str = "領収書の端が切れています。周囲に余白ができるように撮り直してください。"
_GUIDE_PDF_NO_TEXT: str = (
    "テキストを読み取れない PDF です。文字入力の PDF か、画像として撮り直してください。"
)

#: §5.1 の生成モデル（モック）が「読む」行ラベル（§5.1 の手順 3 の決定的な形）
_LABEL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("receipt_date", re.compile(r"日付[:：]\s*(?P<value>.+)", re.MULTILINE)),
    ("vendor_name", re.compile(r"支払先[:：]\s*(?P<value>.+)", re.MULTILINE)),
    ("amount_excl_tax", re.compile(r"税抜[:：]\s*(?P<value>[0-9,、]+)", re.MULTILINE)),
    ("tax_amount", re.compile(r"消費税[:：]\s*(?P<value>[0-9,、]+)", re.MULTILINE)),
    ("tax_rate", re.compile(r"税率[:：]\s*(?P<value>[0-9]+)", re.MULTILINE)),
    ("amount_incl_tax", re.compile(r"税込[:：]\s*(?P<value>[0-9,、]+)", re.MULTILINE)),
    ("invoice_t_number", re.compile(r"T番号[:：]\s*(?P<value>[A-Za-z0-9]+)", re.MULTILINE)),
    ("card", re.compile(r"カード[:：]\s*(?P<value>.+)", re.MULTILINE)),
)
_DATE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?P<year>[0-9]{4})\D(?P<month>[0-9]{1,2})\D(?P<day>[0-9]{1,2})"
)
_T_NUMBER_PATTERN: Final[re.Pattern[str]] = re.compile(
    rf"{INVOICE_T_PREFIX}[0-9]{{{INVOICE_T_DIGITS}}}"
)

#: モック OCR が見せる社名・氏名・メールアドレス（ダミー語のみ。AGENTS.md の公開禁止原則に従い
#: 実在する会社・人物・連絡先は使わない。会社名はマスタ語なのでマスク対象にしない。§5.1）
_MOCK_VENDOR_WORDS: Final[tuple[str, ...]] = (
    "株式会社テスト商事 新宿店",
    "株式会社サンプルサービス 駅前店",
    "テストホテル新宿別館",
)
_MOCK_PERSON_WORDS: Final[tuple[str, ...]] = ("山田 太郎", "鈴木 花子")
_MOCK_EMAIL_WORDS: Final[tuple[str, ...]] = ("taro@example.invalid", "hanako@example.invalid")
_MOCK_PURPOSE_WORDS: Final[tuple[str, ...]] = ("会食", "打合", "宿泊")


class UnreadableFileError(ValueError):
    """§4.4 に載る前に読めないファイル（§5.2 R-1 `ERR_RECEIPT_FILE_UNREADABLE` の理由）。"""


@dataclass(frozen=True)
class ImageProperties:
    """§4.4 の `image_width` / `blur_score` / `crop_edge_flag` に載せる値そのもの。"""

    image_width: int | None = None
    image_height: int | None = None
    blur_score: float | None = None
    crop_edge_flag: bool | None = None
    #: PDF でテキスト層が検知できたか（§5.1 の `quality_detail` の語。C3-07 で使う）
    pdf_text_present: bool | None = None


@dataclass(frozen=True)
class QualityAssessment:
    """§5.1 手順 2 の判定結果（`quality_status` / `quality_detail` / 撮り直しガイド）。"""

    status: QualityStatus
    detail: Mapping[str, Any]
    #: 422 の `details[]` に載せる (type, message)（§6.2 の「原因と撮り直しガイド」）
    guidance: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class MockOcrFields:
    """モック OCR が「取り出した」項目（§6.2 の `detected_fields` を作る材料）。"""

    vendor_name: str | None = None
    receipt_date: date | None = None
    amount_excl_tax: int | None = None
    tax_amount: int | None = None
    amount_incl_tax: int | None = None
    tax_rate: int | None = None
    invoice_t_number: str | None = None


@dataclass(frozen=True)
class OcrOutcome:
    """マスク済みテキストと抽出値（生テキストは持たない。§5.1 の末尾の規則どおり）。"""

    masked_text: str
    fields: MockOcrFields
    masking_applied: Mapping[str, int] = field(default_factory=dict)

    @property
    def confidence(self) -> float:
        """モック OCR の信頼度は決定的に 1.0（§4.3。`llm_mode` とは無関係な別系統）。"""
        return MOCK_OCR_CONFIDENCE

    @property
    def version(self) -> str:
        return MOCK_OCR_VERSION


# ---------------------------------------------------------------------------
# 手順 2: 画像プロパティの抽出（§5.1）
# ---------------------------------------------------------------------------
def _is_image_mime(mime_type: str) -> bool:
    return mime_type.startswith("image/")


def _is_pdf_mime(mime_type: str) -> bool:
    return mime_type.endswith("pdf")


def _pdf_has_text_operators(payload: bytes) -> bool:
    return _PDF_BEGIN_TEXT in payload and any(
        operator in payload for operator in _PDF_SHOW_TEXT_OPERATORS
    )


def _zlib_streams(data: bytes) -> list[bytes]:
    """圧縮されている PDF の stream を展開して並べる（失敗しても黙って無視する。§5.1）。"""
    found: list[bytes] = []
    for header in _ZLIB_HEADERS:
        start = data.find(header)
        while start != -1 and len(found) < _PDF_STREAM_MAX_COUNT:
            decompressor = zlib.decompressobj()
            try:
                payload = decompressor.decompress(data[start:], PDF_STREAM_PREVIEW_MAX_BYTES)
            except zlib.error:
                payload = b""
            if payload:
                found.append(payload)
            start = data.find(header, start + 1)
    return found


def pdf_contains_text(data: bytes) -> bool:
    """PDF にテキスト層があるか（§5.1 の「テキストなし」検知。C3-07 はここで決める）。

    圧縮された stream も展開して見る。イメージのみのスキャン PDF は `BT` / `Tj` を持たないため
    False になる。
    """
    if _pdf_has_text_operators(data):
        return True
    return any(_pdf_has_text_operators(stream) for stream in _zlib_streams(data))


def _decode_image(data: bytes) -> Image.Image:
    """RGB のビットマップに戻す（§5.1 手順 2。失敗しても例外を返すだけで、PASS にはしない）。"""
    try:
        with Image.open(io.BytesIO(data)) as image:
            return image.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise UnreadableFileError("画像をデコードできませんでした") from exc


def _probe_copy(image: Image.Image) -> Image.Image:
    """評価に使う縮約コピー（§4.4 の原寸ではなく、検査時間が一定になる範囲に寄せる。定数のみ）。"""
    width, height = image.size
    largest = max(width, height)
    if largest <= IMAGE_BLUR_PROBE_MAX_DIMENSION:
        return image
    ratio = IMAGE_BLUR_PROBE_MAX_DIMENSION / largest
    resized = (
        max(1, int(width * ratio)),
        max(1, int(height * ratio)),
    )
    return image.resize(resized, Image.Resampling.BOX)


def _flat_pixel_values(gray: Image.Image) -> list[int]:
    """8 ビットグレー画像の画値を 1 次元で並べる（index 計算に使う取り出し口）。

    Pillow 13 では `getdata()` が非推奨。`get_flattened_data()` を使う。mode L では畳んだ画値の
    ままだが、型のうえでは画像素（タプル）もあり得るので、どちらでも畳み込む。
    """
    values: list[int] = []
    for value in gray.get_flattened_data():
        if isinstance(value, tuple):
            values.extend(int(channel) for channel in value)
        else:
            values.append(int(value))
    return values


def _laplacian_variance(gray: Image.Image) -> float:
    """`blur_score` = Laplacian（フィルタ）の分散（§5.1 の境界値 `IMAGE_BLUR_MIN` と比べる）。"""
    width, height = gray.size
    if width < 3 or height < 3:
        return 0.0
    pixels = _flat_pixel_values(gray)
    values: list[int] = []
    for row in range(1, height - 1):
        offset = row * width
        for column in range(1, width - 1):
            index = offset + column
            neighbors = (
                pixels[index - 1]
                + pixels[index + 1]
                + pixels[index - width]
                + pixels[index + width]
            )
            values.append(neighbors - 4 * pixels[index])
    mean = sum(values) / len(values)
    return sum((value - mean) ** 2 for value in values) / len(values)


def _margin_variance(gray: Image.Image) -> float:
    """端の境界帯（余白とみなす範囲）の画値分散（§5.1 の「端切れ＝余白検出」。）"""
    width, height = gray.size
    band = min(IMAGE_EDGE_MARGIN_PX, width // 2, height // 2)
    if band <= 0:
        return 0.0
    values: list[int] = []
    pixels = _flat_pixel_values(gray)
    for row in range(height):
        on_border = row < band or row >= height - band
        columns = range(width) if on_border else range(band)
        for column in columns:
            values.append(pixels[row * width + column])
    if len(values) <= 1:
        return 0.0
    mean = sum(values) / len(values)
    return sum((value - mean) ** 2 for value in values) / (len(values) - 1)


def analyze_image(data: bytes, *, mime_type: str) -> ImageProperties:
    """§5.1 手順 2（画像プロパティの算出）。読めない場合でもここでは失敗せず、値を返さない。"""
    if _is_pdf_mime(mime_type):
        return ImageProperties(pdf_text_present=pdf_contains_text(data))
    if not _is_image_mime(mime_type):
        return ImageProperties()
    try:
        image = _decode_image(data)
    except UnreadableFileError:
        return ImageProperties()
    width, height = image.size
    probe = _probe_copy(image.convert("L"))
    return ImageProperties(
        image_width=width,
        image_height=height,
        blur_score=_laplacian_variance(probe),
        crop_edge_flag=_margin_variance(probe) >= IMAGE_EDGE_CONTENT_MIN_VARIANCE,
    )


# ---------------------------------------------------------------------------
# 品質判定（§5.1 手順 2の後半。`FAIL` は 422、`WARN` はそのまま受付ける）
# ---------------------------------------------------------------------------
def judge_quality(
    properties: ImageProperties, *, mime_type: str, byte_size: int, max_bytes: int
) -> QualityAssessment:
    """`quality_status` を決める（§5.1 の境界値は `app/constants.py` の `IMAGE_*` のみ）。"""
    reasons: list[tuple[str, str]] = []
    detail: dict[str, Any] = {
        "byte_size": byte_size,
        "image_width": properties.image_width,
        "image_height": properties.image_height,
        "blur_score": properties.blur_score,
        "crop_edge_flag": properties.crop_edge_flag,
        QUALITY_DETAIL_PDF_TEXT: properties.pdf_text_present,
    }

    if byte_size > max_bytes:
        reasons.append((REASON_TOO_LARGE, _GUIDE_TOO_LARGE))
    if properties.pdf_text_present is False:
        reasons.append((REASON_PDF_NO_TEXT, _GUIDE_PDF_NO_TEXT))

    if _is_pdf_mime(mime_type):
        # PDF は寸法・ぼやけの検査対象にしない（テキスト層の有否だけを見る。§5.1）
        return _conclude(reasons, detail)
    if not _is_image_mime(mime_type):
        reasons.append((REASON_UNREADABLE, _GUIDE_UNREADABLE))
        return _conclude(reasons, detail)

    if properties.image_width is None or properties.image_height is None:
        reasons.append((REASON_UNREADABLE, _GUIDE_UNREADABLE))
        return _conclude(reasons, detail)

    short_side = min(int(properties.image_width), int(properties.image_height))
    detail["min_dimension_required"] = IMAGE_MIN_DIMENSION
    if short_side < IMAGE_MIN_DIMENSION:
        reasons.append((REASON_LOW_RESOLUTION, _GUIDE_LOW_RESOLUTION))

    detail["blur_min_required"] = IMAGE_BLUR_MIN
    if properties.blur_score is not None and properties.blur_score < IMAGE_BLUR_MIN:
        reasons.append((REASON_BLUR, _GUIDE_BLUR))

    if properties.crop_edge_flag is True:
        reasons.append((REASON_CROP_EDGE, _GUIDE_CROP_EDGE))
    return _conclude(reasons, detail)


def _conclude(reasons: list[tuple[str, str]], detail: Mapping[str, Any]) -> QualityAssessment:
    """理由の並びから `quality_status` を決める（§5.1 の 3 値判定。C3-03 は FAIL にしない）。"""
    blocking = [entry for entry in reasons if entry[0] != REASON_CROP_EDGE]
    detail_dict = dict(detail)
    detail_dict["reasons"] = [code for code, _message in reasons]
    if blocking:
        return QualityAssessment(
            status=QualityStatus.FAIL,
            detail=detail_dict,
            guidance=tuple(reasons),
        )
    if reasons:
        return QualityAssessment(
            status=QualityStatus.WARN, detail=detail_dict, guidance=tuple(reasons)
        )
    return QualityAssessment(status=QualityStatus.PASS, detail=detail_dict)


# ---------------------------------------------------------------------------
# 手順 3: モック OCR（§5.1。実 OCR ではない旨をメタに持つ / `ocr_source = MOCK`）
# ---------------------------------------------------------------------------
def _clean_int(value: str) -> int | None:
    digits = "".join(character for character in value if character.isdigit())
    return int(digits) if digits else None


def read_ocr_field_values(raw_text: str) -> Mapping[str, str]:
    """ラベル付きテキストから項目の組を取り出す（§5.1 のテスト fixture と同じ形）。"""
    found: dict[str, str] = {}
    for name, pattern in _LABEL_PATTERNS:
        matched = pattern.search(raw_text)
        if matched is not None:
            found[name] = matched.group("value").strip()
    return found


def _parse_jst_date(value: str) -> date | None:
    matched = _DATE_PATTERN.search(value)
    if matched is None:
        return None
    try:
        return date(
            int(matched.group("year")), int(matched.group("month")), int(matched.group("day"))
        )
    except ValueError:
        return None


def parse_mock_ocr_fields(raw_text: str) -> MockOcrFields:
    """モック OCR 用テキストから項目を解析する純粋関数（§5.1 の「テスト可能な純粋関数」）。"""
    values = read_ocr_field_values(raw_text)
    t_number = _T_NUMBER_PATTERN.search(raw_text)
    return MockOcrFields(
        vendor_name=values.get("vendor_name"),
        receipt_date=_parse_jst_date(values.get("receipt_date", "")),
        amount_excl_tax=_clean_int(values.get("amount_excl_tax", "")),
        tax_amount=_clean_int(values.get("tax_amount", "")),
        amount_incl_tax=_clean_int(values.get("amount_incl_tax", "")),
        tax_rate=_clean_int(values.get("tax_rate", "")),
        invoice_t_number=(
            t_number.group(0) if t_number is not None else values.get("invoice_t_number")
        ),
    )


def expected_tax_of(amount_excl_tax: int, tax_rate: int) -> int:
    """「領収書に書いてある」と想定する税額（§5.3(2) と同じ式。1 円未満は切り捨て）。"""
    return amount_excl_tax * tax_rate // PERCENT_BASE


def synthesize_mock_raw_ocr(sha256: str) -> str:
    """アップロードしたファイルから決定的な「モックの領収書テキスト」を作る（§5.1 手順 3）。

    出力はその SHA-256 だけで決まる（同じファイル＝同じ結果になる）。乱数・時刻は使わない。
    日付を決定的にするため、§8.3 のデモ期間に合わせた基準日から定数の範囲だけでずらす。
    """
    digest = hashlib.sha256(sha256.encode("utf-8")).digest()
    seed = int.from_bytes(digest[:4], "big")
    anchor = date.fromisoformat(MOCK_RECEIPT_ANCHOR_ISO_DATE)
    offset_days = seed % (MOCK_RECEIPT_DATE_SPAN_DAYS + 1)
    receipt_day = date.fromordinal(anchor.toordinal() + offset_days)
    amount_excl = (
        MOCK_RECEIPT_BASE_AMOUNT_YEN
        + (seed % MOCK_RECEIPT_AMOUNT_SPAN_YEN) // MOCK_RECEIPT_AMOUNT_UNIT_YEN
        * MOCK_RECEIPT_AMOUNT_UNIT_YEN
    )
    tax_rate = MOCK_RECEIPT_TAX_RATE
    tax_amount = expected_tax_of(amount_excl, tax_rate)
    t_number = INVOICE_T_PREFIX + str(seed % (10**INVOICE_T_DIGITS)).zfill(INVOICE_T_DIGITS)
    person = _MOCK_PERSON_WORDS[seed % len(_MOCK_PERSON_WORDS)]
    amount_incl = amount_excl + tax_amount
    return (
        "領収書（モック）\n"
        f"日付: {receipt_day.year}年{receipt_day.month}月{receipt_day.day}日\n"
        f"支払先: {_MOCK_VENDOR_WORDS[seed % len(_MOCK_VENDOR_WORDS)]}\n"
        f"勘定: {_MOCK_PURPOSE_WORDS[seed % len(_MOCK_PURPOSE_WORDS)]}\n"
        f"税抜: {amount_excl:,}円\n"
        f"消費税: {tax_amount:,}円\n"
        f"税率: {tax_rate}%\n"
        f"税込: {amount_incl:,}円\n"
        f"T番号: {t_number}\n"
        f"カード: ****{seed % 10000:04d}\n"
        f"担当者: {person}\n"
        f"TEL: 090-{1000 + seed % 9000}-{seed % 10000:04d}\n"
        f"MAIL: {_MOCK_EMAIL_WORDS[seed % len(_MOCK_EMAIL_WORDS)]}\n"
    )


def run_mock_ocr(raw_text: str, *, person_names: tuple[str, ...] = ()) -> OcrOutcome:
    """§5.1 の手順 3 → 4（生成したテキストを必ずマスクして返す。生テキストは残さない）。"""
    result = mask_text(raw_text, person_names=person_names)
    fields = parse_mock_ocr_fields(raw_text)
    return OcrOutcome(
        masked_text=result.masked_text,
        fields=_mask_field_values(fields, person_names=person_names),
        masking_applied=dict(result.applied),
    )


def _mask_field_values(fields: MockOcrFields, *, person_names: tuple[str, ...]) -> MockOcrFields:
    """抽出値もマスクする（§5.1 の「そのまま信用しない」。会社名はマスタ語なので変わらない）。"""
    if fields.vendor_name is None:
        return fields
    masked = mask_text(fields.vendor_name, person_names=person_names)
    return MockOcrFields(
        vendor_name=masked.masked_text,
        receipt_date=fields.receipt_date,
        amount_excl_tax=fields.amount_excl_tax,
        tax_amount=fields.tax_amount,
        amount_incl_tax=fields.amount_incl_tax,
        tax_rate=fields.tax_rate,
        invoice_t_number=fields.invoice_t_number,
    )
