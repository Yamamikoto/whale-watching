"use client";

/**
 * 監査ログ・KPI・閾値チューニング（設計書 §7.4）。
 *
 * - KPI は**数字の stat card**（sparkline なし）+ 期間 + 比較対象
 * - メインチャートは 1 つ（判定内訳のランク付きリスト）
 * - KPI 定義へのリンク、閾値は数値入力 + 影響レンジ + 変更履歴
 * - 改ざん検証パネル、監査タイムライン（`trace_id` はコピー可）、`llm_calls` は別パネル
 *
 * 取得はすべてブラウザ側の `fetch`（§6.1 の同一オリジン方針に従い `/api/v1` だけを呼ぶ）。
 * 値が取れないものは 0 にせず空状態として出す（§7.6・§7.4）。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { AppShell, useShell } from "@/components/AppShell";
import { AuditTimeline, type AuditEventRow } from "@/components/AuditTimeline";
import { AuditVerifyPanel, type VerifyResult } from "@/components/AuditVerifyPanel";
import { KpiStatCard } from "@/components/KpiStatCard";
import { StateEmpty } from "@/components/StateEmpty";
import { StateError } from "@/components/StateError";
import { StateLoading } from "@/components/StateLoading";
import {
  ThresholdEditor,
  type ThresholdHistoryItem,
  type ThresholdItem,
} from "@/components/ThresholdEditor";
import { TriageChart, type TriageBucket } from "@/components/TriageChart";
import {
  EMPTY_VALUE,
  formatDateTime,
  formatDateRange,
  formatCount,
  formatCountWithUnit,
  formatDurationMs,
  formatRate,
  formatRounds,
} from "@/lib/format";

/** §6.8 の `dataset`（DEMO-30 だけを許す。§7.4 の比較対象と同じ語）。 */
const DATASET = "DEMO-30";

type KpiMetric = {
  code: string;
  label: string;
  definition: string;
  value: number | null;
  numerator: number | null;
  denominator: number;
  target_operator: string;
  target_value: number;
  met: boolean | null;
};

type KpiResponse = {
  dataset: string;
  period_from: string;
  period_to: string;
  period_timezone: string;
  population_claims: number;
  excluded_mock_claims: number;
  metrics: KpiMetric[];
  generated_at: string;
};

type ApiEventsResponse = {
  items: Array<{
    id: number;
    chain_seq: number;
    trace_id: string;
    claim_id: number | null;
    claim_no: string | null;
    stage: string;
    event_code: string;
    actor_type: string;
    actor_user_code: string | null;
    rule_code: string | null;
    model: string | null;
    prompt_version: string | null;
    llm_mode: string | null;
    input_snapshot: Record<string, unknown> | null;
    output_snapshot: Record<string, unknown> | null;
    execution_time_ms: number;
    prev_hash: string;
    row_hash: string;
    created_at: string;
  }>;
  next_cursor: string | null;
  period_from: string;
  period_to: string;
};

/** §6.8 `POST /audit/verify` の応答（camelCase に寄せるのは画面側だけ）。 */
type ApiVerifyResponse = {
  valid: boolean;
  first_mismatch_id: number | null;
  checked_rows: number;
  chain_length: number;
};

type ClaimsListResponse = {
  items: Array<{ status: string; confidence_score: number | null }>;
  summary: {
    green: number;
    yellow: number;
    red: number;
    returned: number;
    needs_human: number;
  };
};

type CsrfResponse = { csrf_token: string };

type ErrorBody = { error?: { code?: string; message?: string; trace_id?: string } };

export default function AuditPage() {
  return (
    <AppShell>
      <AuditContent />
    </AppShell>
  );
}

