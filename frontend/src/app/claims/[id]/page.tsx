"use client";

/**
 * 伝票詳細（設計書 §7.5）＝ Moments ①「判定タイムライン」。
 *
 * - ヘッダに伝票番号 + ハッシュロック印（Signature。認証済みの場所にだけ出す）。
 * - 親→子のチェーンを `resubmit_seq` 付きの番号付きリストで表示する。
 * - Stage × 人間操作のタイムラインを**この画面で最も密度の高い 1 ブロック**として描く。
 *   行は `FocusableTable` で ↑/↓ 移動でき、Enter で入出力 JSON を開く（§7.6）。
 * - 原本がない・参照できないときは「原本表示不可」をプレースホルダで誤魔化さず明示する（§3.4）。
 * - 生 OCR・生 purpose は API が返さないため、`masked_ocr_text` とマスク済み使途だけを出す（ADR-03）。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  ArrowLeft,
  ClipboardList,
  Lock,
  Printer,
  Send,
  ShieldCheck,
  Undo2,
} from "lucide-react";

import { AppShell, useShell } from "@/components/AppShell";
import { FocusableTable, type FocusableColumn } from "@/components/FocusableTable";
import { RagSourceCard, buildRagSources } from "@/components/RagSourceCard";
import { ReasonPanel } from "@/components/ReasonPanel";
import { ReceiptViewer } from "@/components/ReceiptViewer";
import { ResubmitChain } from "@/components/ResubmitChain";
import { RuleChecklist } from "@/components/RuleChecklist";
import { StateEmpty } from "@/components/StateEmpty";
import { StateConflictError, StateError, CopyToClipboard } from "@/components/StateError";
import { StateLoading } from "@/components/StateLoading";
import { TriageBadge } from "@/components/TriageBadge";
import { claimsApi, ensureApiError, isConflict, newIdempotencyKey, type ApiError } from "@/lib/api";
import { tokens } from "@/lib/design-tokens";
import {
  formatCount,
  formatDateTime,
  formatDurationMs,
  formatHash,
  formatRate,
  formatScore,
  formatYen,
  EMPTY_VALUE,
} from "@/lib/format";
import {
  accountLabel,
  type ClaimDetail,
  type ClaimTimelineEntry,
} from "@/lib/types";

const STAGE_LABELS: Record<string, string> = {
  STAGE0_AUTH: "受付・認証",
  STAGE1_OCR: "原本・OCR",
  STAGE2_RULE: "決定論ルール",
  STAGE2_FAIL: "AI 差戻し",
  STAGE3_RAG: "検索・AI 推論",
  STAGE4_DECISION: "総合判定",
  HUMAN_ACTION: "人間の操作",
  CONFIG_CHANGE: "設定変更",
};

const ACTOR_LABELS: Record<string, string> = {
  HUMAN: "人間",
  SYSTEM_DETERMINISTIC: "システム（決定論）",
  LLM_AGENT: "LLM",
  SYSTEM_MODEL_FALLBACK: "システム（フォールバック）",
};

export default function ClaimDetailPage() {
  return (
    <AppShell>
      <ClaimDetailContent />
    </AppShell>
  );
}

function ClaimDetailContent() {
  const params = useParams<{ id?: string | string[] }>();
  const rawId = Array.isArray(params?.id) ? params?.id[0] : params?.id;
  const claimId = rawId ? Number(rawId) : Number.NaN;
  const { session } = useShell();
  const role = session?.user.role_code ?? null;
  const router = useRouter();

  const [detail, setDetail] = useState<ClaimDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ApiError | null>(null);
  const [nonce, setNonce] = useState(0);
  const [expandedKey, setExpandedKey] = useState<string | null>(null);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [receiptOpenId, setReceiptOpenId] = useState<number | null>(null);
  const [ragOpenCode, setRagOpenCode] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<ApiError | null>(null);
  const [actionMessage, setActionMessage] = useState<string | null>(null);

  const reload = useCallback(() => setNonce((current) => current + 1), []);

  useEffect(() => {
    if (!Number.isInteger(claimId) || claimId <= 0) {
      setLoading(false);
      setError(null);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    claimsApi
      .detail(claimId, controller.signal)
      .then((response) => {
        if (controller.signal.aborted) return;
        setDetail(response);
      })
      .catch((raw) => {
        if (controller.signal.aborted) return;
        setError(ensureApiError(raw));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [claimId, nonce]);

  // 判定中は 2 秒以内の間隔で状態を取り直す（§6.0(f) のポーリングと同じ間隔。NFR-M1）
  useEffect(() => {
    if (!detail || detail.status !== "PROCESSING") return;
    if (!Number.isInteger(claimId) || claimId <= 0) return;
    const timer = window.setInterval(() => {
      void claimsApi
        .detail(claimId)
        .then((next) => {
          if (next.status !== "PROCESSING") setDetail(next);
        })
        .catch(() => undefined);
    }, 1500);
    return () => window.clearInterval(timer);
  }, [claimId, detail]);

  const handleResubmit = useCallback(async () => {
    if (!detail) return;
    setActionBusy(true);
    setActionError(null);
    setActionMessage(null);
    try {
      const result = await claimsApi.resubmit(
        detail.id,
        detail.version,
        newIdempotencyKey(),
      );
      // 新しい伝票（DRAFT）へ移り、内容を確認して提出する（§5.4 の往復）
      router.push(`/claims/${result.new_claim_id}`);
    } catch (raw) {
      const requestError = ensureApiError(raw);
      if (requestError.status === 401) {
        window.location.assign(`/login?next=${encodeURIComponent(`/claims/${detail.id}`)}`);
        return;
      }
      setActionError(requestError);
    } finally {
      setActionBusy(false);
    }
  }, [detail, router]);

  const handleSubmitDraft = useCallback(async () => {
    if (!detail) return;
    setActionBusy(true);
    setActionError(null);
    setActionMessage(null);
    try {
      await claimsApi.submit(detail.id, detail.version, newIdempotencyKey());
      setActionMessage("提出しました。判定が終わると状態が更新されます。");
      reload();
    } catch (raw) {
      const requestError = ensureApiError(raw);
      if (requestError.status === 401) {
        window.location.assign(`/login?next=${encodeURIComponent(`/claims/${detail.id}`)}`);
        return;
      }
      setActionError(requestError);
    } finally {
      setActionBusy(false);
    }
  }, [detail, reload]);

  // Esc で開いているモーダルを閉じる（§7.3・§7.6）
  useEffect(() => {
    const handler = (event: KeyboardEvent): void => {
      if (event.key !== "Escape") return;
      if (ragOpenCode) {
        setRagOpenCode(null);
        return;
      }
      if (receiptOpenId !== null) setReceiptOpenId(null);
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [ragOpenCode, receiptOpenId]);

  const timeline = useMemo(() => {
    if (!detail) return [];
    return [...detail.timeline].sort((a, b) => a.chain_seq - b.chain_seq);
  }, [detail]);

  const stageCounts = useMemo(() => stageSummary(timeline), [timeline]);

  const columns: ReadonlyArray<FocusableColumn<ClaimTimelineEntry>> = useMemo(
    () => [
      {
        key: "time",
        header: "日時（JST）",
        render: (row) => (
          <span className="text-caption tabular-nums">{formatDateTime(row.created_at)}</span>
        ),
      },
      {
        key: "stage",
        header: "Stage",
        render: (row) => (
          <span className="block">
            <span className="mono">{row.stage}</span>
            <span className="block text-meta text-ink-muted">
              {STAGE_LABELS[row.stage] ?? ""}
            </span>
          </span>
        ),
      },
      {
        key: "event",
        header: "イベント",
        render: (row) => (
          <span className="block">
            <span className="text-caption text-ink">{row.event_code}</span>
            {row.rule_code ? (
              <span className="mono mt-1 block break-all text-ink-muted">{row.rule_code}</span>
            ) : null}
          </span>
        ),
      },
      {
        key: "actor",
        header: "行為者",
        render: (row) => (
          <span className="block text-caption">
            {ACTOR_LABELS[row.actor_type] ?? row.actor_type}
            {row.actor_user_code ? (
              <span className="mono mt-1 block text-ink-muted">{row.actor_user_code}</span>
            ) : null}
          </span>
        ),
      },
      {
        key: "model",
        header: "モデル・時間",
        render: (row) => (
          <span className="block text-meta text-ink-muted">
            {row.model ? (
              <span className="block">
                {row.model}
                {row.llm_mode ? ` / ${row.llm_mode}` : ""}
                {row.prompt_version ? ` / ${row.prompt_version}` : ""}
              </span>
            ) : null}
            <span className="block tabular-nums">{formatDurationMs(row.execution_time_ms)}</span>
          </span>
        ),
      },
      {
        key: "hash",
        header: "ハッシュ・trace",
        align: "right",
        render: (row) => (
          <span className="flex flex-col items-end gap-1">
            <span className="mono" title={row.row_hash}>
              {formatHash(row.row_hash, 16)}
            </span>
            <span className="flex items-center gap-1">
              <CopyToClipboard value={row.row_hash} label="row_hash" />
              <CopyToClipboard value={row.trace_id} label="trace_id" />
            </span>
          </span>
        ),
      },
    ],
    [],
  );

  if (!Number.isInteger(claimId) || claimId <= 0) {
    return <NotFoundPanel />;
  }
  if (loading) {
    return (
      <div className="page-container">
        <StateLoading rows={6} message="伝票を読み込んでいます" />
      </div>
    );
  }
  if (error) {
    if (error.status === 404) return <NotFoundPanel />;
    return (
      <div className="page-container">
        <StateError
          code={error.code}
          message={error.message}
          traceId={error.traceId}
          retryable
          onRetry={reload}
        />
      </div>
    );
  }
  if (!detail) {
    return <NotFoundPanel />;
  }

  const rag = buildRagSources(detail.timeline);
  const isOwner = Boolean(session && detail.applicant_user_code === session.user.user_code);
  const returned =
    detail.status === "RETURNED_BY_AI" || detail.status === "RETURNED_BY_HUMAN";
  const backHref = role === "ACCOUNTING" || role === "ADMIN" ? "/review" : "/claims";
  const backLabel = role === "ACCOUNTING" || role === "ADMIN" ? "レビューへ戻る" : "自分の伝票へ戻る";

  return (
    <div className="page-container" data-testid="claim-detail-page">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="page-title">
              <span className="mono" data-testid="claim-no">
                {detail.claim_no}
              </span>
            </h1>
            {/* Signature: 改ざん検知の対象であることを示す印（認証済みの場所にだけ出す） */}
            <span
              className="flex items-center gap-1 rounded-tag border border-hairline-strong bg-surface-raised px-1 text-meta text-ink-secondary"
              title="監査ログは追記専用で、SHA-256 の連鎖で改ざんを検知できます"
            >
              <Lock
                aria-hidden="true"
                size={tokens.icon.sizeSmall}
                strokeWidth={tokens.icon.strokeWidth}
                style={{ color: tokens.accent.base }}
              />
              ハッシュロック
            </span>
            <CopyToClipboard value={detail.claim_no} label="伝票番号" />
          </div>
          <p className="mt-1 text-caption text-ink-secondary">{detail.title}</p>
          <p className="mt-1 max-w-prose text-caption text-ink-secondary">
            使途（マスク済み）: {detail.purpose_masked_text || "記録なし"}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-meta text-ink-muted">
            <span data-testid="claim-status">
              <TriageBadge status={detail.status} />
            </span>
            {detail.triage_tier ? <span>AI 判定 {detail.triage_tier}</span> : null}
            <span className="tabular-nums">金額 {formatYen(detail.total_amount)}</span>
            <span className="tabular-nums">確信度 {formatRate(detail.confidence_score)}</span>
            <span className="tabular-nums">スコア {formatScore(detail.confidence_score)}</span>
          </div>
          <p className="mt-1 text-meta text-ink-muted">
            {detail.applicant_display_name}・{detail.department}・科目{" "}
            {accountLabel(detail.selected_account_code)}・申請 {formatDateTime(detail.submitted_at)}・
            判定 {formatDateTime(detail.decided_at)}・版 {detail.version}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1" data-print-hide>
          <Link href={backHref} className="btn-quiet">
            <ArrowLeft
              aria-hidden="true"
              size={tokens.icon.sizeSmall}
              strokeWidth={tokens.icon.strokeWidth}
            />
            {backLabel}
          </Link>
          <Link href="/audit" className="btn-quiet">
            <ShieldCheck
              aria-hidden="true"
              size={tokens.icon.sizeSmall}
              strokeWidth={tokens.icon.strokeWidth}
            />
            監査ログで検証
          </Link>
          <button type="button" className="btn-quiet" onClick={() => window.print()}>
            <Printer
              aria-hidden="true"
              size={tokens.icon.sizeSmall}
              strokeWidth={tokens.icon.strokeWidth}
            />
            印刷
          </button>
        </div>
      </header>

      {detail.return_guidance_text ? (
        <section className="mt-4 rounded-card border border-warning-border bg-warning-surface p-4">
          <h2 className="text-caption font-medium text-warning">差戻しの文面</h2>
          <p className="mt-1 whitespace-pre-line text-body text-ink-secondary">
            {detail.return_guidance_text}
          </p>
        </section>
      ) : null}

      <div className="mt-6 flex flex-col gap-6">
        <ResubmitChain claim={detail} />

        {/* Moments ①: 判定タイムライン（最も密度の高いブロック） */}
        <section aria-labelledby="claim-timeline" className="panel-raised">
          <div className="flex flex-wrap items-baseline justify-between gap-1">
            <h2 id="claim-timeline" className="text-subhead font-medium text-ink">
              判定タイムライン
            </h2>
            <p className="text-meta text-ink-muted tabular-nums">
              {formatCount(timeline.length)} 行 / Stage {formatCount(stageCounts.length)} 種
            </p>
          </div>
          <p className="mt-1 text-caption text-ink-secondary">
            Stage ごとの実行と人間の操作を、追記された順（`chain_seq`）に並べています。
            ↑/↓ で行を移動し、Enter で入出力の JSON を開きます。
          </p>

          <ul className="mt-3 flex flex-wrap gap-2">
            {stageCounts.map((entry) => (
              <li
                key={entry.stage}
                className="rounded-tag border border-hairline bg-surface-raised px-2 py-1 text-meta text-ink-secondary"
              >
                <span className="mono">{entry.stage}</span>
                <span className="ml-1">{STAGE_LABELS[entry.stage] ?? ""}</span>
                <span className="ml-1 tabular-nums">{formatCount(entry.count)} 行</span>
              </li>
            ))}
          </ul>

          <div className="mt-3">
            <FocusableTable
              ariaLabel="判定タイムライン"
              columns={columns}
              rows={timeline}
              rowKey={(row) => String(row.id)}
              selectedKey={selectedKey}
              onSelect={(row) => setSelectedKey(String(row.id))}
              onActivate={(row) =>
                setExpandedKey((current) => (current === String(row.id) ? null : String(row.id)))
              }
              expandedKey={expandedKey}
              renderExpanded={(row) => (
                <div className="flex flex-col gap-2">
                  <div className="flex flex-wrap items-center gap-2 text-meta text-ink-muted">
                    <span>chain_seq {row.chain_seq}</span>
                    <span>trace_id</span>
                    <span className="mono break-all">{row.trace_id}</span>
                    <CopyToClipboard value={row.trace_id} label="trace_id" />
                  </div>
                  <pre>{JSON.stringify(row.output_snapshot ?? {}, null, 2)}</pre>
                </div>
              )}
              emptyMessage="この伝票には監査イベントがありません。"
            />
          </div>
        </section>

        <RuleChecklist timeline={detail.timeline} />

        {/* 原本とマスク済み OCR */}
        <section aria-labelledby="claim-receipt" className="panel">
          <div className="flex flex-wrap items-baseline justify-between gap-1">
            <h2 id="claim-receipt" className="text-body font-medium text-ink">
              原本と OCR（マスク済み）
            </h2>
            <span className="text-meta text-ink-muted">モック OCR（デモデータ）</span>
          </div>

          <div className="mt-2 flex flex-col gap-3">
            {detail.receipt_files.length === 0 ? (
              <ReceiptViewer
                receipt={null}
                open={false}
                onOpen={() => undefined}
                onClose={() => undefined}
              />
            ) : (
              detail.receipt_files.map((receipt) => (
                <ReceiptViewer
                  key={receipt.id}
                  receipt={receipt}
                  open={receiptOpenId === receipt.id}
                  onOpen={() => setReceiptOpenId(receipt.id)}
                  onClose={() => setReceiptOpenId(null)}
                />
              ))
            )}
          </div>

          <div className="mt-4 flex flex-col gap-2">
            {detail.items.length === 0 ? (
              <p className="text-caption text-ink-muted">明細が登録されていません。</p>
            ) : (
              detail.items.map((item, index) => (
                <div key={item.id} className="rounded-card border border-hairline p-3">
                  <p className="text-meta text-ink-muted tabular-nums">
                    明細 {formatCount(index + 1)}・{item.vendor_name}・
                    {formatYen(item.amount_incl_tax)}・税率 {item.tax_rate}%・
                    {item.receipt_file_id === null
                      ? "原本なし"
                      : `原本 #${item.receipt_file_id}`}
                  </p>
                  <p className="mt-1 whitespace-pre-line break-all text-caption text-ink-secondary">
                    {item.masked_ocr_text || "マスク済み OCR の記録がありません。"}
                  </p>
                </div>
              ))
            )}
          </div>
        </section>

        {/* AI 判定の根拠 */}
        <ReasonPanel
          timeline={detail.timeline}
          selectedAccountCode={detail.selected_account_code}
          recommendedAccountCode={detail.recommended_account_code}
          accountMatched={detail.account_matched}
        />
        <RagSourceCard
          data={rag}
          openCode={ragOpenCode}
          onOpen={setRagOpenCode}
          onClose={() => setRagOpenCode(null)}
        />

        <section aria-label="この伝票の操作" className="panel" data-print-hide>
          <h2 className="text-body font-medium text-ink">この伝票の扱い</h2>
          <p className="mt-1 max-w-prose text-caption text-ink-secondary">
            {returned
              ? "差戻し済みです。同じ伝票は編集できません。内容を引き継いだ新しい伝票として再提出します。"
              : detail.status === "DRAFT"
                ? "下書きです。内容を確認して提出してください（この画面から編集はできません）。"
                : detail.status === "NEEDS_REVIEW_YELLOW" || detail.status === "NEEDS_REVIEW_RED"
                  ? "AI 判定は済んでいます。承認・人手差戻し・却下は経理のレビュー画面で行います。"
                  : "この状態では内容の編集はできません（訂正が必要な場合は新しい伝票を作成します）。"}
          </p>

          {actionError ? (
            <div className="mt-3">
              {isConflict(actionError) ? (
                <StateConflictError
                  code={actionError.code}
                  message={actionError.message}
                  traceId={actionError.traceId}
                  onReload={() => {
                    setActionError(null);
                    reload();
                  }}
                />
              ) : (
                <StateError
                  code={actionError.code}
                  message={actionError.message}
                  traceId={actionError.traceId}
                  retryable={actionError.retryable}
                  onRetry={() => {
                    setActionError(null);
                    reload();
                  }}
                />
              )}
            </div>
          ) : null}

          {actionMessage ? (
            <p role="status" className="mt-2 text-caption text-success">
              {actionMessage}
            </p>
          ) : null}

          <div className="mt-3 flex flex-wrap items-center gap-2">
            {isOwner && returned ? (
              <button
                type="button"
                className="btn-primary"
                disabled={actionBusy}
                onClick={() => {
                  void handleResubmit();
                }}
                data-testid="resubmit-button"
              >
                <Undo2
                  aria-hidden="true"
                  size={tokens.icon.sizeSmall}
                  strokeWidth={tokens.icon.strokeWidth}
                />
                {actionBusy ? "作成しています" : "内容を引き継いで再提出"}
              </button>
            ) : null}
            {isOwner && detail.status === "DRAFT" ? (
              <button
                type="button"
                className="btn-primary"
                disabled={actionBusy}
                onClick={() => {
                  void handleSubmitDraft();
                }}
                data-testid="submit-draft-button"
              >
                <Send
                  aria-hidden="true"
                  size={tokens.icon.sizeSmall}
                  strokeWidth={tokens.icon.strokeWidth}
                />
                {actionBusy ? "提出しています" : "この内容で提出"}
              </button>
            ) : null}
            {role === "ACCOUNTING" || role === "ADMIN" ? (
              <Link href="/review" className="btn-secondary">
                <ShieldCheck
                  aria-hidden="true"
                  size={tokens.icon.sizeSmall}
                  strokeWidth={tokens.icon.strokeWidth}
                />
                レビュー画面へ
              </Link>
            ) : null}
            <Link href="/apply" className="btn-quiet">
              <ClipboardList
                aria-hidden="true"
                size={tokens.icon.sizeSmall}
                strokeWidth={tokens.icon.strokeWidth}
              />
              新しい申請を作る
            </Link>
            <span className="text-meta text-ink-muted">
              {isOwner
                ? "再提出は内容を引き継いだ新しい伝票（DRAFT）を作ります。"
                : "承認・差戻しは経理のみが実行できます（§6.10）。"}
            </span>
          </div>
        </section>
      </div>
    </div>
  );
}

function NotFoundPanel() {
  return (
    <div className="page-container">
      <StateEmpty
        title="伝票が見つかりません"
        reason="指定された伝票が存在しないか、閲覧する権限がありません（権限外の対象も 404 として扱います）。"
        countEvidence="伝票番号を確認するか、一覧から選び直してください。"
        action={
          <div className="flex flex-wrap items-center gap-2">
            <Link href="/review" className="btn-secondary">
              レビューへ
            </Link>
            <Link href="/apply" className="btn-quiet">
              申請画面へ
            </Link>
            <Link href="/audit" className="btn-quiet">
              監査ログへ
            </Link>
          </div>
        }
      />
    </div>
  );
}

function stageSummary(
  timeline: readonly ClaimTimelineEntry[],
): Array<{ stage: string; count: number }> {
  const counts = new Map<string, number>();
  for (const row of timeline) {
    counts.set(row.stage, (counts.get(row.stage) ?? 0) + 1);
  }
  return [...counts.entries()].map(([stage, count]) => ({ stage, count }));
}
