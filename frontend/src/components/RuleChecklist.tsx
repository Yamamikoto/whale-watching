"use client";

/**
 * T-1 検証チェックリスト（設計書 §7.3）。監査タイムラインの `STAGE2_RULE` 行だけを材料にする
 * （画面が判定を作り直さない。§7.0「検証できない主張を書かない」）。
 *
 * - 群ごとに 1 行以上を出す。発動したルールは `rule_code` 付きで不合格／警告。
 * - 発動が無い群は「合格」。`STAGE2_EVALUATED` が無い（Stage 2 未実行）ときは「未実行」。
 * - 生 OCR・PII は材料にしない（`field` と `rule_code` だけを出す）。
 */

import type { ClaimTimelineEntry } from "@/lib/types";

import { RuleCheckItem, type RuleCheckStatus } from "./RuleCheckItem";

const GROUP_LABELS: ReadonlyArray<{ group: string; label: string }> = [
  { group: "R-1", label: "画像・OCR 不備" },
  { group: "R-2", label: "使途・目的の欠落" },
  { group: "R-3", label: "同席者・取引先" },
  { group: "R-4", label: "数値整合" },
  { group: "R-5", label: "規程上限・事前申請" },
  { group: "R-6", label: "電帳法要件（模し）" },
];

export type RuleCheckEntry = {
  id: string;
  group: string;
  label: string;
  status: RuleCheckStatus;
  ruleCode: string | null;
  field: string | null;
};

export type RuleChecklistData = {
  evaluated: boolean;
  /** `STAGE2_EVALUATED` の集計（あれば根拠として出す） */
  blockingCount: number | null;
  warnCount: number | null;
  entries: RuleCheckEntry[];
};

/** タイムラインの Stage 2 行から、チェックリストの材料を作る（純関数）。 */
export function buildRuleChecks(
  timeline: readonly ClaimTimelineEntry[],
): RuleChecklistData {
  const stage2 = timeline.filter((entry) => entry.stage === "STAGE2_RULE");
  const evaluatedRow = stage2.find((entry) => entry.event_code === "STAGE2_EVALUATED");
  const evaluated = evaluatedRow !== undefined;
  const blockingCount = readNumber(evaluatedRow?.output_snapshot, "blocking_count");
  const warnCount = readNumber(evaluatedRow?.output_snapshot, "warn_count");

  const fired = stage2.filter(
    (entry) => entry.rule_code !== null && entry.event_code !== "STAGE2_EVALUATED",
  );

  const entries: RuleCheckEntry[] = [];
  for (const { group, label } of GROUP_LABELS) {
    const rows = fired.filter(
      (row) => readString(row.output_snapshot, "group") === group,
    );
    if (rows.length === 0) {
      entries.push({
        id: `${group}-${evaluated ? "pass" : "not-run"}`,
        group,
        label,
        status: evaluated ? "pass" : "not_run",
        ruleCode: null,
        field: null,
      });
      continue;
    }
    for (const row of rows) {
      const level = readString(row.output_snapshot, "level");
      entries.push({
        id: `${group}-${row.id}`,
        group,
        label,
        status: level === "WARN" ? "warn" : "fail",
        ruleCode: row.rule_code ?? readString(row.output_snapshot, "error_code"),
        field: readString(row.output_snapshot, "field"),
      });
    }
  }

  return { evaluated, blockingCount, warnCount, entries };
}

export function RuleChecklist({
  timeline,
  title = "T-1 検証チェックリスト",
}: {
  timeline: readonly ClaimTimelineEntry[];
  title?: string;
}) {
  const data = buildRuleChecks(timeline);
  const failed = data.entries.filter((entry) => entry.status === "fail").length;
  const warned = data.entries.filter((entry) => entry.status === "warn").length;

  return (
    <section aria-label={title} className="panel">
      <div className="flex flex-wrap items-baseline justify-between gap-1">
        <h3 className="text-body font-medium text-ink">{title}</h3>
        <p className="text-meta text-ink-muted tabular-nums">
          {data.evaluated
            ? `評価済み / 不合格 ${failed} 件 / 警告 ${warned} 件`
            : "Stage 2 は未実行です"}
        </p>
      </div>
      <ul className="mt-2">
        {data.entries.map((entry) => (
          <RuleCheckItem
            key={entry.id}
            group={entry.group}
            label={entry.label}
            status={entry.status}
            ruleCode={entry.ruleCode}
            field={entry.field}
          />
        ))}
      </ul>
      {data.evaluated ? (
        <p className="mt-2 text-meta text-ink-muted tabular-nums">
          Stage 2 の集計: 不合格 {data.blockingCount ?? "—"} 件 / 警告 {data.warnCount ?? "—"} 件
        </p>
      ) : null}
    </section>
  );
}

function readString(
  snapshot: Record<string, unknown> | null | undefined,
  key: string,
): string | null {
  const value = snapshot?.[key];
  return typeof value === "string" ? value : null;
}

function readNumber(
  snapshot: Record<string, unknown> | null | undefined,
  key: string,
): number | null {
  const value = snapshot?.[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}
