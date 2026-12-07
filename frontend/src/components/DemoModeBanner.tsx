"use client";

/**
 * デモ稼働バナー（設計書 §7.1「モック OCR の結果には必ず『デモデータ』ラベルを付ける」。
 * §7.2「モック OCR の表示は常時」、§7.4「llm_mode の内訳を分けて出す（デモと実結果の混在を防ぐ）」。
 * §7.7 の `DemoModeBanner`）。
 *
 * 表さないのは **受け取れた語だけ**（§7.0「検証できない主張を書かない」）。
 * 稼働モードを示す語が渡らないときは「未取得」と書き、MOCK を既定と仮定しない。
 */

import { tokens } from "@/lib/design-tokens";

const LLM_LABEL: Record<string, string> = {
  REAL: "実モデル",
  MOCK: "モック",
  FALLBACK: "フォールバック",
};

const OCR_LABEL: Record<string, string> = {
  REAL: "実 OCR",
  MOCK: "モック OCR",
  MOCK_PLUS_MANUAL: "モック OCR + 人手修正",
};

export type DemoModeBannerProps = {
  /** `llm_mode`（§4.12 の REAL / MOCK / FALLBACK）。未取得なら null */
  llmMode?: string | null;
  /** `ocr_source`（§4.4）。未取得なら null */
  ocrSource?: string | null;
  /** `prompt_version`（§7.4 で実結果とデモを分ける語） */
  promptVersion?: string | null;
};

export function DemoModeBanner({
  llmMode = null,
  ocrSource = null,
  promptVersion = null,
}: DemoModeBannerProps) {
  const known = Boolean(llmMode || ocrSource);
  const text = known
    ? `デモ稼働の表示: LLM ${label(llmMode, LLM_LABEL)} / OCR ${label(ocrSource, OCR_LABEL)}${
        promptVersion ? ` / プロンプト ${promptVersion}` : ""
      }`
    : "デモ稼働の表示: 稼働モードを示す語未取得（API が稼働モードを返していません）";

  return (
    <p
      data-print-hide
      role="status"
      aria-live="polite"
      style={{
        gap: tokens.spacing.groupGap,
        paddingLeft: tokens.layout.pagePadding,
        paddingRight: tokens.layout.pagePadding,
      }}
      className="flex min-h-row-compact flex-wrap items-center border-b border-hairline bg-surface-raised py-1 pr-6 text-caption text-ink-secondary"
    >
      <span
        aria-hidden="true"
        style={{ backgroundColor: tokens.semantic.amber.dot }}
        className="inline-block h-2 w-2 shrink-0 rounded-tag"
      />
      {text}
    </p>
  );
}

function label(
  value: string | null,
  map: Record<string, string>,
): string {
  if (!value) return "未取得";
  return map[value] ?? value;
}
