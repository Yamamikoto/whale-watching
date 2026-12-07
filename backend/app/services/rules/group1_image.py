"""R-1 画像・OCR 不備（設計書 §5.2 の表の R-1 / §5.1 の手順 1〜3）。純粋関数。

扱うコード:

- `ERR_IMAGE_MISSING`（BLOCK）= 原本が参照されていない
- `ERR_IMAGE_LOW_RESOLUTION`（BLOCK）= 短辺が `IMAGE_MIN_DIMENSION` 未満
- `ERR_IMAGE_BLUR`（BLOCK）= `blur_score` が `IMAGE_BLUR_MIN` 未満
- `ERR_IMAGE_CROP_EDGE`（**WARN**）= 端切れ。差戻しにはしない（§8.2 C3-03）
- `ERR_OCR_FIELD_EXTRACT`（BLOCK）= OCR で項目を取り出せない（テキストなし PDF を含む。C3-07）
- `ERR_RECEIPT_FILE_UNREADABLE`（BLOCK）= 読み取れない・プロパティが記録できない

境界値は `app.constants` からのみ読む（D4-19）。DB 参照・副作用を持たない。
"""

from __future__ import annotations

from app.constants import IMAGE_BLUR_MIN, IMAGE_MIN_DIMENSION, QualityStatus
from app.services.rules import (
    ITEM_FIELD_RECEIPT_FILE_ID,
    ReceiptFileState,
    RuleCode,
    RuleEvaluationInput,
    RuleGroup,
    RuleLevel,
    RuleResult,
    find_receipt_file,
    item_field,
)

_GROUP = RuleGroup.R1_IMAGE
_IMAGE_MIME_PREFIX = "image/"
_PDF_MIME_SUFFIX = "pdf"


def _is_image(mime_type: str) -> bool:
    return mime_type.startswith(_IMAGE_MIME_PREFIX)


def _is_pdf(mime_type: str) -> bool:
    return mime_type.endswith(_PDF_MIME_SUFFIX)


def _is_unreadable(state: ReceiptFileState) -> bool:
    """プロパティが記録できない＝解析に失敗した原本（§4.4 の NULL は「読めない」の意味）。"""
    if not state.sha256:
        return True
    if _is_image(state.mime_type):
        return state.image_width is None or state.image_height is None
    if _is_pdf(state.mime_type):
        # 解析結果（テキストの有無）が記録されていない PDF は、解析不能と同じ側に倒す（fail-closed）
        return state.pdf_text_present is None
    # 想定外の MIME は「読めることを確認できない」ので BLOCK 側へ寄せる
    return True


def _low_resolution(state: ReceiptFileState) -> bool:
    """短辺が最低寸法を満たさない（§5.1 の境界値。§5.2 R-1 `ERR_IMAGE_LOW_RESOLUTION`）。"""
    if not _is_image(state.mime_type) or not _has_dimensions(state):
        return False
    short_side = min(int(state.image_width or 0), int(state.image_height or 0))
    return short_side < IMAGE_MIN_DIMENSION


def _has_dimensions(state: ReceiptFileState) -> bool:
    return state.image_width is not None and state.image_height is not None


def _is_blurred(state: ReceiptFileState) -> bool:
    """Laplacian 分散が最低値未満（§5.1 の境界値。§5.2 R-1 `ERR_IMAGE_BLUR`）。"""
    if not _is_image(state.mime_type) or state.blur_score is None:
        return False
    return state.blur_score < IMAGE_BLUR_MIN


def _ocr_extraction_failed(state: ReceiptFileState) -> bool:
    """テキストなしスキャンの PDF（§5.1。C3-07 は OCR 失敗として扱う）。"""
    return _is_pdf(state.mime_type) and state.pdf_text_present is False


def _evaluate_file(*, state: ReceiptFileState, field_path: str) -> list[RuleResult]:
    """1 件の原本プロパティから R-1 の判定を組み立てる（§5.2 の表に挙げた順）。"""
    found: list[RuleResult] = []

    def add(error_code: RuleCode, level: RuleLevel, **details: object) -> None:
        found.append(
            RuleResult(
                error_code=error_code,
                level=level,
                group=_GROUP,
                field=field_path,
                details=dict(details),
            )
        )

    # 記録できない原本は理由を問わず BLOCK にする。ここで PASS にしない（§5.1 の手順 2）
    if _is_unreadable(state):
        add(RuleCode.RECEIPT_FILE_UNREADABLE, RuleLevel.BLOCK)
        return found

    if _low_resolution(state):
        add(
            RuleCode.IMAGE_LOW_RESOLUTION,
            RuleLevel.BLOCK,
            image_width=state.image_width,
            image_height=state.image_height,
        )
    elif _is_blurred(state):
        add(
            RuleCode.IMAGE_BLUR,
            RuleLevel.BLOCK,
            blur_score=state.blur_score,
        )

    # 端切れは WARN。低解像度・ぼやけとは別枠で評価する（C3-03: 差戻しにしない）
    if state.crop_edge_flag is True:
        add(RuleCode.IMAGE_CROP_EDGE, RuleLevel.WARN)

    if _ocr_extraction_failed(state):
        add(RuleCode.OCR_FIELD_EXTRACT, RuleLevel.BLOCK)

    # 品質判定そのものが FAIL（理由が状態として残っている場合）も取り出し不能に寄せる
    if state.quality_status == QualityStatus.FAIL.value and not found:
        add(RuleCode.RECEIPT_FILE_UNREADABLE, RuleLevel.BLOCK)
    return found


def evaluate(inputs: RuleEvaluationInput) -> tuple[RuleResult, ...]:
    """R-1 を評価する（§5.2 の評価順では最初に走る群。BLOCK が出たら他は評価しない）。"""
    results: list[RuleResult] = []
    for item in inputs.items:
        field_path = item_field(item.index, ITEM_FIELD_RECEIPT_FILE_ID)
        state = find_receipt_file(inputs, item)
        if state is None:
            results.append(
                RuleResult(
                    error_code=RuleCode.IMAGE_MISSING,
                    level=RuleLevel.BLOCK,
                    group=_GROUP,
                    field=field_path,
                )
            )
            continue
        results.extend(_evaluate_file(state=state, field_path=field_path))
    return tuple(results)
