"use client";

/**
 * AI 判定の根拠と拒否権（設計書 §7.3「AI 判定根拠（T-3）: 推奨科目・rag_ref_codes・
 * `auto_approve_allowed=false` の理由（veto）を目立つ位置に」。§7.7 の `ReasonPanel`）。
 *
 * - 材料は監査タイムラインの `STAGE4_DECISION`（`output_snapshot` の gates / caps）だけ。
 *   画面がゲートを再計算しない（決定論の正はサーバー。§5.6）。
 * - veto の**理由本文**（`veto_reason`）は伝票詳細の応答に含まれないため、推測で書かず
 *   「本文は取得できない」と明示する（§7.0「検証できない主張を書かない」）。
 * - 科目は `account_codes` の参照データで名前を出す（コードだけを出さない）。
 */

import { CircleMinus, CircleX, ShieldAlert, ShieldCheck } from "lucide-react";

import { tokens } from "@/lib/design-tokens";
import { accountLabel, type ClaimTimelineEntry } from "@/lib/types";

type Gate = { gate: string; passed: boolean; reason: string };

const CAP_LABELS: Record<string, string> = {
  G1_BLOCK: "決定論ルールで不合格（自動承認に進めません）",
  G2_WARN_ONE: "警告 1 件のためスコア上限 0.92（自動承認の閾値に届きません）",
  G4_VETO: "AI の拒否権によりスコア上限 0.90（自動承認にしません）",
  G6_ACCOUNT_MISMATCH: "選択科目と AI 推奨科目が不一致のためスコア上限 0.86",
};

const GATE_ORDER = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8"] as const;

const GATE_LABELS: Record<string, string> = {
  G1: "決定論（不合格 0 件）",
  G2: "警告量",
  G3: "根拠（規程・過去仕訳）",
  G4: "AI の拒否権",
  G5: "実モデル経路",
  G6: "科目一致",
  G7: "スコア閾値",
  G8: "例外なし",
};

export type ReasonPanelProps = {
  timeline: readonly ClaimTimelineEntry[];
  selectedAccountCode: string;
  recommendedAccountCode: string | null;
  accountMatched: boolean | null;
};

