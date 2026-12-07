"use client";

/**
 * 事前チェック（T-1 + T-2）のインライン表示（設計書 §7.2「リアルタイム不備ガイド:
 * `field` を赤枠で囲み、修正アクションをカード 1 枚で提示する。**「警告 0 件」を演出しない**
 * （空状態は『不備なし』ではなく『確認済み』と出す）」、§6.3 の `derived`）。
 *
 * - 業務上の不備は 200 + `is_valid: false` で返る（4xx にしない。§6.3）。ここでは赤/amber の
 *   カードで理由と提案アクションを出す。赤は不合格（BLOCK）、amber は警告（WARN）だけに使う。
 * - 生 OCR・PII は表示しない（API も返さない。ADR-03）。
 */

import { CircleAlert, CircleCheck, CircleX, FlaskConical } from "lucide-react";

import type { ApiError } from "@/lib/api";
import { formatCount, formatYen } from "@/lib/format";
import { tokens } from "@/lib/design-tokens";
import type { PreCheckFinding, PreCheckResponse } from "@/lib/types";
import { StateError } from "./StateError";

const ACTION_LABELS: Record<string, string> = {
  ATTACH_RECEIPT: "原本を添付する",
  INPUT_PURPOSE: "使途を具体的に書く",
  INPUT_ATTENDEES: "同席者の人数・社外名を入れる",
  CHECK_TRANSITIONAL_80: "80% 経過措置のチェックを見直す",
  INPUT_BREAKF_AMOUNT: "朝食代の内訳を入れる",
  FIX_AMOUNT: "金額の内訳を直す",
  SELECT_ACCOUNT: "勘定科目を選び直す",
  CONTACT_ACCOUNTING: "経理に確認する",
};

const FIELD_LABELS: Record<string, string> = {
  purpose_text: "使途",
  selected_account_code: "勘定科目",
  total_amount: "合計金額",
  claim_date: "発生日",
  pre_approval_no: "事前申請番号",
  item_kind: "種別",
  vendor_name: "支払先",
  receipt_date: "発行日",
  amount_excl_tax: "税抜金額",
  tax_amount: "消費税",
  amount_incl_tax: "税込金額",
  tax_rate: "税率",
  invoice_t_number: "T 番号",
  is_transitional_80: "80% 経過措置",
  stay_start_date: "宿泊開始日",
  nights: "泊数",
  meal_breakfast_amount: "朝食代",
  receipt_file_id: "原本",
  is_invoice_valid: "T 番号の照合",
  internal: "社内人数",
  external: "社外人数",
  external_companies: "社外名",
};

export type PrecheckInlineProps = {
  result: PreCheckResponse | null;
  /** 直近のチェックから入力を変えた（「確認済み」を古い結果のまま出さない） */
  stale?: boolean;
  error?: ApiError | null;
  onRetry?: () => void;
};

