"use client";

/**
 * KPI の統計カード（設計書 §7.4「統計カードは**数字**（ラベル・大きな数字・比較対象付きの変化）。
 * **sparkline や mini bar は付けない**」。§7.0「stat card は『数字』（ラベル・大きな数字・比較対象付きの変化）」）。
 *
 * - 数字は `format.ts` の整形だけを使う（¥ / 件数 / レートの一貫性を崩さない）
 * - 期間と比較対象（目標）を必ず添える（§8.3 の「分子・分母・目標」をそのまま画面にも出す）
 * - 定義へのリンクを必ず付ける（§7.4。`KpiDefinitionLink` を使う）
 */

import {
  EMPTY_VALUE,
  formatCount,
  formatTarget,
  tabularNumsClass,
} from "@/lib/format";
import { KpiDefinitionLink } from "./KpiDefinitionLink";

export type KpiStatCardProps = {
  /** §8.3 の指標キー（`auto_approval_rate` など。定義アンカー ID にも使う） */
  code: string;
  label: string;
  /** API の `value`（0〜1 のレート、`null` は計算不能） */
  value: number | null;
  /** 表示する値を作る（rate / 円 / 件数 / 回数など、画面側の整形関数を受け取る） */
  display: string;
  numerator: number | null;
  denominator: number;
  targetOperator: string;
  targetValue: number;
  /** 目標を満たすか（`null` は計算不能） */
  met: boolean | null;
  definition: string;
};

export function KpiStatCard({
  code,
  label,
  value,
  display,
  numerator,
  denominator,
  targetOperator,
  targetValue,
  met,
  definition,
}: KpiStatCardProps) {
  const metTone = metToneFor(met);
  // §8.3 の指標ごとに単位が違う（レートと回数。表示桁と単位を混ぜないためここで分岐する）
  const unit = code === "avg_resubmit_rounds" ? "rounds" : "rate";
  return (
    <article
      className="panel flex flex-col gap-1"
      aria-labelledby={`kpi-${code}`}
    >
      <header className="flex items-start justify-between gap-1">
        <h3
          id={`kpi-${code}`}
          className="text-caption font-medium text-ink-secondary"
        >
          {label}
        </h3>
        <span className={`text-caption font-medium ${metTone.text}`}>
          {metLabel(met)}
        </span>
      </header>

      <p className={`${tabularNumsClass} text-figure font-medium text-ink`}>
        {display}
      </p>

      {/* 比較対象（§7.0 の「比較対象付きの変化」。§8.3 の目標値を常に添える） */}
      <p className="text-meta text-ink-muted">
        目標 {formatTarget(targetOperator, targetValue, unit)}
      </p>

      {/* 分子・分母（§8.3 の「検算」をそのまま画面に載せる。§7.6 の件数根拠） */}
      <p className={`${tabularNumsClass} text-meta text-ink-muted`}>
        {formatNumerator(numerator)} / {formatDenominator(denominator)} 件
        {value === null ? "（計算できません）" : ""}
      </p>

      <footer className="mt-1 border-t border-hairline pt-1">
        <KpiDefinitionLink code={code} label={label} definition={definition} />
      </footer>
    </article>
  );
}

/** §7.0 の状態色を目標成立に使う（意味色なので装飾流用はしない）。 */
function metToneFor(met: boolean | null): { text: string } {
  if (met === true) return { text: "text-success" };
  if (met === false) return { text: "text-warning" };
  return { text: "text-ink-muted" };
}

function metLabel(met: boolean | null): string {
  if (met === true) return "目標を満たす";
  if (met === false) return "目標を満たさない";
  return "判定不能";
}

function formatNumerator(numerator: number | null): string {
  if (numerator === null) return EMPTY_VALUE;
  return formatCount(numerator);
}

function formatDenominator(denominator: number): string {
  return formatCount(denominator);
}