function AuditContent() {
  const { session } = useShell();
  const role = session?.user.role_code ?? null;

  const [period, setPeriod] = useState<{ from: string; to: string }>({
    from: "",
    to: "",
  });
  const [kpi, setKpi] = useState<KpiResponse | null>(null);
  const [kpiError, setKpiError] = useState<string | null>(null);
  const [kpiLoading, setKpiLoading] = useState(true);

  const [summary, setSummary] = useState<ClaimsListResponse["summary"] | null>(
    null,
  );
  /** 影響レンジの試算に使う（§7.4「この 2 件の伝票が Green に変わります」。一覧のスコアから出す） */
  const [samples, setSamples] = useState<
  Array<{ status: string; confidence: number | null }>
  >([]);
  const [events, setEvents] = useState<AuditEventRow[] | null>(null);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [eventsLoading, setEventsLoading] = useState(true);

  const [thresholds, setThresholds] = useState<ThresholdItem[] | null>(null);
  const [history, setHistory] = useState<ThresholdHistoryItem[]>([]);
  const [thresholdsError, setThresholdsError] = useState<string | null>(null);

  const [nonce, setNonce] = useState(0);
  const csrfRef = useRef<string | null>(null);

  const reload = useCallback(() => setNonce((current) => current + 1), []);

  const fetchCsrf = useCallback(async (): Promise<string> => {
    if (csrfRef.current) return csrfRef.current;
    const response = await fetch("/api/v1/auth/csrf-token", {
      method: "GET",
      credentials: "include",
    });
    const body = (await response.json()) as CsrfResponse;
    csrfRef.current = body.csrf_token;
    return body.csrf_token;
  }, []);

  // KPI（§6.8 / §8.3）。期間を絞る場合は JST の日付で渡し、サーバ側が UTC 境界へ変換する。
  useEffect(() => {
    const controller = new AbortController();
    async function load(): Promise<void> {
      setKpiLoading(true);
      setKpiError(null);
      try {
        const query = new URLSearchParams({ dataset: DATASET });
        if (period.from) query.set("from", period.from);
        if (period.to) query.set("to", period.to);
        const response = await fetch(`/api/v1/audit/kpi?${query.toString()}`, {
          credentials: "include",
          headers: { Accept: "application/json" },
          signal: controller.signal,
        });
        const body = await readBody<KpiResponse & ErrorBody>(response);
        if (!response.ok) {
          setKpiError(body?.error?.message ?? "KPI を読み込めませんでした。");
          setKpi(null);
          return;
        }
        setKpi(body as KpiResponse);
      } catch (error) {
        if (controller.signal.aborted) return;
        setKpiError("接続できませんでした。時間をおいて再試行してください。");
      } finally {
        if (!controller.signal.aborted) setKpiLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [nonce, period]);

  // 判定内訳（メインチャート）と影響レンジの試算は、一覧の集計 1 つとスコアから作る（§6.0(c「集計は 1 つ」）。
  useEffect(() => {
    const controller = new AbortController();
    async function load(): Promise<void> {
      setEventsLoading(true);
      setEventsError(null);
      try {
        const query = new URLSearchParams({ limit: "100" });
        if (period.from) query.set("from", period.from);
        if (period.to) query.set("to", period.to);
        const [claimsResponse, eventsResponse] = await Promise.all([
          fetch("/api/v1/claims?limit=100", {
            credentials: "include",
            headers: { Accept: "application/json" },
            signal: controller.signal,
          }),
          fetch(`/api/v1/audit/events?${query.toString()}`, {
            credentials: "include",
            headers: { Accept: "application/json" },
            signal: controller.signal,
          }),
        ]);
        const claimsBody = await readBody<ClaimsListResponse & ErrorBody>(
          claimsResponse,
        );
        const eventsBody = await readBody<ApiEventsResponse & ErrorBody>(eventsResponse);
        if (!claimsResponse.ok || !eventsResponse.ok) {
          setEventsError(
            claimsBody?.error?.message ??
              eventsBody?.error?.message ??
              "監査ログを読み込めませんでした。",
          );
          return;
        }
        setSummary(claimsBody.summary);
        setSamples(claimsBody.items.map((item) => ({
          status: item.status,
          confidence: item.confidence_score,
        })));
        setEvents(toRows(eventsBody));
      } catch {
        if (controller.signal.aborted) return;
        setEventsError("接続できませんでした。時間をおいて再試行してください。");
      } finally {
        if (!controller.signal.aborted) setEventsLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [nonce, period]);

  // 閾値と変更履歴（§7.4。§4.14 の `thresholds_audit` をそのまま時系列に出す）。
  useEffect(() => {
    const controller = new AbortController();
    async function load(): Promise<void> {
      setThresholdsError(null);
      try {
        const response = await fetch("/api/v1/configs/thresholds", {
          credentials: "include",
          headers: { Accept: "application/json" },
          signal: controller.signal,
        });
        const body = await readBody<ThresholdsResponse & ErrorBody>(response);
        if (!response.ok) {
          setThresholdsError(body?.error?.message ?? "設定を読み込めませんでした。");
          return;
        }
        setThresholds(toThresholdItems(body));
        setHistory(toHistoryItems(body));
      } catch {
        if (controller.signal.aborted) return;
        setThresholdsError("接続できませんでした。時間をおいて再試行してください。");
      }
    }
    void load();
    return () => controller.abort();
  }, [nonce]);

  const runVerify = useCallback(
    async (input: {
      claimId: number | null;
      fromId: number;
    }): Promise<VerifyResult | { errorMessage: string; traceId: string | null }> => {
      try {
        const csrf = await fetchCsrf();
        const response = await fetch("/api/v1/audit/verify", {
          method: "POST",
          credentials: "include",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRF-Token": csrf,
          },
          body: JSON.stringify(
            input.claimId === null
              ? { from_id: input.fromId }
              : { claim_id: input.claimId },
          ),
        });
        const body = await readBody<ApiVerifyResponse & ErrorBody>(response);
        if (!response.ok) {
          return {
            errorMessage: body?.error?.message ?? "検証できませんでした。",
            traceId: body?.error?.trace_id ?? null,
          };
        }
        return {
          valid: Boolean(body.valid),
          firstMismatchId: body.first_mismatch_id ?? null,
          checkedRows: Number(body.checked_rows ?? 0),
          chainLength: Number(body.chain_length ?? 0),
        };
      } catch {
        return {
          errorMessage: "接続できませんでした。時間をおいて再試行してください。",
          traceId: null,
        };
      }
    },
    [fetchCsrf],
  );

  const saveThresholds = useCallback(
    async (changes: Record<string, string>, comment: string) => {
      try {
        const csrf = await fetchCsrf();
        const response = await fetch("/api/v1/configs/thresholds", {
          method: "PUT",
          credentials: "include",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRF-Token": csrf,
          },
          body: JSON.stringify({
            thresholds: changes,
            ...(comment ? { comment } : {}),
          }),
        });
        const body = await readBody<{ items: unknown[] } & ErrorBody>(response);
        if (!response.ok) {
          return {
            ok: false,
            message: body?.error?.message ?? "変更できませんでした。",
          };
        }
        reload();
        return { ok: true, message: "変更しました（監査に記録済み）。" };
      } catch {
        return { ok: false, message: "接続できませんでした。時間をおいてください。" };
      }
    },
    [fetchCsrf, reload],
  );

  /**
   * 変更後の影響レンジ（§7.4「スライダーでなく数値入力 + 現在値 + 変更後の影響レンジ
   * （「この 2 件の伝票が Green に変わります」）」。一覧が返す AI スコアだけを材料にする。
   */
  const impactFor = useCallback(
    (key: string, candidate: string): string | null => {
      const current = thresholds?.find((item) => item.key === key)?.value;
      return impactPreview({ key, candidate, currentValue: current, samples });
    },
    [samples, thresholds],
  );

  const periodLabel = kpi
    ? formatDateRange(kpi.period_from, kpi.period_to)
    : period.from || period.to
      ? `${period.from || "指定なし"} 〜 ${period.to || "指定なし"}`
      : "過去 31 日（既定）";

  const buckets = useMemo(() => bucketsFrom(summary), [summary]);

  const canVerify =
    role === "ACCOUNTING" || role === "ADMIN" || role === "AUDITOR";
  const canEditThresholds = role === "ADMIN";

  return (
    <div className="page-container">
      <header className="flex flex-wrap items-end justify-between gap-1">
        <div>
          <h1 className="page-title">監査ログ・KPI・閾値チューニング</h1>
          <p className="mt-1 text-caption text-ink-secondary">
            比較対象 {DATASET} / 期間 {periodLabel}
          </p>
        </div>
        <form
          className="flex flex-wrap items-end gap-1"
          onSubmit={(event) => {
            event.preventDefault();
            reload();
          }}
        >
          <div>
            <label className="field-label" htmlFor="audit-from">
              期間（JST。未指定は過去 31 日）
            </label>
            <div className="flex items-center gap-1">
              <input
                id="audit-from"
                type="date"
                className="field-input"
                value={period.from}
                onChange={(event) =>
                  setPeriod((current) => ({ ...current, from: event.target.value }))
                }
              />
              <span className="text-caption text-ink-muted">から</span>
              <input
                id="audit-to"
                type="date"
                className="field-input"
                value={period.to}
                onChange={(event) =>
                  setPeriod((current) => ({ ...current, to: event.target.value }))
                }
              />
            </div>
          </div>
          <button type="submit" className="btn-secondary">
            絞り込む
          </button>
        </form>
      </header>

      {/* KPI（§7.4。sparkline なしの数字カード。§8.3 の定義・分子・分母・目標を必ず添える） */}
      <section aria-label="KPI" className="mt-6">
        <h2 className="section-label">KPI</h2>
        {kpiLoading ? <StateLoading rows={4} message="KPI を読み込んでいます" /> : null}
        {kpiError ? (
          <StateError message={kpiError} retryable onRetry={reload} />
        ) : null}
        {!kpiLoading && !kpiError && kpi ? (
          kpi.metrics.length === 0 ? (
            <StateEmpty
              title="表示できる KPI がありません"
              reason="対象期間に提出済みの伝票がありません。"
              countEvidence={`対象 ${formatCountWithUnit(kpi.population_claims)}`}
            />
          ) : (
            <>
              <p className="mb-3 text-caption text-ink-secondary">
                対象 {formatCount(kpi.population_claims)} 件 / モック判定として除外{" "}
                {formatCount(kpi.excluded_mock_claims)} 件（§8.3「デモと実結果を混ぜない」）
                <span className="ml-1">
                  生成 {formatDateTime(kpi.generated_at)}
                </span>
              </p>
              <div className="grid gap-3 md:grid-cols-3">
                {kpi.metrics.map((metric) => (
                  <KpiStatCard
                    key={metric.code}
                    code={metric.code}
                    label={metric.label}
                    value={metric.value}
                    display={displayFor(metric)}
                    numerator={metric.numerator}
                    denominator={metric.denominator}
                    targetOperator={metric.target_operator}
                    targetValue={metric.target_value}
                    met={metric.met}
                    definition={metric.definition}
                  />
                ))}
              </div>
            </>
          )
        ) : null}
      </section>

      {/* メインチャートは 1 つ（§7.4）。 */}
      <section aria-label="判定内訳" className="mt-8">
        {eventsLoading ? <StateLoading rows={4} message="判定内訳を読み込んでいます" /> : null}
        {eventsError ? (
          <StateError message={eventsError} retryable onRetry={reload} />
        ) : null}
        {!eventsLoading && !eventsError && buckets ? (
          <TriageChart
            total={buckets.total}
            buckets={buckets.items}
            comparison={DATASET}
            periodLabel={periodLabel}
          />
        ) : null}
      </section>

      <div className="mt-8 grid gap-8 xl:grid-cols-2">
        <AuditVerifyPanel
          allowed={canVerify}
          disallowedReason="改ざん検証を実行できるのは経理・管理者・監査役です（§6.10）。"
          onVerify={runVerify}
        />
        <ThresholdEditor
          canEdit={canEditThresholds}
          actorRoleCode={role}
          items={thresholds ?? []}
          history={history}
          onSubmit={saveThresholds}
          impactFor={impactFor}
        />
      </div>

      {/* llm_calls は別パネル（§7.4）。§4.12 の本文・トークン・失敗理由は API が返さないため、
          取れる語（モード・プロンプト版・実行時間）だけを並べ、残りは未取得と書く。 */}
      <section aria-label="LLM 呼び出し" className="mt-8">
        <LlmCallsPanel events={events ?? []} loading={eventsLoading} />
      </section>

      <section aria-label="監査タイムライン" className="mt-8">
        {eventsLoading ? (
          <StateLoading rows={4} message="監査ログを読み込んでいます" />
        ) : null}
        {!eventsLoading && events ? (
          <AuditTimeline
            events={events}
            periodLabel={periodLabel}
            totalCount={events.length}
            claimHref={(row) =>
              row.claimId === null ? null : `/claims/${String(row.claimId)}`
            }
          />
        ) : null}
      </section>
    </div>
  );
}

/** §8.3 の指標表示（レートは値そのもの、回数は小数 2 桁。計算不能は「—」で、0 を作らない。§7.0）。 */
function displayFor(metric: KpiMetric): string {
  if (metric.value === null) return EMPTY_VALUE;
  if (metric.code === "avg_resubmit_rounds") return formatRounds(metric.value);
  return formatRate(metric.value);
}

/** §4.11 の Stage 3（判定）で Green / Yellow / Red を分ける語（一覧の `status` と同じ）。 */
const STAGE3_STATUSES = new Set([
  "AUTO_APPROVED",
  "NEEDS_REVIEW_YELLOW",
  "NEEDS_REVIEW_RED",
]);

/**
 * 変更後の影響レンジ（§7.4「この 2 件の伝票が Green に変わります」）。
 * 一覧が返す AI スコアだけを材料に、現在値との差分で出す（画面側で勝手に丸めない）。
 */
function impactPreview(input: {
  key: string;
  candidate: string;
  currentValue: string | undefined;
  samples: ReadonlyArray<{ status: string; confidence: number | null }>;
}): string | null {
  if (!input.candidate.trim()) return null;
  const next = Number(input.candidate);
  if (!Number.isFinite(next)) return "数値を入力してください";
  if (input.currentValue === undefined) {
    return "現在値を取得できないため、試算できません";
  }
  const current = Number(input.currentValue);
  if (!Number.isFinite(current)) {
    return "現在値が数値ではないため、試算できません";
  }

  const scored = input.samples.filter(
    (sample) =>
      sample.confidence !== null && STAGE3_STATUSES.has(sample.status),
  );
  if (scored.length === 0) {
    return `試算できる伝票がありません（取得した ${formatCount(input.samples.length)} 件の中に Stage 3 の判定がありません）`;
  }

  const at = (confidence: number, threshold: number): boolean =>
    confidence >= threshold;
  let toTarget = 0;
  let fromTarget = 0;
  for (const sample of scored) {
    const confidence = sample.confidence;
    if (confidence === null) continue;
    if (input.key === "green_threshold") {
      const before = at(confidence, current);
      const after = at(confidence, next);
      if (!before && after) toTarget += 1;
      if (before && !after) fromTarget += 1;
    } else if (input.key === "yellow_threshold") {
      // Yellow 以上（人手確認の中でも軽め）の範囲が動く（§4.11 の Red / Yellow の分かれ目）
      const before = confidence >= current;
      const after = confidence >= next;
      if (!before && after) toTarget += 1;
      if (before && !after) fromTarget += 1;
    } else {
      return "この設定キーの影響レンジは、一覧の AI スコアからは算出できません";
    }
  }

  const name = input.key === "green_threshold" ? "Green（自動承認）" : "人手確認の中でも軽め";
  if (toTarget === 0 && fromTarget === 0) {
    return `この値では ${formatCount(scored.length)} 件の判定に動きがありません（現在値 ${input.currentValue} と同じです）`;
  }
  return `この設定にすると ${formatCount(toTarget)} 件の伝票が ${name} に変わり、${formatCount(fromTarget)} 件が ${name} ではなくなります（対象 ${formatCount(scored.length)} 件で試算）`;
}

function bucketsFrom(
  summary: ClaimsListResponse["summary"] | null,
): { total: number; items: TriageBucket[] } | null {
  if (!summary) return null;
  const humanReturned = Math.max(
    0,
    summary.needs_human - summary.yellow - summary.red,
  );
  const items: TriageBucket[] = [
    {
      status: "AUTO_APPROVED",
      count: summary.green,
      href: "/claims?status=AUTO_APPROVED",
    },
    {
      status: "NEEDS_REVIEW_YELLOW",
      count: summary.yellow,
      href: "/claims?status=NEEDS_REVIEW_YELLOW",
    },
    {
      status: "NEEDS_REVIEW_RED",
      count: summary.red,
      href: "/claims?status=NEEDS_REVIEW_RED",
    },
    {
      status: "RETURNED_BY_AI",
      count: summary.returned,
      href: "/claims?status=RETURNED_BY_AI",
    },
    {
      status: "RETURNED_BY_HUMAN",
      count: humanReturned,
      href: "/claims?status=RETURNED_BY_HUMAN",
    },
  ];
  const total = items.reduce((current, bucket) => current + bucket.count, 0);
  return { total, items };
}

/** `GET /audit/events` の snake_case を §7.4 の形へ寄せる（一覧の列は §4.13 のまま）。 */
function toRows(body: ApiEventsResponse): AuditEventRow[] {
  return (body.items ?? []).map((item) => ({
    id: Number(item.id),
    chainSeq: Number(item.chain_seq),
    traceId: String(item.trace_id),
    claimId: item.claim_id === null ? null : Number(item.claim_id),
    claimNo: item.claim_no ?? null,
    stage: String(item.stage),
    eventCode: String(item.event_code),
    actorType: String(item.actor_type),
    actorUserCode: item.actor_user_code ?? null,
    ruleCode: item.rule_code ?? null,
    model: item.model ?? null,
    promptVersion: item.prompt_version ?? null,
    llmMode: item.llm_mode ?? null,
    executionTimeMs: Number(item.execution_time_ms),
    prevHash: String(item.prev_hash),
    rowHash: String(item.row_hash),
    createdAt: String(item.created_at),
    inputSnapshot: item.input_snapshot ?? null,
    outputSnapshot: item.output_snapshot ?? null,
  }));
}

type ThresholdsResponse = {
  items: Array<{
    key: string;
    value: string;
    value_type: string;
    allowed_min: string | null;
    allowed_max: string | null;
    description: string | null;
    updated_at: string | null;
    updated_by_user_code: string | null;
  }>;
  history: Array<{
    id: number;
    config_key: string;
    old_value: string | null;
    new_value: string;
    effective_from: string;
    updated_by_user_code: string | null;
    comment: string | null;
    created_at: string;
  }>;
};

function toThresholdItems(body: ThresholdsResponse): ThresholdItem[] {
  return (body.items ?? []).map((row) => ({
    key: row.key,
    value: row.value,
    valueType: row.value_type,
    allowedMin: row.allowed_min,
    allowedMax: row.allowed_max,
    description: row.description,
    updatedAt: row.updated_at,
    updatedBy: row.updated_by_user_code,
  }));
}

function toHistoryItems(body: ThresholdsResponse): ThresholdHistoryItem[] {
  return (body.history ?? []).map((row) => ({
    id: Number(row.id),
    configKey: row.config_key,
    oldValue: row.old_value,
    newValue: row.new_value,
    effectiveFrom: row.effective_from,
    updatedBy: row.updated_by_user_code,
    comment: row.comment,
    createdAt: row.created_at,
  }));
}

/** LLM 呼び出しの別パネル（§7.4。本文・トークンは API が返さないため、取れる語だけを出す）。 */
function LlmCallsPanel({
  events,
  loading,
}: {
  events: readonly AuditEventRow[];
  loading: boolean;
}) {
  const rows = events.filter((event) => event.llmMode !== null);
  return (
    <section className="panel-raised" aria-labelledby="llm-title">
      <h2 id="llm-title" className="text-subhead font-medium text-ink">
        LLM 呼び出し
      </h2>
      <p className="mt-1 text-caption text-ink-secondary">
        監査ログのうち `llm_mode` を持つ行だけを並べます。実体の本文・トークン・失敗理由は
        API が返していないため、この画面には出しません（§4.12 の列は別系統）。
      </p>
      {loading ? <StateLoading rows={4} message="読み込んでいます" /> : null}
      {!loading && rows.length === 0 ? (
        <StateEmpty
          title="LLM を呼んだ記録はありません"
          reason="取得した監査ログに `llm_mode` を持つ行がありませんでした。"
          countEvidence={`取得した監査ログ ${formatCount(events.length)} 行のうち 0 行`}
        />
      ) : null}
      {!loading && rows.length > 0 ? (
        <div className="mt-3 overflow-x-auto">
          <table>
            <caption className="sr-only">LLM 呼び出しの内訳</caption>
          <thead>
            <tr>
              <th scope="col">日時</th>
              <th scope="col">イベント</th>
              <th scope="col">モード</th>
              <th scope="col">モデル</th>
              <th scope="col">プロンプト版</th>
              <th scope="col">実行時間</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={`llm-${row.id}`}>
                <td className="tabular-nums">{formatDateTime(row.createdAt)}</td>
                <td>{row.eventCode}</td>
                <td>{row.llmMode}</td>
                <td>{row.model ?? EMPTY_VALUE}</td>
                <td>{row.promptVersion ?? EMPTY_VALUE}</td>
                <td className="tabular-nums">
                  {formatDurationMs(row.executionTimeMs)}
                </td>
              </tr>
            ))}
          </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}

async function readBody<T>(response: Response): Promise<T> {
  const text = await response.text();
  if (!text) return {} as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    return {} as T;
  }
}
