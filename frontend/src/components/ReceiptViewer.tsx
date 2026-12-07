"use client";

/**
 * 原本ビューア（設計書 §7.3「原本と OCR（マスク済み）: 画像はクリックでモーダル（ズーム可）」、
 * §7.2「サムネイル + SHA-256 の先頭 16 桁」、§7.5「原本ファイルがない・参照不可のときは
 * §3.4 の文言で『原本表示不可』を明示する（プレースホルダにしない）」）。
 *
 * - 配信 URL は §6.1 の `/receipts/{id}/content`。
 *   読み込みに失敗したときは理由つきで「原本表示不可」を出し、再読込を用意する。
 * - モック OCR のラベルは常時出す（§7.2・§7.3）。生 OCR は表示しない（ADR-03）。
 * - 色・余白はトークンのクラスだけを使う。
 */

import { useEffect, useState } from "react";
import { FileWarning, ImageOff, Maximize2, RefreshCw, X } from "lucide-react";

import { formatHash } from "@/lib/format";
import { tokens } from "@/lib/design-tokens";
import type { ReceiptFileMeta } from "@/lib/types";
import { CopyToClipboard } from "./StateError";

const OCR_LABEL: Record<string, string> = {
  MOCK: "デモデータ（モック OCR）",
  MOCK_PLUS_MANUAL: "デモデータ（モック OCR + 人手修正）",
  REAL: "実 OCR",
};

export type ReceiptViewerProps = {
  /** `GET /claims/{id}` の `receipt_files[]`。null は「原本が添付されていない」 */
  receipt: ReceiptFileMeta | null;
  /** アップロード直後のローカルプレビュー（`URL.createObjectURL`） */
  previewUrl?: string | null;
  /** モーダルの開閉は画面側が持つ（Esc を全画面で 1 か所に集約するため。§7.3） */
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
};

