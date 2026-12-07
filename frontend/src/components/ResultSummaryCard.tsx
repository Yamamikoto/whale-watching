"use client";

/**
 * 判定結果のサマリ（設計書 §7.2「完了後に ResultSummaryCard（status / triage_tier /
 * confidence_score / 根拠 / 差戻し理由）を開き、差戻し理由をそのまま読む」）。
 *
 * - AI の判定記録は書き換えない（§6.6）。ここは `GET /claims/{id}` が返した値をそのまま出す。
 * - 値が無いものは 0 や推測で埋めず「—」または「記録なし」と書く（§7.0）。
 * - `purpose_masked_text` 以外の本文は API が返さないため、ここにも出さない（ADR-03）。
 */

import Link from "next/link";

import { formatRate, formatScore, formatYen } from "@/lib/format";
import { accountLabel, type ClaimStatus, type TriageTier } from "@/lib/types";

import { TriageBadge } from "./TriageBadge";

export type ResultSummaryCardProps = {
  status: ClaimStatus;
  triageTier: TriageTier | null;
  confidenceScore: number | null;
  totalAmount: number | null;
  selectedAccountCode: string | null;
  recommendedAccountCode: string | null;
  accountMatched: boolean | null;
  aiReasoningSummary: string | null;
  returnGuidanceText: string | null;
  statusDetail?: string | null;
  /** 伝票詳細への導線（§7.5） */
  claimHref?: string | null;
  /** 提出直後は「提出しました」を添える */
  heading?: string;
};

export function ResultSummaryCard({
  status,
  triageTier,
  confidenceScore,
  totalAmount,
  selectedAccountCode,
  recommendedAccountCode,
  accountMatched,
  aiReasoningSummary,
  returnGuidanceText,
  statusDetail = null,
  claimHref = null,
  heading = "判定結果",
}: ResultSummaryCardProps) {
  return (
    <section aria-label={heading} className="panel-raised">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-subhead font-medium text-ink">{heading}</h3>
        <div className="flex items-center gap-2">
          {triageTier ? (
            <span className="text-meta text-ink-muted">
              AI 判定 {triageTier}
            </span>
          ) : null}
          <TriageBadge status={status} />
        </div>
      </div>

      <dl className="mt-3 grid gap-3 sm:grid-cols-3">
        <div>
          <dt className="field-label">確信度</dt>
          <dd className="text-figure text-ink tabular-nums">
            {confidenceScore === null ? "—" : formatRate(confidenceScore)}
          </dd>
          <dd className="text-meta text-ink-muted tabular-nums">
            スコア {formatScore(confidenceScore)}
          </dd>
        </div>
        <div>
          <dt className="field-label">金額</dt>
          <dd className="text-figure text-ink tabular-nums">{formatYen(totalAmount)}</dd>
        </div>
        <div>
          <dt className="field-label">科目（申請 → AI 推奨）</dt>
          <dd className="text-caption text-ink">{accountLabel(selectedAccountCode)}</dd>
          <dd className="text-caption text-ink-secondary">
            → {recommendedAccountCode ? accountLabel(recommendedAccountCode) : "AI 推奨なし"}
            {accountMatched === null
              ? ""
              : accountMatched
                ? "（一致）"
                : "（不一致・スコア上限 0.86）"}
          </dd>
        </div>
      </dl>

      <div className="mt-4">
        <h4 className="text-caption font-medium text-ink">判定の根拠（要約）</h4>
        {aiReasoningSummary ? (
          <p className="mt-1 max-w-prose text-body text-ink-secondary">
            {aiReasoningSummary}
          </p>
        ) : (
          <p className="mt-1 text-caption text-ink-muted">
            推論の要約は記録されていません（AI 判定に到達していない可能性があります）。
          </p>
        )}
      </div>

      {returnGuidanceText ? (
        <div className="mt-4 rounded-card border border-hairline bg-surface-raised p-4">
          <h4 className="text-caption font-medium text-ink">差戻しの理由（そのまま）</h4>
          <p className="mt-1 whitespace-pre-line text-body text-ink-secondary">
            {returnGuidanceText}
          </p>
        </div>
      ) : null}

      {statusDetail ? (
        <p className="mt-3 text-meta text-ink-muted">
          詳細コード <span className="mono">{statusDetail}</span>
        </p>
      ) : null}

      {claimHref ? (
        <div className="mt-4">
          <Link href={claimHref} className="btn-link">
            この伝票の詳細（タイムライン）を見る
          </Link>
        </div>
      ) : null}
    </section>
  );
}
