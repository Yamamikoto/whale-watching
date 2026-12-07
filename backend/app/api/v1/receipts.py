"""`POST /api/v1/receipts`（設計書 §6.2 / §5.1）。画像受付・品質検証・モック OCR。

- **201**: 新規保存。§6.2 に載った 5 フィールドだけを返す（`detected_fields` に生 OCR は含めない）。
- **200**: 同じ SHA-256 が既にある（「既存の原本を再利用しました」。二重保存しない。§5.1 手順 1）。
- **422 `QUALITY_FAILED`**: 画質検証が `FAIL`（ぼやけ・低解像・端・テキストなし PDF）か、
  読み取れないファイル。`details[]` に原因と**撮り直しガイド**を載せる（§6.2）。
- 書き込み API なので CSRF 必須（§5.8・§8.2 A1-04）。
- LLM は呼ばない（Stage 1 は決定論のみ。§5.1）。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Annotated, Final

import structlog
from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import RECEIPT_ORIGINALS_DIR
from app.constants import (
    ALLOWED_UPLOAD_EXTENSIONS,
    ALLOWED_UPLOAD_MIME_TYPES,
    UPLOAD_MAX_BYTES,
    UPLOAD_READ_CHUNK_BYTES,
    OcrSource,
    QualityStatus,
    RoleCode,
)
from app.db.models import ReceiptFile, ReceiptItem, User
from app.db.session import session_scope
from app.errors import AppError
from app.schemas.receipts import DetectedFields, ReceiptUploadResponse
from app.security.deps import CurrentUser, get_current_user, require_csrf, require_role
from app.services import stage1_ocr
from app.services.masking import person_name_dictionary

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/receipts", tags=["receipts"])

#: 原本を参照できるロール（所有者以外）。レビュー・監査は原本を確認する必要がある。
_READER_ROLES: Final[frozenset[RoleCode]] = frozenset(
    {RoleCode.ACCOUNTING, RoleCode.ADMIN, RoleCode.AUDITOR}
)

#: §6.2 の 422 は決まったメッセージにし、原因と撮り直しガイドは `details[]` に載せる
_QUALITY_FAILED_MESSAGE = "アップロードされた原本を検証できませんでした。撮り直しが必要です。"
#: §4.4 の `storage_path` の語（`data/receipt_originals/<sha 前 2 字>/<sha>.<ext>`）
_STORAGE_RELATIVE_ROOT = "data/receipt_originals"
_PDF_MAGIC: bytes = b"%PDF-"
_PNG_SIGNATURE: bytes = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE: bytes = b"\xff\xd8\xff"
_IMAGE_SIGNATURES: Final[tuple[bytes, ...]] = (_PNG_SIGNATURE, _JPEG_SIGNATURE)
_PDF_MIME: str = "application/pdf"
_PNG_MIME: str = "image/png"
_JPEG_MIME: str = "image/jpeg"


def _quality_failed(details: list[dict[str, str]]) -> AppError:
    return AppError("QUALITY_FAILED", _QUALITY_FAILED_MESSAGE, status_code=422, details=details)


def _detail(message: str, reason: str, *, field_name: str = "file") -> dict[str, str]:
    return {"field": field_name, "message": message, "type": reason}


async def _read_upload_limited(file: UploadFile) -> bytes:
    """上限を超える分は積まない（§4.4 の 6MB 上限。本文をメモリに溜め続けない）。"""
    chunks: list[bytes] = []
    total = 0
    oversize = False
    while True:
        chunk = await file.read(UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > UPLOAD_MAX_BYTES:
            oversize = True
            continue
        chunks.append(chunk)
    if oversize:
        raise _quality_failed(
            [_detail("6MB 以下に収まるサイズでアップロードしてください。", "too_large")]
        )
    return b"".join(chunks)


def _detect_mime(data: bytes, *, declared: str) -> str:
    """拡張子と MIME を信用せず、中身から形式を決める（§6.0(b)「偽装を信用しない」）。"""
    if data.startswith(_PDF_MAGIC):
        return _PDF_MIME
    if data.startswith(_PNG_SIGNATURE):
        return _PNG_MIME
    if data.startswith(_JPEG_SIGNATURE):
        return _JPEG_MIME
    del declared  # 宣言値はここでは決めない（§6.0(b) の方針）
    return ""


def _accept_upload(*, data: bytes, declared_mime: str, filename: str) -> tuple[str, str]:
    """§5.1 の受け付け（形式と大きさ）を通す。品質判定は `stage1_ocr.judge_quality` の側で行う。"""
    if not data:
        raise _quality_failed([_detail("ファイルが空です。", "empty_file")])
    normalized = declared_mime.split(";")[0].strip().lower()
    if normalized not in ALLOWED_UPLOAD_MIME_TYPES:
        raise _quality_failed(
            [_detail("対応していない形式です。JPEG・PNG・PDF を指定してください。", "mime_type")]
        )
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_EXTENSIONS:
        raise _quality_failed([_detail("拡張子が許可されていません。", "extension")])
    detected = _detect_mime(data, declared=normalized)
    if not detected:
        raise _quality_failed([_detail("中身を読み取れる形ではありません。", "content")])
    if _ACCEPTED_MIME_BY_SUFFIX[suffix] != detected:
        raise _quality_failed([_detail("拡張子と中身の形式が一致しません。", "mismatch")])
    return detected, suffix


_ACCEPTED_MIME_BY_SUFFIX: Final[dict[str, str]] = {
    ".jpg": _JPEG_MIME,
    ".jpeg": _JPEG_MIME,
    ".png": _PNG_MIME,
    ".pdf": _PDF_MIME,
}


def _storage_target(sha256: str, extension: str) -> tuple[str, Path]:
    """§4.4 の `storage_path`（Repo 相対の POSIX 表記）と、書くべき絶対パスを返す。"""
    relative = f"{_STORAGE_RELATIVE_ROOT}/{sha256[:2]}/{sha256}{extension}"
    absolute = RECEIPT_ORIGINALS_DIR / sha256[:2] / f"{sha256}{extension}"
    return relative, absolute


def _write_original(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _detected_fields(outcome: stage1_ocr.OcrOutcome) -> DetectedFields:
    """§6.2 の `detected_fields`（マスク済みテキストと、モック OCR のメタだけを作る）。"""
    fields = outcome.fields
    return DetectedFields(
        masked_ocr_text=outcome.masked_text,
        vendor_name=fields.vendor_name,
        receipt_date=fields.receipt_date,
        amount_excl_tax=fields.amount_excl_tax,
        tax_amount=fields.tax_amount,
        amount_incl_tax=fields.amount_incl_tax,
        tax_rate=fields.tax_rate,
        invoice_t_number=fields.invoice_t_number,
        ocr_source=OcrSource.MOCK,
        ocr_version=outcome.version,
        ocr_confidence=outcome.confidence,
        masking_applied=dict(outcome.masking_applied),
    )


async def _person_name_dictionary() -> tuple[str, ...]:
    """§5.1 のとおり、ユーザーマスタの氏名を辞書として使う（DB から読むのは API 側だけ）。"""
    async with session_scope() as db:
        names = await db.scalars(select(User.display_name))
    return person_name_dictionary([str(name) for name in names])


@router.post(
    "",
    response_model=ReceiptUploadResponse,
    status_code=201,
    summary="領収書の画像・PDF を受け付けて品質検証し、モック OCR の結果を返す",
    responses={422: {"description": "QUALITY_FAILED（原因と撮り直しガイドを details に載せる）"}},
)
async def upload_receipt(
    request: Request,
    response: Response,
    file: Annotated[UploadFile, File(description="jpeg/png/pdf ≤6MB（§6.2）")],
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _role: Annotated[
        None, Depends(require_role(RoleCode.APPLICANT, RoleCode.ACCOUNTING, RoleCode.ADMIN))
    ],
    purpose_hint: Annotated[
        str | None, Form(description="使途のメモ（Stage 1 では使わない）")
    ] = None,
) -> ReceiptUploadResponse:
    """§6.2 の受付。同じ SHA-256 があれば保存せず既存を 200 で返す（§5.1 手順 1）。"""
    del purpose_hint  # Stage 1 は使途を見ない（M3/M4 の受け口として受け付けるだけ）
    data = await _read_upload_limited(file)
    mime_type, extension = _accept_upload(
        data=data, declared_mime=str(file.content_type or ""), filename=str(file.filename or "")
    )
    sha256 = hashlib.sha256(data).hexdigest()

    properties = stage1_ocr.analyze_image(data, mime_type=mime_type)
    assessment = stage1_ocr.judge_quality(
        properties, mime_type=mime_type, byte_size=len(data), max_bytes=UPLOAD_MAX_BYTES
    )
    if assessment.status is QualityStatus.FAIL:
        logger.info(
            "receipt upload rejected by quality check",
            trace_id=getattr(request.state, "trace_id", None),
            reason_count=len(assessment.guidance),
        )
        raise _quality_failed(
            [_detail(message, reason) for reason, message in assessment.guidance]
            or [_detail(_QUALITY_FAILED_MESSAGE, "quality_failed")]
        )

    person_names = await _person_name_dictionary()
    outcome = stage1_ocr.run_mock_ocr(
        stage1_ocr.synthesize_mock_raw_ocr(sha256), person_names=person_names
    )

    async with session_scope() as db:
        existing = await db.scalar(select(ReceiptFile).where(ReceiptFile.sha256 == sha256))
        if existing is not None:
            return _reuse_response(
                existing=existing,
                assessment=assessment,
                response=response,
                owner_user_id=user.user_id,
                person_names=person_names,
            )
        relative_path, absolute_path = _storage_target(sha256, extension)
        _write_original(absolute_path, data)
        row = ReceiptFile(
            sha256=sha256,
            owner_user_id=user.user_id,
            storage_path=relative_path,
            mime_type=mime_type,
            byte_size=len(data),
            image_width=properties.image_width,
            image_height=properties.image_height,
            blur_score=properties.blur_score,
            crop_edge_flag=properties.crop_edge_flag,
            quality_status=assessment.status.value,
            quality_detail=dict(assessment.detail),
            ocr_source=OcrSource.MOCK.value,
        )
        db.add(row)
        try:
            await db.flush()
        except IntegrityError:
            # 同時に同じ SHA-256 が来たら二重保存しない（§5.1 手順 1）。既存の方へ寄せる。
            raced = await db.scalar(select(ReceiptFile).where(ReceiptFile.sha256 == sha256))
            if raced is None:
                raise
            logger.info("receipt race detected", trace_id=getattr(request.state, "trace_id", None))
            response.status_code = 200
            return _build_response(
                receipt_file_id=int(raced.id),
                sha256=str(raced.sha256),
                assessment=assessment,
                detected=None,
            )
        new_id = int(row.id)

    return _build_response(
        receipt_file_id=new_id,
        sha256=sha256,
        assessment=assessment,
        detected=_detected_fields(outcome),
    )


def _reuse_response(
    *,
    existing: ReceiptFile,
    assessment: stage1_ocr.QualityAssessment,
    response: Response,
    owner_user_id: int,
    person_names: tuple[str, ...],
) -> ReceiptUploadResponse:
    """§6.2 の 200（既存の原本を再利用）。**自分以外**のときは `detected_fields` を省略する。"""
    response.status_code = 200
    detected: DetectedFields | None = None
    if int(existing.owner_user_id) == int(owner_user_id):
        outcome = stage1_ocr.run_mock_ocr(
            stage1_ocr.synthesize_mock_raw_ocr(str(existing.sha256)), person_names=person_names
        )
        detected = _detected_fields(outcome)
    return _build_response(
        receipt_file_id=int(existing.id),
        sha256=str(existing.sha256),
        assessment=assessment,
        detected=detected,
    )


def _build_response(
    *,
    receipt_file_id: int,
    sha256: str,
    assessment: stage1_ocr.QualityAssessment,
    detected: DetectedFields | None,
) -> ReceiptUploadResponse:
    """新規保存でも再利用でも、応答の形は同じにする（§6.2「同じ画面を見せる」）。"""
    return ReceiptUploadResponse(
        receipt_file_id=receipt_file_id,
        sha256=sha256,
        quality_status=assessment.status.value,
        quality_detail=dict(assessment.detail),
        detected_fields=detected,
    )


@router.delete(
    "/{receipt_id}",
    status_code=204,
    summary="アップロード済みの原本を取り消す（所有者・未使用のみ）",
    responses={
        403: {"description": "所有者以外は削除できない"},
        404: {"description": "原本が見つからない"},
        409: {"description": "伝票で使用中のため削除できない"},
    },
)
async def delete_receipt(
    request: Request,
    receipt_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    _csrf: Annotated[None, Depends(require_csrf)],
    _role: Annotated[
        None, Depends(require_role(RoleCode.APPLICANT, RoleCode.ACCOUNTING, RoleCode.ADMIN))
    ],
) -> Response:
    """アップロード済みの原本を取り消す（提出前の誤アップロード対策）。

    - **204**: 所有者本人かつ未使用（`receipt_items` から参照されていない）なら、
      DB 行と実ファイルを削除する。
    - **403**: 所有者以外。
    - **404**: 存在しない。
    - **409**: 伝票で使用中（`receipt_items.receipt_file_id` が参照している）。
    """
    async with session_scope() as db:
        row = await db.get(ReceiptFile, receipt_id)
        if row is None:
            raise AppError("NOT_FOUND", "対象の原本が見つかりません。", status_code=404)
        if int(row.owner_user_id) != int(user.user_id):
            logger.info(
                "receipt delete forbidden",
                trace_id=getattr(request.state, "trace_id", None),
                receipt_id=receipt_id,
            )
            raise AppError("FORBIDDEN", "この原本を削除する権限がありません。", status_code=403)
        in_use = await db.scalar(
            select(ReceiptItem.id).where(ReceiptItem.receipt_file_id == receipt_id).limit(1)
        )
        if in_use is not None:
            raise AppError(
                "RECEIPT_IN_USE",
                "この原本は伝票で使用中のため削除できません。",
                status_code=409,
            )
        sha256 = str(row.sha256)
        filename = Path(str(row.storage_path)).name
        await db.delete(row)

    # 実ファイルは DB のコミット後に消す（消せなくても DB 行の削除は成立させる）。
    root = RECEIPT_ORIGINALS_DIR.resolve()
    target = (RECEIPT_ORIGINALS_DIR / sha256[:2] / filename).resolve()
    if root == target.parent or root in target.parents:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "receipt file delete failed",
                trace_id=getattr(request.state, "trace_id", None),
                receipt_id=receipt_id,
            )
    return Response(status_code=204)


@router.get(
    "/{receipt_id}/content",
    summary="原本バイナリを返す（所有者・レビュー担当・監査）",
    responses={
        403: {"description": "参照権限がない"},
        404: {"description": "原本または保存ファイルが見つからない"},
    },
)
async def get_receipt_content(
    request: Request,
    receipt_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> FileResponse:
    """§6.0(e) の原本バイナリ配信。

    - 所有者本人、または ACCOUNTING / ADMIN / AUDITOR が参照できる。
    - `Content-Type` は保存時の MIME、`Cache-Control: no-store`（PII をキャッシュさせない）。
    - DB の `storage_path` と実ファイルが一致しない場合は 404（判定は継続できる）。
    """
    async with session_scope() as db:
        row = await db.get(ReceiptFile, receipt_id)
        if row is None:
            raise AppError("NOT_FOUND", "対象の原本が見つかりません。", status_code=404)
        if int(row.owner_user_id) != int(user.user_id) and user.role_code not in _READER_ROLES:
            raise AppError("FORBIDDEN", "この原本を参照する権限がありません。", status_code=403)
        sha256 = str(row.sha256)
        mime_type = str(row.mime_type)
        storage_name = Path(str(row.storage_path)).name

    root = RECEIPT_ORIGINALS_DIR.resolve()
    target = (RECEIPT_ORIGINALS_DIR / sha256[:2] / storage_name).resolve()
    if not (root == target.parent or root in target.parents) or not target.is_file():
        logger.warning(
            "receipt content missing",
            trace_id=getattr(request.state, "trace_id", None),
            receipt_id=receipt_id,
        )
        raise AppError(
            "RECEIPT_FILE_MISSING",
            "原本ファイルが見つかりません。",
            status_code=404,
        )
    suffix = target.suffix or ""
    return FileResponse(
        target,
        media_type=mime_type,
        filename=f"receipt-{receipt_id}{suffix}",
        content_disposition_type="inline",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
