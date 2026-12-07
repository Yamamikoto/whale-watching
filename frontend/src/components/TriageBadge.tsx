"use client";

/**
 * トリアージバッジ（設計書 §7.0 の注記 ※1「色のみに依存せず、必ずラベルテキストとアイコン（同色）を併記」。
 * §7.3 のタブ・§7.9 の状態表示で同じ形に使う。§7.7 の `TriageBadge`）。
 *
 * 色は §7.0 の 3 意味色（green / amber / red）+ 意味を持たない neutral。装飾に流用しない。
 */

import {
  BadgeCheck,
  CircleAlert,
  OctagonAlert,
  RotateCcw,
  ShieldAlert,
  type LucideIcon,
} from "lucide-react";

import { tokens } from "@/lib/design-tokens";

export type Tone = "success" | "warning" | "danger" | "neutral";

/** §7.3 のタブ名・§7.0 のラベル（「要確認」「要精査」「自動承認済」）を正とする。 */
const TRIAGE_COPY: Record<Tone, { label: string; icon: LucideIcon }> = {
  success: { label: "自動承認済", icon: BadgeCheck },
  warning: { label: "要確認", icon: CircleAlert },
  danger: { label: "要精査", icon: OctagonAlert },
  neutral: { label: "対象外", icon: ShieldAlert },
};

/** `triage_tier` / `status` の値を §7.0 のラベルと色に対応させる（§6.10 の 4 値 + 人間差戻し）。 */
const STATUS_TONE: Record<string, { tone: Tone; label: string }> = {
  AUTO_APPROVED: { tone: "success", label: "自動承認済" },
  APPROVED: { tone: "success", label: "承認済" },
  NEEDS_REVIEW_YELLOW: { tone: "warning", label: "要確認" },
  NEEDS_REVIEW_RED: { tone: "danger", label: "要精査" },
  RETURNED_BY_AI: { tone: "neutral", label: "AI 差戻し" },
  RETURNED_BY_HUMAN: { tone: "neutral", label: "人手差戻し" },
  REJECTED: { tone: "neutral", label: "却下" },
  PROCESSING: { tone: "neutral", label: "処理中" },
  DRAFT: { tone: "neutral", label: "下書き" },
  CANCELLED: { tone: "neutral", label: "取消" },
  SUPERSEDED: { tone: "neutral", label: "再提出済（親）" },
};

/** `triage_tier` の 4 値（§1.5）。§7.3 のタブと同じ並び順で出す。 */
export const TRIAGE_ORDER = [
  "NEEDS_REVIEW_YELLOW",
  "NEEDS_REVIEW_RED",
  "AUTO_APPROVED",
  "RETURNED_BY_AI",
  "RETURNED_BY_HUMAN",
] as const;

export type TriageBadgeProps = {
  /** `status` または `triage_tier` の値を受ける（未知の値はそのままラベルに出す） */
  status: string | null | undefined;
  /** 表示ラベルを変えたいときだけ使う（§7.3 のタブ名と同じ語に限定する） */
  labelOverride?: string;
};

export function TriageBadge({ status, labelOverride }: TriageBadgeProps) {
  if (!status) {
    return (
      <span className="inline-flex items-center gap-1 rounded-tag border border-info-border bg-info-surface px-1 text-meta font-medium text-info">
        判定なし
      </span>
    );
  }
  const mapped = STATUS_TONE[status];
  const tone: Tone = mapped?.tone ?? "neutral";
  const label = labelOverride ?? mapped?.label ?? status;
  const Icon = mapped ? TRIAGE_COPY[tone].icon : RotateCcw;
  const iconSize = tokens.icon.sizeSmall;

  return (
    <span
      className={
        // 面・文字・枠はトークンの semantic を使う（§7.0 の面/文字の対応を崩さない）
        `inline-flex items-center gap-1 rounded-tag border px-1 text-meta font-medium ${TONE_CLASS[tone]}`
      }
    >
      <Icon aria-hidden="true" size={iconSize} strokeWidth={tokens.icon.strokeWidth} />
      {label}
    </span>
  );
}

/** トークンの semantic クラス（色値は `design-tokens` 側だけに存在する）。 */
const TONE_CLASS: Record<Tone, string> = {
  success: "border-success-border bg-success-surface text-success",
  warning: "border-warning-border bg-warning-surface text-warning",
  danger: "border-danger-border bg-danger-surface text-danger",
  neutral: "border-info-border bg-info-surface text-info",
};

/** §7.3 の上タブで使うラベル（`summary.counts` と同じ名前で出す）。 */
export function triageLabel(status: string): string {
  return STATUS_TONE[status]?.label ?? status;
}

export function toneOf(status: string): Tone {
  return STATUS_TONE[status]?.tone ?? "neutral";
}
