"use client";

/**
 * レビュー上部タブ（設計書 §7.3「5 群のタブと件数バッジが `summary.counts` と同一」）。
 *
 * - 色だけで状態を伝えない（§7.0 注記）。タブのラベルは必ず文字で持つ。
 * - 件数は `tabular-nums` で揃える（§7.0）。
 * - キーボードは ←/→ でタブを移動できる（§7.6「Tab を 2 回以上押さない」）。
 */

import { useRef } from "react";

import { triageLabel } from "./TriageBadge";

/** §7.3 の 5 群。順序も設計書の表記順（要確認 → 要精査 → 自動承認済 → AI 差戻し → 人手差戻し）。 */
export const TRIAGE_TAB_KEYS = [
  "NEEDS_REVIEW_YELLOW",
  "NEEDS_REVIEW_RED",
  "AUTO_APPROVED",
  "APPROVED",
  "RETURNED_BY_AI",
  "RETURNED_BY_HUMAN",
] as const;

export type TriageTabKey = (typeof TRIAGE_TAB_KEYS)[number];

const TAB_HELP: Record<TriageTabKey, string> = {
  NEEDS_REVIEW_YELLOW: "確信度が中程度。論点を確認して 1 クリックで判断するキュー",
  NEEDS_REVIEW_RED: "確信度が低い・例外・根拠なし。詳細に精査するキュー",
  AUTO_APPROVED: "自動承認ゲートをすべて通過した伝票（人手確認なし）",
  APPROVED: "経理が承認した伝票（職務分掌の確認用）",
  RETURNED_BY_AI: "決定論ルールで止まり、AI が差し戻した伝票",
  RETURNED_BY_HUMAN: "経理が人手で差し戻した伝票（AI 差戻しとは別）",
};

export type TriageTabsProps = {
  counts: Record<TriageTabKey, number>;
  active: TriageTabKey;
  onChange: (next: TriageTabKey) => void;
};

export function TriageTabs({ counts, active, onChange }: TriageTabsProps) {
  const refs = useRef<Array<HTMLButtonElement | null>>([]);

  const move = (delta: number, currentIndex: number): void => {
    const length = TRIAGE_TAB_KEYS.length;
    const nextIndex = (currentIndex + delta + length) % length;
    const nextKey = TRIAGE_TAB_KEYS[nextIndex];
    if (!nextKey) return;
    onChange(nextKey);
    refs.current[nextIndex]?.focus();
  };

  return (
    <div
      role="tablist"
      aria-label="レビューのキュー"
      className="flex flex-wrap items-stretch gap-1 border-b border-hairline"
    >
      {TRIAGE_TAB_KEYS.map((key, index) => {
        const selected = key === active;
        const count = counts[key] ?? 0;
        return (
          <button
            key={key}
            ref={(element) => {
              refs.current[index] = element;
            }}
            type="button"
            role="tab"
            id={`triage-tab-${key}`}
            aria-selected={selected}
            aria-controls="review-queue"
            tabIndex={selected ? 0 : -1}
            className={
              selected
                ? "flex min-h-row-compact items-center gap-1 border-b-2 border-accent px-2 text-caption font-medium text-accent"
                : "flex min-h-row-compact items-center gap-1 border-b-2 border-transparent px-2 text-caption text-ink-secondary hover:bg-surface-raised hover:text-ink"
            }
            onClick={() => onChange(key)}
            onKeyDown={(event) => {
              if (event.key === "ArrowRight") {
                event.preventDefault();
                move(1, index);
              } else if (event.key === "ArrowLeft") {
                event.preventDefault();
                move(-1, index);
              }
            }}
          >
            <span>{triageLabel(key)}</span>
            <span className="rounded-tag border border-hairline bg-surface-raised px-1 text-meta text-ink-secondary tabular-nums">
              {count}
            </span>
            <span className="sr-only">{TAB_HELP[key]}</span>
          </button>
        );
      })}
    </div>
  );
}