export function ReceiptViewer({
  receipt,
  previewUrl = null,
  open,
  onOpen,
  onClose,
}: ReceiptViewerProps) {
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [zoom, setZoom] = useState(100);

  useEffect(() => {
    if (!open) setZoom(100);
  }, [open]);

  if (!receipt) {
    return (
      <div className="flex items-start gap-2 rounded-card border border-hairline bg-surface-raised p-4">
        <FileWarning
          aria-hidden="true"
          size={tokens.icon.sizeDefault}
          strokeWidth={tokens.icon.strokeWidth}
          className="shrink-0"
          style={{ color: tokens.semantic.red.dot }}
        />
        <div>
          <p className="text-caption font-medium text-danger">原本表示不可（原本ファイルが添付されていません）</p>
          <p className="mt-1 text-meta text-ink-muted">
            この明細は原本の参照を持っていません。判定は継続しますが、原本の確認はできません。
          </p>
        </div>
      </div>
    );
  }

  const isImage = receipt.mime_type.startsWith("image/");
  const src = previewUrl ?? `/api/v1/receipts/${receipt.id}/content`;
  const ocrLabel = OCR_LABEL[receipt.ocr_source] ?? receipt.ocr_source;

  return (
    <>
      <div className="flex flex-wrap items-start gap-3">
        <button
          type="button"
          className="relative flex h-14 w-16 shrink-0 items-center justify-center overflow-hidden rounded-control border border-hairline bg-surface-raised"
          onClick={onOpen}
          aria-label="原本を拡大して表示"
          title="原本を拡大して表示"
        >
          {isImage ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              key={`thumb-${attempt}`}
              src={src}
              alt="原本のサムネイル"
              className="h-full w-full object-cover"
              onError={() => setFailed(true)}
            />
          ) : (
            <span className="text-meta text-ink-muted">PDF</span>
          )}
          <Maximize2
            aria-hidden="true"
            size={tokens.icon.sizeSmall}
            strokeWidth={tokens.icon.strokeWidth}
            className="absolute bottom-1 right-1 bg-surface"
            style={{ color: tokens.graphite.textSecondary }}
          />
        </button>

        <div className="min-w-0 flex-1">
          <p className="flex flex-wrap items-center gap-1 text-caption text-ink">
            <span className="rounded-tag border border-hairline bg-surface-raised px-1 text-meta text-ink-secondary">
              {ocrLabel}
            </span>
            <span className="text-meta text-ink-muted">
              {receipt.mime_type}・{formatByteSize(receipt.byte_size)}
            </span>
          </p>
          <p className="mt-1 flex flex-wrap items-center gap-1 text-meta text-ink-muted">
            <span>SHA-256</span>
            <span className="mono" data-testid="receipt-sha">
              {formatHash(receipt.sha256, 16)}
            </span>
            <CopyToClipboard value={receipt.sha256} label="SHA-256" />
          </p>
          <p className="text-meta text-ink-muted">
            画質 {receipt.quality_status}
            {receipt.image_width !== null && receipt.image_height !== null
              ? `・${receipt.image_width}×${receipt.image_height}px`
              : ""}
          </p>
          {failed ? (
            <p className="mt-1 text-meta text-danger" role="status">
              原本表示不可（保存ファイルが見つからないため参照できません）。
              判定は継続します。
            </p>
          ) : null}
        </div>
      </div>

      {open ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="原本の表示"
          className="fixed inset-0 z-50 overflow-auto bg-page p-6"
        >
          <div className="mx-auto flex w-full max-w-content flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-subhead font-medium text-ink">原本（{receipt.mime_type}）</h3>
                <p className="text-meta text-ink-muted">
                  {ocrLabel} / SHA-256 {formatHash(receipt.sha256, 16)} / 画質 {receipt.quality_status}
                </p>
              </div>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setZoom((current) => Math.max(50, current - 25))}
                >
                  縮小
                </button>
                <span className="text-caption text-ink tabular-nums">{zoom}%</span>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setZoom((current) => Math.min(300, current + 25))}
                >
                  拡大
                </button>
                <button type="button" className="btn-primary" onClick={onClose}>
                  <X
                    aria-hidden="true"
                    size={tokens.icon.sizeSmall}
                    strokeWidth={tokens.icon.strokeWidth}
                  />
                  閉じる
                </button>
              </div>
            </div>

            <div className="overflow-auto rounded-card border border-hairline bg-surface p-4">
              {failed ? (
                <div className="flex flex-col items-start gap-2">
                  <ImageOff
                    aria-hidden="true"
                    size={tokens.icon.sizeDefault}
                    strokeWidth={tokens.icon.strokeWidth}
                    style={{ color: tokens.semantic.red.dot }}
                  />
                  <p className="text-caption font-medium text-danger">
                    原本表示不可（保存ファイルが見つからないため参照できません）
                  </p>
                  <p className="text-meta text-ink-muted">
                    伝票の判定は継続しています。保存ファイルの所在は `receipt_files.storage_path` で確認してください。
                  </p>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => {
                      setFailed(false);
                      setAttempt((current) => current + 1);
                    }}
                  >
                    <RefreshCw
                      aria-hidden="true"
                      size={tokens.icon.sizeSmall}
                      strokeWidth={tokens.icon.strokeWidth}
                    />
                    再読込
                  </button>
                </div>
              ) : isImage ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  key={`full-${attempt}`}
                  src={src}
                  alt="原本"
                  className="block"
                  style={{
                    width: `${zoom}%`,
                    maxWidth: zoom > 100 ? "none" : "100%",
                  }}
                  onError={() => setFailed(true)}
                />
              ) : (
                <div className="flex flex-col items-start gap-2">
                  <p className="text-caption text-ink">
                    PDF 原本のプレビューには対応していません（印字内容はマスク済み OCR を参照）。
                  </p>
                  <a className="btn-link" href={src} target="_blank" rel="noreferrer">
                    PDF を別タブで開く
                  </a>
                  <p className="text-meta text-ink-muted">
                    原本を参照できない場合は、この導線も 404 になります（原本表示不可）。
                  </p>
                </div>
              )}
            </div>

            <p className="text-meta text-ink-muted">
              原本の金額・発行日は明細欄の値が正です。このビューアは証跡の確認用で、判定には使いません。
            </p>
          </div>
        </div>
      ) : null}
    </>
  );
}

function formatByteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  return `${Math.round(bytes / 1024)} KB`;
}
