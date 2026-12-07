"use client";

/**
 * T-1 検証チェックリストの 1 行（設計書 §7.3「ルールごとの合否を green ドット + ラベルで並べ、
 * `rule_code` を列として出す。未実行項目は「未実行」」）。
 *
 * 色は `design-tokens.ts` の意味色（dot）だけを使い、**文字ラベルを必ず併記**する（§7.0 注記）。
 * ドットは 8px・ラベルは 13px（4px スケール）。
 */

import { CircleCheck, CircleMinus, CircleX, TriangleAlert, type LucideIcon } from "lucide-react";

import { tokens } from "@/lib/design-tokens";

export type RuleCheckStatus = "pass" | "warn" | "fail" | "not_run";

export type RuleCheckItemProps = {
  /** ルール群（`R-1`〜`R-6`） */
  group: string;
  /** 群の名前（例「画像・OCR 不備」） */
  label: string;
  status: RuleCheckStatus;
  /** 発動したルールのコード（`ERR_IMAGE_MISSING` 等）。合格・未実行では null */
  ruleCode?: string | null;
  /** 指摘された入力欄（`receipt_items[0].invoice_t_number` 等） */
  field?: string | null;
};

const STATUS_COPY: Record<
  RuleCheckStatus,
  { label: string; icon: LucideIcon; dot: string; text: string }
> = {
  pass: {
    label: "合格",
    icon: CircleCheck,
    dot: tokens.semantic.green.dot,
    text: "text-ink-secondary",
  },
  warn: {
    label: "警告",
    icon: TriangleAlert,
    dot: tokens.semantic.amber.dot,
    text: "text-warning",
  },
  fail: {
    label: "不合格",
    icon: CircleX,
    dot: tokens.semantic.red.dot,
    text: "text-danger",
  },
  not_run: {
    label: "未実行",
    icon: CircleMinus,
    dot: tokens.semantic.neutral.dot,
    text: "text-ink-muted",
  },
};

export function RuleCheckItem({
  group,
  label,
  status,
  ruleCode = null,
  field = null,
}: RuleCheckItemProps) {
  const copy = STATUS_COPY[status];
  const Icon = copy.icon;
  return (
    <li className="grid grid-cols-[auto_1fr_auto] items-center gap-2 border-b border-hairline py-1 last:border-b-0">
      <span className="flex items-center gap-1">
        <span
          aria-hidden="true"
          className="inline-block h-2 w-2 shrink-0 rounded-tag"
          style={{ backgroundColor: copy.dot }}
        />
        <Icon
          aria-hidden="true"
          size={tokens.icon.sizeSmall}
          strokeWidth={tokens.icon.strokeWidth}
          style={{ color: copy.dot }}
        />
      </span>
      <span className="min-w-0">
        <span className="text-caption text-ink">
          <span className="mono mr-1">{group}</span>
          {label}
        </span>
        {field ? (
          <span className="mono mt-1 block break-all text-ink-muted">{field}</span>
        ) : null}
      </span>
      <span className="flex items-center gap-2">
        {ruleCode ? <span className="mono text-ink-muted">{ruleCode}</span> : null}
        <span className={`text-meta font-medium ${copy.text}`}>{copy.label}</span>
      </span>
    </li>
  );
}
