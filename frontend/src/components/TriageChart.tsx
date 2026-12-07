"use client";

/**
 * 判定内訳のメインチャート（設計書 §7.4「**メインチャートは 1 つ**（月次 or バッチ単位の判定内訳を積み上げ or
 * ランク付きリスト）。系列色は意味に対応させ、1 色を主役にする」。§7.0「チャートは 1 つのアクセント」）。
 *
 * ここでは **ランク付きリスト + 横棒**（1 つのブロック）だけを描く。
 * - 系列色は §7.0 の意味色（green / amber / red）に対応させる（装飾には使わない）
 * - sparkline・mini bar の寄せ集めにしない（§7.0）
 * - 件数は必ず数字で示し、色のみに依存しない（§7.0 の注記 ※1）
 */

import Link from "next/link";

import { formatCount } from "@/lib/format";
import { tokens } from "@/lib/design-tokens";
import { TriageBadge } from "./TriageBadge";

export type TriageBucket = {
  /** §3.3 の状態（`NEEDS_REVIEW_YELLOW` など。系列のキー） */
  status: string;
  count: number;
  /** 一覧へのリンク（§7.4「件数と各伝票へのリンク」。§6.0(c の絞り込み付き一覧を使う） */
  href: string | null;
};

export type TriageChartProps = {
  /** 総対象件数（分母。§8.3 の検算と同じ語で出す） */
  total: number;
  buckets: readonly TriageBucket[];
  /** 比較対象（`DEMO-30` / 過去 31 日）— §7.4 の見出し語 */
  comparison: string;
  /** 期間（§7.4「期間 + 比較対象」） */
  periodLabel: string;
};

export function TriageChart({
  total,
  buckets,
  comparison,
  periodLabel,
}: TriageChartProps) {
  const ordered = [...buckets].sort((left, right) => right.count - left.count);
  const max = ordered.reduce(
    (current, bucket) => Math.max(current, bucket.count),
    0,
  );

  return (
    <section className="panel-raised" aria-labelledby="triage-chart-title">
      <header className="mb-3 flex flex-wrap items-baseline justify-between gap-1">
        <div>
          <h2
            id="triage-chart-title"
            className="text-subhead font-medium text-ink"
          >
            判定内訳
          </h2>
          <p className="text-meta text-ink-muted">
            期間 {periodLabel} / 比較対象 {comparison} / 対象 {formatCount(total)} 件
          </p>
        </div>
      </header>

      <ol className="flex flex-col gap-3">
        {ordered.map((bucket) => (
          <li key={bucket.status}>
            <div className="flex flex-wrap items-center justify-between gap-1">
              <div className="flex items-center gap-1">
                <TriageBadge status={bucket.status} />
              </div>
              <p className="text-body font-medium text-ink tabular-nums">
                {formatCount(bucket.count)} 件
              </p>
            </div>
            <div
              className="mt-1 h-9 w-full overflow-hidden rounded-control bg-surface-raised"
              role="img"
              aria-label={`${bucket.status}: ${formatCount(bucket.count)} 件`}
            >
              <div
                className="h-full rounded-control"
                style={{
                  width: barWidth(bucket.count, max, total),
                  backgroundColor: barColor(bucket.status),
                }}
              />
            </div>
            {bucket.href ? (
              <Link href={bucket.href} className="btn-link mt-1">
                一覧へ
              </Link>
            ) : null}
          </li>
        ))}
      </ol>
    </section>
  );
}

/** 棒の幅（上位の件数を基準に 100% に対し比率で決める。0 件のときは最小幅で形を残す）。 */
function barWidth(count: number, max: number, total: number): string {
  if (total === 0) return "0%";
  if (count === 0) return "0%";
  const ratio = max === 0 ? 0 : count / max;
  return `${Math.max(2, Math.round(ratio * 100))}%`;
}

/** 意味色のドット値（§7.0 の semantic をそのまま使う。装飾には流用しない）。 */
function barColor(status: string): string {
  switch (status) {
    case "AUTO_APPROVED":
      return tokens.semantic.green.dot;
    case "NEEDS_REVIEW_YELLOW":
      return tokens.semantic.amber.dot;
    case "NEEDS_REVIEW_RED":
      return tokens.semantic.red.dot;
    case "RETURNED_BY_AI":
    case "RETURNED_BY_HUMAN":
      return tokens.semantic.neutral.dot;
    default:
      return tokens.accent.base;
  }
}
