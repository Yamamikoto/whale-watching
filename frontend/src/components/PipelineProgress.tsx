"use client";

/**
 * パイプライン進捗（設計書 §7.6「パイプライン進行はステージ名 + % + 経過秒
 * （「Stage 2/4・3 秒経過」）」、§7.2「提出後は Stage と %」）。
 *
 * - 材料は `GET /pipeline-runs/{id}` の `stage_progress`（`stage` と `percent`）だけ。
 * - ループするアニメーションを使わない（§7.0）。値の更新だけを `aria-live` で知らせる。
 */

import { AlertTriangle, CheckCircle2, Clock } from "lucide-react";

import { formatCount, formatDurationMs } from "@/lib/format";
import { tokens } from "@/lib/design-tokens";
import type { PipelineRunResponse } from "@/lib/types";

const STAGE_LABELS: ReadonlyArray<{ key: string; label: string; index: number }> = [
  { key: "STAGE0", label: "受付", index: 0 },
  { key: "STAGE1", label: "原本の確認", index: 1 },
  { key: "STAGE2", label: "決定論ルール", index: 2 },
  { key: "STAGE3", label: "規程の検索と AI 推論", index: 3 },
  { key: "STAGE4", label: "判定とトリアージ", index: 4 },
];

function stageInfo(stage: string | undefined): { label: string; position: string } {
  if (stage === "DONE") return { label: "完了", position: "Stage 4/4" };
  const found = STAGE_LABELS.find((entry) => entry.key === stage);
  if (!found) return { label: "受付", position: "Stage 0/4" };
  // 表示は Stage 1〜4 の 4 段（受付は 0/4 とする。§7.6 の例と同じ数え方）
  return { label: found.label, position: `Stage ${found.index}/4` };
}

export type PipelineProgressProps = {
  run: PipelineRunResponse | null;
  /** 提出からの経過秒（呼び出し側が 1 秒ごとに更新する） */
  elapsedSeconds: number;
  /** ポーリングの失敗（通信断）を表示する */
  pollError?: string | null;
};

export function PipelineProgress({ run, elapsedSeconds, pollError = null }: PipelineProgressProps) {
  const stage = run?.stage_progress?.stage;
  const percent = clampPercent(run?.stage_progress?.percent);
  const info = stageInfo(typeof stage === "string" ? stage : undefined);
  const status = run?.status ?? "QUEUED";
  const failed = status === "FAILED";
  const done = status === "SUCCESS";
  const Icon = failed ? AlertTriangle : done ? CheckCircle2 : Clock;
  const iconColor = failed ? tokens.semantic.red.dot : done ? tokens.semantic.green.dot : tokens.accent.base;

  return (
    <section
      aria-label="パイプラインの進捗"
      role="status"
      aria-live="polite"
      className="panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-body font-medium text-ink">提出後の判定</h3>
        <p className="text-caption text-ink-secondary tabular-nums" data-testid="pipeline-stage">
          {info.position}・{info.label}・{formatCount(elapsedSeconds)} 秒経過
        </p>
      </div>

      <div className="mt-3 flex items-center gap-2">
        <Icon
          aria-hidden="true"
          size={tokens.icon.sizeDefault}
          strokeWidth={tokens.icon.strokeWidth}
          style={{ color: iconColor }}
        />
        <div
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          aria-label="判定の進捗"
          className="h-2 flex-1 overflow-hidden rounded-tag bg-surface-raised"
        >
          <div
            className="h-2 bg-accent"
            style={{ width: `${percent}%` }}
          />
        </div>
        <span className="w-14 text-right text-caption text-ink tabular-nums">{percent}%</span>
      </div>

      <p className="mt-2 text-meta text-ink-muted tabular-nums" data-testid="pipeline-status">
        実行状況 {runStatusLabel(status)}
        {run?.total_latency_ms !== null && run?.total_latency_ms !== undefined
          ? ` / 合計 ${formatDurationMs(run.total_latency_ms)}`
          : ""}
        {run?.trace_id ? ` / trace_id ${run.trace_id}` : ""}
      </p>

      {failed ? (
        <p className="mt-2 text-caption text-danger">
          判定を完了できませんでした（{run?.error_code ?? "SYSTEM_ERROR"}）。
          伝票は人の確認に回ります。時間をおいて再実行してください。
        </p>
      ) : null}
      {pollError ? (
        <p className="mt-2 text-caption text-danger">
          進捗を取得できませんでした（{pollError}）。自動で再試行しています。
        </p>
      ) : null}
    </section>
  );
}

function clampPercent(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return 0;
  return Math.min(100, Math.max(0, Math.round(value)));
}

function runStatusLabel(status: PipelineRunResponse["status"]): string {
  switch (status) {
    case "QUEUED":
      return "受付済み（実行待ち）";
    case "RUNNING":
      return "実行中";
    case "SUCCESS":
      return "完了";
    case "FAILED":
      return "失敗";
    default:
      return status;
  }
}