export function ReasonPanel({
  timeline,
  selectedAccountCode,
  recommendedAccountCode,
  accountMatched,
}: ReasonPanelProps) {
  const stage4 = findStage4(timeline);
  const gates = stage4?.gates ?? [];
  const caps = stage4?.caps ?? [];
  const veto = gates.find((gate) => gate.gate === "G4" && !gate.passed) ?? null;
  const failedGates = gates.filter((gate) => !gate.passed);

  return (
    <section aria-label="AI 判定の根拠" className="panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-body font-medium text-ink">AI 判定の根拠（T-3）</h3>
        <span className="text-meta text-ink-muted tabular-nums">
          {gates.length === 0
            ? "Stage 4 は未実行"
            : `ゲート ${gates.length} 件中 ${failedGates.length} 件が不合格`}
        </span>
      </div>

      <dl className="mt-3 grid gap-3 sm:grid-cols-2">
        <div>
          <dt className="field-label">申請者が選択した科目</dt>
          <dd className="text-caption text-ink">{accountLabel(selectedAccountCode)}</dd>
        </div>
        <div>
          <dt className="field-label">AI の推奨科目</dt>
          <dd className="text-caption text-ink">
            {recommendedAccountCode ? accountLabel(recommendedAccountCode) : "推奨未確定"}
          </dd>
          <dd className="text-meta text-ink-muted">
            {accountMatched === null
              ? "一致判定は未記録です"
              : accountMatched
                ? "申請の科目と一致しています"
                : "申請の科目と一致していません（G6・スコア上限 0.86）"}
          </dd>
        </div>
      </dl>

      {veto ? (
        <div className="mt-4 flex items-start gap-2 rounded-card border border-warning-border bg-warning-surface p-4">
          <ShieldAlert
            aria-hidden="true"
            size={tokens.icon.sizeDefault}
            strokeWidth={tokens.icon.strokeWidth}
            style={{ color: tokens.semantic.amber.dot }}
          />
          <div>
            <p className="text-caption font-medium text-warning">
              AI の拒否権（auto_approve_allowed = false）
            </p>
            <p className="mt-1 text-caption text-ink-secondary">
              自動承認の条件を満たしていません。拒否の理由本文は伝票詳細の応答に含まれないため、
              この画面では表示できません（監査ログの {stage4?.id ?? "—"} 行に判定の入力・出力が残ります）。
            </p>
          </div>
        </div>
      ) : null}

      {caps.length > 0 ? (
        <div className="mt-4">
          <h4 className="text-caption font-medium text-ink">適用されたスコア上限</h4>
          <ul className="mt-1 flex flex-col gap-1">
            {caps.map((cap) => (
              <li key={cap} className="flex items-start gap-1 text-caption text-ink-secondary">
                <CircleMinus
                  aria-hidden="true"
                  size={tokens.icon.sizeSmall}
                  strokeWidth={tokens.icon.strokeWidth}
                  className="mt-1 shrink-0"
                  style={{ color: tokens.semantic.neutral.dot }}
                />
                <span>
                  {CAP_LABELS[cap] ?? cap}
                  <span className="mono ml-1 text-ink-muted">{cap}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="mt-4">
        <h4 className="text-caption font-medium text-ink">自動承認ゲート（G1〜G8）</h4>
        {gates.length === 0 ? (
          <p className="mt-1 text-caption text-ink-muted">
            Stage 4 の判定記録がありません。判定前のときは「未実行」と表示します。
          </p>
        ) : (
          <table className="mt-1">
            <caption className="sr-only">自動承認ゲートの合否</caption>
            <thead>
              <tr>
                <th scope="col">ゲート</th>
                <th scope="col">結果</th>
                <th scope="col">理由（サーバーの記録）</th>
              </tr>
            </thead>
            <tbody>
              {orderedGates(gates).map((gate) => (
                <tr key={gate.gate}>
                  <td>
                    <span className="mono">{gate.gate}</span>
                    <span className="ml-1 text-caption text-ink-secondary">
                      {GATE_LABELS[gate.gate] ?? ""}
                    </span>
                  </td>
                  <td>
                    <span className="flex items-center gap-1 text-meta">
                      {gate.passed ? (
                        <ShieldCheck
                          aria-hidden="true"
                          size={tokens.icon.sizeSmall}
                          strokeWidth={tokens.icon.strokeWidth}
                          style={{ color: tokens.semantic.green.dot }}
                        />
                      ) : (
                        <CircleX
                          aria-hidden="true"
                          size={tokens.icon.sizeSmall}
                          strokeWidth={tokens.icon.strokeWidth}
                          style={{ color: tokens.semantic.red.dot }}
                        />
                      )}
                      {gate.passed ? "通過" : "不合格"}
                    </span>
                  </td>
                  <td className="mono break-all">{gate.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}

function findStage4(
  timeline: readonly ClaimTimelineEntry[],
): { id: number; gates: Gate[]; caps: string[] } | null {
  const rows = timeline.filter((entry) => entry.stage === "STAGE4_DECISION");
  const row = rows.at(-1);
  if (!row || !row.output_snapshot) return null;
  const snapshot = row.output_snapshot;
  const gates = Array.isArray(snapshot.gates)
    ? snapshot.gates.flatMap((raw) => toGate(raw))
    : [];
  const caps = Array.isArray(snapshot.caps)
    ? snapshot.caps.filter((value): value is string => typeof value === "string")
    : [];
  return { id: row.id, gates, caps };
}

function toGate(raw: unknown): Gate[] {
  if (typeof raw !== "object" || raw === null) return [];
  const record = raw as Record<string, unknown>;
  if (typeof record.gate !== "string" || typeof record.passed !== "boolean") return [];
  return [
    {
      gate: record.gate,
      passed: record.passed,
      reason: typeof record.reason === "string" ? record.reason : "",
    },
  ];
}

/** サーバーの並びに G1〜G8 の基準順を重ね、未記録のゲートは作らない（補完しない）。 */
function orderedGates(gates: readonly Gate[]): Gate[] {
  const order: readonly string[] = GATE_ORDER;
  return [...gates].sort((a, b) => order.indexOf(a.gate) - order.indexOf(b.gate));
}
