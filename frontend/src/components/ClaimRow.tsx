"use client";

/**
 * レビュー左ペインの 1 行（設計書 §7.3「伝票番号・申請者・金額（右寄せ tabular）・AI スコア（%）・
 * トリアージバッジ。行の高さ・間隔を全行で統一。選択行は surface step + hairline」）。
 *
 * - 行は同じ構造・同じ高さで描く（`min-h-row-default`）。金額は右寄せ + `tabular-nums`。
 * - 選択は面と hairline だけで示す（グラデ・グローなし。§7.0）。
 * - 色だけに依存しないよう、バッジは必ずラベルを持つ（`TriageBadge`）。
 */

import { formatRate, formatYen } from "@/lib/format";
import type { ClaimListItem } from "@/lib/types";

import { TriageBadge } from "./TriageBadge";

export type ClaimRowProps = {
  claim: ClaimListItem;
  selected: boolean;
  onSelect: () => void;
  /** キーボード移動でフォーカスするための参照（↑/↓ の移動先を親が決める） */
  buttonRef?: (element: HTMLButtonElement | null) => void;
};

export function ClaimRow({ claim, selected, onSelect, buttonRef }: ClaimRowProps) {
  return (
    <li>
      <button
        ref={buttonRef}
        type="button"
        data-testid={`claim-row-${claim.id}`}
        aria-current={selected ? "true" : undefined}
        onClick={onSelect}
        className={
          selected
            ? "flex min-h-row-default w-full items-center gap-2 rounded-control border border-hairline-strong bg-surface-selected px-3 py-1 text-left"
            : "flex min-h-row-default w-full items-center gap-2 rounded-control border border-transparent px-3 py-1 text-left hover:bg-surface-raised"
        }
      >
        <span className="flex min-w-0 flex-1 flex-col justify-center gap-1">
          <span className="flex items-center gap-2">
            <span className="mono truncate">{claim.claim_no}</span>
            <TriageBadge status={claim.status} />
          </span>
          <span className="flex items-center justify-between gap-2 text-meta text-ink-muted">
            <span className="truncate">
              {claim.applicant_display_name}・{claim.department}
            </span>
            <span className="shrink-0 text-ink tabular-nums">{formatYen(claim.total_amount)}</span>
          </span>
        </span>
        <span className="w-14 shrink-0 text-right text-caption text-ink-secondary tabular-nums">
          {formatRate(claim.confidence_score)}
        </span>
      </button>
    </li>
  );
}
