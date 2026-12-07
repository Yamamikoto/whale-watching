"use client";

/**
 * 監査タイムライン（設計書 §7.4「Stage ごとに時系列・JSON をモノで出す（`trace_id` をコピー可能）」。
 * §7.7 の `AuditTimeline`。各行の `row_hash` もコピー可能に扱う（§6.8）。
 *
 * JSON は `<pre>`（モノスペース）に格納をそのまま出す。PII・生 OCR は混ざらない（§6.0(b / §5.1）。
 */

import { useState } from "react";

import { formatDateTime } from "@/lib/format";
import { StateEmpty } from "./StateEmpty";
import { CopyToClipboard } from "./StateError";

export type AuditEventRow = {
  id: number;
  chainSeq: number;
  traceId: string;
  claimId: number | null;
  claimNo: string | null;
  stage: string;
  eventCode: string;
  actorType: string;
  actorUserCode: string | null;
  ruleCode: string | null;
  model: string | null;
  promptVersion: string | null;
  llmMode: string | null;
  executionTimeMs: number;
  prevHash: string;
  rowHash: string;
  createdAt: string;
  inputSnapshot?: Record<string, unknown> | null;
  outputSnapshot?: Record<string, unknown> | null;
};

export type AuditTimelineProps = {
  events: readonly AuditEventRow[];
  /** 期間・条件（§7.4 の見出し。§7.6 の空状態と同じく件数で根拠を出す） */
  periodLabel: string;
  totalCount: number;
  /** 一覧・詳細への導線（§6.9「`claim_no` へ飛ぶリンクを付ける」） */
  claimHref?: (row: AuditEventRow) => string | null;
};

export function AuditTimeline({
  events,
  periodLabel,
  totalCount,
  claimHref,
}: AuditTimelineProps) {
  if (events.length === 0) {
    return (
      <StateEmpty
        title="監査イベントはありません"
        reason="指定した期間・条件に該当する追記が見つかりませんでした。"
        countEvidence={`対象期間 ${periodLabel} / 該当 0 件（条件を変えると過去分まで見られる可能性があります）`}
      />
    );
  }

  // Stage ごとに寄せる（§7.4「Stage ごとに時系列」。時系列は同じ列の中で揃える）
  const grouped = new Map<string, AuditEventRow[]>();
  for (const row of events) {
    const bucket = grouped.get(row.stage);
    if (bucket) bucket.push(row);
    else grouped.set(row.stage, [row]);
  }

  return (
    <section className="panel-raised" aria-labelledby="timeline-title">
      <h2 id="timeline-title" className="text-subhead font-medium text-ink">
        監査タイムライン
      </h2>
      <p className="mt-1 text-caption text-ink-muted tabular-nums">
        期間 {periodLabel} / 取得 {events.length} 件（対象 {totalCount} 件）
      </p>

      <ol className="mt-4 flex flex-col gap-4">
        {[...grouped.entries()].map(([stage, rows]) => (
          <li key={stage}>
            <h3 className="mb-1 text-body font-medium text-ink">
              {stage}
              <span className="ml-1 text-meta text-ink-muted tabular-nums">
                {rows.length} 件
              </span>
            </h3>
            <ol className="flex flex-col gap-1">
              {rows.map((row) => (
                <TimelineRow key={row.id} row={row} href={claimHref?.(row) ?? null} />
              ))}
            </ol>
          </li>
        ))}
      </ol>
    </section>
  );
}

function TimelineRow({ row, href }: { row: AuditEventRow; href: string | null }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="rounded-control border border-hairline p-3">
      <div className="flex flex-wrap items-baseline gap-1">
        <span className="text-caption text-ink tabular-nums">
          {formatDateTime(row.createdAt)}
        </span>
        <span className="text-caption text-ink-muted">
          #{row.chainSeq} / {row.eventCode}
        </span>
        <span className="text-meta text-ink-muted">
          {row.actorType === "HUMAN"
            ? `人間 ${row.actorUserCode ?? ""}`
            : `システム実行${row.actorUserCode ? ` (${row.actorUserCode})` : ""}`}
          {row.ruleCode ? ` / 規則 ${row.ruleCode}` : ""}
          {row.llmMode ? ` / LLM ${row.llmMode}` : ""}
          {row.model ? ` / ${row.model}` : ""}
          {row.promptVersion ? ` / ${row.promptVersion}` : ""}
        </span>
      </div>

      <div className="mt-1 flex flex-wrap items-center gap-1 text-meta text-ink-muted">
        <span>trace_id</span>
        <span className="mono">{row.traceId}</span>
        <CopyToClipboard value={row.traceId} label="trace_id" />
        <span>row_hash</span>
        <span className="mono">{row.rowHash}</span>
        <CopyToClipboard value={row.rowHash} label="row_hash" />
        <span>prev</span>
        <span className="mono">{row.prevHash}</span>
      </div>

      <div className="mt-1 flex flex-wrap items-center gap-1">
        {row.claimNo ? (
          href ? (
            <a href={href} className="btn-link">
              伝票 {row.claimNo}
            </a>
          ) : (
            <span className="text-meta text-ink-muted">伝票 {row.claimNo}</span>
          )
        ) : null}
        <button
          type="button"
          className="btn-quiet"
          aria-expanded={open}
          onClick={() => setOpen((current) => !current)}
        >
          {open ? "JSON を閉じる" : "JSON を開く"}
        </button>
      </div>

      {open ? (
        <div className="mt-2 flex flex-col gap-2">
          <p className="text-meta text-ink-muted">
            実行時間 {row.executionTimeMs} ms（§4.13 の列をそのまま）
          </p>
          <pre>{JSON.stringify(row.inputSnapshot ?? {}, null, 2)}</pre>
          <pre>{JSON.stringify(row.outputSnapshot ?? {}, null, 2)}</pre>
        </div>
      ) : null}
    </li>
  );
}