export function PrecheckInline({ result, stale = false, error = null, onRetry }: PrecheckInlineProps) {
  if (error) {
    return <StateError code={error.code} message={error.message} traceId={error.traceId} retryable onRetry={onRetry} />;
  }
  if (!result) {
    return (
      <section aria-label="事前チェックの結果" className="panel" role="status">
        <h3 className="text-body font-medium text-ink">事前チェック</h3>
        <p className="mt-1 max-w-prose text-caption text-ink-secondary">
          まだ実行していません。入力後に「AI 事前チェック」を押すと、決定論ルール（T-1）と
          入力欄ごとのガイド（T-2）を確認できます。LLM は呼びません。
        </p>
      </section>
    );
  }

  const blocking = result.blocking;
  const warnings = result.warnings;
  const valid = result.is_valid && blocking.length === 0;

  return (
    <section aria-label="事前チェックの結果" className="panel" data-testid="precheck-result">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-1 text-body font-medium text-ink">
          {valid ? (
            <CircleCheck
              aria-hidden="true"
              size={tokens.icon.sizeDefault}
              strokeWidth={tokens.icon.strokeWidth}
              style={{ color: tokens.semantic.green.dot }}
            />
          ) : (
            <CircleAlert
              aria-hidden="true"
              size={tokens.icon.sizeDefault}
              strokeWidth={tokens.icon.strokeWidth}
              style={{ color: tokens.semantic.amber.dot }}
            />
          )}
          {valid ? "確認済み" : "確認が必要な項目があります"}
        </h3>
        <p className="text-meta text-ink-muted tabular-nums">
          不合格 {formatCount(blocking.length)} 件 / 警告 {formatCount(warnings.length)} 件 /{" "}
          {formatCount(result.latency_ms)} ms / ルール {result.rule_engine_version}
        </p>
      </div>

      {stale ? (
        <p className="mt-2 text-caption text-warning" role="status">
          入力が変わっています。表示中の結果は前回のチェック時点のものです。
        </p>
      ) : null}

      <dl className="mt-3 grid gap-3 sm:grid-cols-3">
        <div>
          <dt className="field-label">期限の残り</dt>
          <dd className="text-caption text-ink tabular-nums">
            {result.derived.expiry_days_left === null
              ? "—"
              : `${formatCount(result.derived.expiry_days_left)} 日`}
          </dd>
        </div>
        <div>
          <dt className="field-label">1 人あたり</dt>
          <dd className="text-caption text-ink tabular-nums">
            {formatYen(result.derived.per_person_amount)}
          </dd>
        </div>
        <div>
          <dt className="field-label">期待税額（切捨て）</dt>
          <dd className="text-caption text-ink tabular-nums">
            {formatYen(result.derived.expected_tax_amount)}
          </dd>
        </div>
      </dl>

      {blocking.length > 0 ? (
        <div className="mt-4">
          <h4 className="text-caption font-medium text-danger">不合格（このまま提出すると AI 差戻しになります）</h4>
          <ul className="mt-1 flex flex-col gap-1">
            {blocking.map((finding) => (
              <FindingCard key={`${finding.error_code}-${finding.field}`} finding={finding} tone="danger" />
            ))}
          </ul>
        </div>
      ) : null}

      {warnings.length > 0 ? (
        <div className="mt-4">
          <h4 className="text-caption font-medium text-warning">警告（提出はできますが、確認してください）</h4>
          <ul className="mt-1 flex flex-col gap-1">
            {warnings.map((finding) => (
              <FindingCard key={`${finding.error_code}-${finding.field}`} finding={finding} tone="warning" />
            ))}
          </ul>
        </div>
      ) : null}

      {valid ? (
        <p className="mt-3 flex items-start gap-1 text-caption text-ink-secondary">
          <FlaskConical
            aria-hidden="true"
            size={tokens.icon.sizeSmall}
            strokeWidth={tokens.icon.strokeWidth}
            className="mt-1 shrink-0"
          />
          <span>
            決定論ルールの範囲では不備は見つかりませんでした。この結果は提出後の AI 判定を保証するものではありません。
          </span>
        </p>
      ) : null}
    </section>
  );
}

function FindingCard({ finding, tone }: { finding: PreCheckFinding; tone: "danger" | "warning" }) {
  const isDanger = tone === "danger";
  const Icon = isDanger ? CircleX : CircleAlert;
  return (
    <li
      className={
        isDanger
          ? "rounded-card border border-danger-border bg-danger-surface p-3"
          : "rounded-card border border-warning-border bg-warning-surface p-3"
      }
    >
      <div className="flex flex-wrap items-start gap-2">
        <Icon
          aria-hidden="true"
          size={tokens.icon.sizeSmall}
          strokeWidth={tokens.icon.strokeWidth}
          className="mt-1 shrink-0"
          style={{ color: isDanger ? tokens.semantic.red.dot : tokens.semantic.amber.dot }}
        />
        <div className="min-w-0 flex-1">
          <p className={isDanger ? "text-caption font-medium text-danger" : "text-caption font-medium text-warning"}>
            {fieldLabel(finding.field)}
          </p>
          <p className="mt-1 text-caption text-ink-secondary">{finding.message}</p>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-meta text-ink-muted">
            <span className="mono">{finding.error_code}</span>
            <span className="mono">{finding.field}</span>
            <span>グループ {finding.group}</span>
            <span>
              推奨アクション: {ACTION_LABELS[finding.suggested_action] ?? finding.suggested_action}
            </span>
          </p>
        </div>
      </div>
    </li>
  );
}

/** `receipt_items[0].invoice_t_number` を「明細 1 の T 番号」にする（画面の項目名に寄せる）。 */
export function fieldLabel(field: string): string {
  const itemMatch = /^receipt_items\[(\d+)\]\.([a-z_]+)$/.exec(field);
  if (itemMatch) {
    const index = Number(itemMatch[1] ?? "0") + 1;
    const name = FIELD_LABELS[itemMatch[2] ?? ""] ?? itemMatch[2] ?? field;
    return `明細 ${index} の ${name}`;
  }
  const name = FIELD_LABELS[field] ?? field;
  if (field.startsWith("attendees.")) return `同席者（${name}）`;
  return name;
}

/** 入力欄を赤枠にする対象か（明細のどの項目か）を返す（ページ側の枠付けに使う）。 */
export function parseItemField(
  field: string,
): { index: number; key: string } | null {
  const match = /^receipt_items\[(\d+)\]\.([a-z_]+)$/.exec(field);
  if (!match) return null;
  return { index: Number(match[1] ?? "0"), key: match[2] ?? "" };
}
