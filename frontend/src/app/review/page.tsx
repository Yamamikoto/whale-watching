"use client";

/**
 * 確信度 HITL レビュー・ワークベンチ（設計書 §7.3）。
 *
 * - 上部タブ（5 群・件数バッジは `summary.counts` と同一）、左ペインにキュー、右ペインにインスペクション。
 * - 論点ハイライト（最大 3 件 + 「他 N 件」）、T-1 チェックリスト、原本とマスク済み OCR
 *   （モック表示は常時。生 OCR は表示しない）、AI 判定根拠（推奨科目・RAG 根拠・veto）、
 *   主動作 1 つのアクションバー。
 * - 自分の申請はボタンを無効にし、職務分掌の理由と引継導線を出す（§6.10）。
 * - キーボード: ↑/↓ 行移動、Ctrl/⌘+Enter 承認、R 差戻し、Esc で閉じる、`/` でキュー検索（§7.6）。
 * - 409 は楽観ロックの競合として「内容の再確認」導線を出す（§7.6）。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  CircleAlert,
  ClipboardCheck,
  RefreshCw,
  Search,
  ShieldAlert,
  Undo2,
  XCircle,
} from "lucide-react";

import { AppShell, useShell } from "@/components/AppShell";
import { ClaimRow } from "@/components/ClaimRow";
import { RagSourceCard, buildRagSources } from "@/components/RagSourceCard";
import { ReasonPanel } from "@/components/ReasonPanel";
import { ReceiptViewer } from "@/components/ReceiptViewer";
import { RuleChecklist } from "@/components/RuleChecklist";
import { StateConflictError, StateError, CopyToClipboard } from "@/components/StateError";
import { StateEmpty } from "@/components/StateEmpty";
import { StateLoading } from "@/components/StateLoading";
import { TriageBadge } from "@/components/TriageBadge";
import { TriageTabs, type TriageTabKey } from "@/components/TriageTabs";
import {
  ApiError,
  claimsApi,
  ensureApiError,
  isConflict,
  newIdempotencyKey,
} from "@/lib/api";
import { tokens } from "@/lib/design-tokens";
import {
  formatCount,
  formatDateTime,
  formatRate,
  formatScore,
  formatYen,
} from "@/lib/format";
import {
  accountLabel,
  type ClaimDetail,
  type ClaimListItem,
  type ClaimTimelineEntry,
  type ReviewAction,
  type ReviewResponse,
} from "@/lib/types";

const GATE_HIGHLIGHTS: Record<string, string> = {
  G1: "決定論ルールで不合格があります。",
  G2: "警告が上限に達しています（自動承認できません）。",
  G3: "根拠となる規程・過去仕訳が見つかっていません（UNKNOWN）。",
  G4: "AI が自動承認に反対しています（拒否権）。",
  G5: "実モデル経路ではないため自動承認しません（モック・失敗）。",
  G6: "選択科目と AI 推奨科目が一致していません（スコア上限 0.86）。",
  G7: "スコアが自動承認の閾値に届いていません。",
  G8: "例外・未検証の氏名により自動承認できません。",
};

const STATUS_DETAIL_HIGHLIGHTS: Record<string, string> = {
  UNKNOWN_RAG: "検索結果が 0 件、または引用が実際の検索結果と一致していません。",
  MODEL_TIMEOUT: "AI の応答が時間内に返らなかったため、決定論のみで判定しています。",
  INVALID_SCHEMA: "AI の応答形式が不正だったため、人手確認へ回しています。",
  MOCK_LLM: "推論がモック経路のため、自動承認しません（fail-closed）。",
  WARN_OVER_LIMIT: "警告が上限を超えたため、自動承認しません。",
  UNVERIFIED_PERSON_NAME: "辞書に無い個人名が残っている可能性があり、自動承認しません。",
  SYSTEM_ERROR: "判定中に例外が発生したため、人手確認へ回しています。",
  RULE_BLOCK: "決定論ルールで不合格がありました。",
};

/** 承認・差戻し・却下の対象外の状態を、利用者向けの言葉で説明する。 */
const NOT_REVIEWABLE_REASON: Record<string, string> = {
  DRAFT: "まだ提出されていないため、承認・差戻し・却下の対象ではありません。",
  PROCESSING: "判定処理中です。完了後に確認してください。",
  AUTO_APPROVED: "自動承認済みのため、承認・差戻し・却下の操作はできません。",
  APPROVED: "すでに承認済みです。",
  REJECTED: "すでに却下済みです。",
  CANCELLED: "取り消し済みです。",
  RETURNED_BY_AI:
    "AI が差し戻した伝票です。申請者が内容を修正して再提出すると、新しい伝票として処理されます。",
  RETURNED_BY_HUMAN: "人手で差し戻し済みです。申請者の再提出を待っています。",
  SUPERSEDED: "再提出により置き換えられた伝票です。",
};

const ACTION_LABEL: Record<ReviewAction, string> = {
  APPROVE: "承認",
  RETURN: "人手で差戻し",
  REJECT: "却下",
};

type Composer = "RETURN" | "REJECT" | null;

export default function ReviewPage() {
  return (
    <AppShell>
      <ReviewContent />
    </AppShell>
  );
}

function ReviewContent() {
  const { session } = useShell();
  const role = session?.user.role_code ?? null;
  const allowed = role === "ACCOUNTING" || role === "ADMIN";
  const canAct = role === "ACCOUNTING";

  const [tab, setTab] = useState<TriageTabKey>("NEEDS_REVIEW_YELLOW");
  const [counts, setCounts] = useState<Record<TriageTabKey, number>>({
    NEEDS_REVIEW_YELLOW: 0,
    NEEDS_REVIEW_RED: 0,
    AUTO_APPROVED: 0,
    APPROVED: 0,
    RETURNED_BY_AI: 0,
    RETURNED_BY_HUMAN: 0,
  });
  const [queue, setQueue] = useState<ClaimListItem[]>([]);
  const [queueLoading, setQueueLoading] = useState(true);
  const [queueError, setQueueError] = useState<ApiError | null>(null);
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<number | null>(null);

  const [detail, setDetail] = useState<ClaimDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<ApiError | null>(null);

  const [composer, setComposer] = useState<Composer>(null);
  const [comment, setComment] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<ApiError | null>(null);
  const [actionResult, setActionResult] = useState<ReviewResponse | null>(null);
  const [conflict, setConflict] = useState<ApiError | null>(null);
  const [highlightOpen, setHighlightOpen] = useState(false);

  const [receiptOpenId, setReceiptOpenId] = useState<number | null>(null);
  const [ragOpenCode, setRagOpenCode] = useState<string | null>(null);

  const [nonce, setNonce] = useState(0);
  const searchRef = useRef<HTMLInputElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const rowRefs = useRef<Record<number, HTMLButtonElement | null>>({});

  const reload = useCallback(() => setNonce((current) => current + 1), []);

  /* ---------------------------------------------------------------------
   * キュー（タブごとに 1 回。summary はタブに関係なく全件の集計）
   * ------------------------------------------------------------------- */
  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    setQueueLoading(true);
    setQueueError(null);
    claimsApi
      .list({ status: tab, limit: 100, sort: "-created_at" })
      .then((response) => {
        if (controller.signal.aborted) return;
        setCounts({
          NEEDS_REVIEW_YELLOW: response.summary.yellow,
          NEEDS_REVIEW_RED: response.summary.red,
          AUTO_APPROVED: response.summary.green,
          APPROVED: response.summary.approved,
          RETURNED_BY_AI: response.summary.returned,
          RETURNED_BY_HUMAN: Math.max(
            0,
            response.summary.needs_human - response.summary.yellow - response.summary.red,
          ),
        });
        setQueue(response.items);
        setSelectedId((current) => {
          if (current !== null && response.items.some((item) => item.id === current)) {
            return current;
          }
          return response.items[0]?.id ?? null;
        });
      })
      .catch((raw) => {
        if (controller.signal.aborted) return;
        setQueueError(ensureApiError(raw));
      })
      .finally(() => {
        if (!controller.signal.aborted) setQueueLoading(false);
      });
    return () => controller.abort();
  }, [allowed, nonce, tab]);

  /* ---------------------------------------------------------------------
   * 選択中の伝票の詳細
   * ------------------------------------------------------------------- */
  useEffect(() => {
    if (selectedId === null) {
      setDetail(null);
      setDetailLoading(false);
      setDetailError(null);
      return;
    }
    const controller = new AbortController();
    setDetailLoading(true);
    setDetailError(null);
    setDetail(null);
    claimsApi
      .detail(selectedId, controller.signal)
      .then((response) => {
        if (controller.signal.aborted) return;
        setDetail(response);
      })
      .catch((raw) => {
        if (controller.signal.aborted) return;
        setDetailError(ensureApiError(raw));
      })
      .finally(() => {
        if (!controller.signal.aborted) setDetailLoading(false);
      });
    return () => controller.abort();
  }, [nonce, selectedId]);

  // タブを変えたら選択・入力・結果をリセットする（前のタブの結果を持ち越さない）
  useEffect(() => {
    setSelectedId(null);
    setDetail(null);
    setComposer(null);
    setComment("");
    setActionError(null);
    setActionResult(null);
    setConflict(null);
    setHighlightOpen(false);
  }, [tab]);

  const filteredQueue = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!query) return queue;
    return queue.filter((item) =>
      [item.claim_no, item.applicant_display_name, item.department, item.title]
        .join(" ")
        .toLowerCase()
        .includes(query),
    );
  }, [queue, search]);

  const isSelf = Boolean(
    detail && session && detail.applicant_user_code === session.user.user_code,
  );
  const reviewable = detail
    ? detail.status === "NEEDS_REVIEW_YELLOW" || detail.status === "NEEDS_REVIEW_RED"
    : false;
  const primaryOverride =
    detail && detail.recommended_account_code && detail.account_matched === false
      ? detail.recommended_account_code
      : null;
  const primaryLabel =
    detail && primaryOverride !== null
      ? "AI 推奨科目を適用して承認"
      : "そのまま承認";

  const actionDisabledReason = (() => {
    if (!detail) return "伝票を選択してください。";
    if (!canAct) {
      return role === "ADMIN"
        ? "承認・差戻し・却下は経理（ACCOUNTING）のみが実行できます。"
        : "この操作は許可されていません。";
    }
    if (isSelf) return "自分の申請は承認できません（職務分掌）。";
    if (!reviewable) {
      return (
        NOT_REVIEWABLE_REASON[detail.status] ??
        "この状態では承認・差戻し・却下の操作はできません。"
      );
    }
    return null;
  })();

  /* ---------------------------------------------------------------------
   * 操作
   * ------------------------------------------------------------------- */
  const refreshDetail = useCallback(() => {
    reload();
  }, [reload]);

  const handleAction = useCallback(
    async (action: ReviewAction) => {
      if (!detail || actionDisabledReason !== null) return;
      if (action !== "APPROVE" && !comment.trim()) {
        setActionError(null);
        setComposer(action === "RETURN" ? "RETURN" : "REJECT");
        return;
      }
      setActionBusy(true);
      setActionError(null);
      setConflict(null);
      try {
        const response = await claimsApi.review(
          detail.id,
          {
            action,
            version: detail.version,
            ...(action === "APPROVE" && primaryOverride
              ? { override_account_code: primaryOverride }
              : {}),
            ...(comment.trim() ? { comment: comment.trim() } : {}),
          },
          newIdempotencyKey(),
        );
        setActionResult(response);
        setComposer(null);
        setComment("");
        // 承認は「承認済」、人差戻しは「人手差戻し」タブへ移して結果を見せる。
        if (action === "APPROVE") setTab("APPROVED");
        else if (action === "RETURN") setTab("RETURNED_BY_HUMAN");
        reload();
      } catch (raw) {
        const error = ensureApiError(raw);
        if (error.status === 401) {
          window.location.assign("/login?next=%2Freview");
          return;
        }
        if (isConflict(error)) setConflict(error);
        else setActionError(error);
      } finally {
        setActionBusy(false);
      }
    },
    [actionDisabledReason, comment, detail, primaryOverride, reload],
  );

  const moveSelection = useCallback(
    (delta: number) => {
      if (filteredQueue.length === 0) return;
      const index = filteredQueue.findIndex((item) => item.id === selectedId);
      const base = index < 0 ? 0 : index;
      const next = Math.min(filteredQueue.length - 1, Math.max(0, base + delta));
      const target = filteredQueue[next];
      if (!target) return;
      setSelectedId(target.id);
      requestAnimationFrame(() => {
        rowRefs.current[target.id]?.focus();
      });
    },
    [filteredQueue, selectedId],
  );

  /* ---------------------------------------------------------------------
   * キーボード（§7.3・§7.6）
   * ------------------------------------------------------------------- */
  useEffect(() => {
    const handler = (event: KeyboardEvent): void => {
      const target = event.target;
      const typing =
        target instanceof HTMLElement &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable);

      if (event.key === "Escape") {
        if (ragOpenCode) {
          setRagOpenCode(null);
          return;
        }
        if (receiptOpenId !== null) {
          setReceiptOpenId(null);
          return;
        }
        if (composer !== null) {
          setComposer(null);
          return;
        }
        return;
      }
      if (typing) return;
      // モーダル（原本・根拠）が開いている間は背面のショートカットを動かさない
      if (ragOpenCode || receiptOpenId !== null) return;

      if (event.key === "/") {
        event.preventDefault();
        searchRef.current?.focus();
        return;
      }
      if (event.key === "ArrowDown") {
        event.preventDefault();
        moveSelection(1);
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        moveSelection(-1);
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        if (actionDisabledReason === null) void handleAction("APPROVE");
        return;
      }
      if (event.key === "r" || event.key === "R") {
        if (actionDisabledReason === null) {
          event.preventDefault();
          setComposer("RETURN");
        }
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [
    actionDisabledReason,
    composer,
    handleAction,
    moveSelection,
    ragOpenCode,
    receiptOpenId,
  ]);

  useEffect(() => {
    if (composer) composerRef.current?.focus();
  }, [composer]);

  if (!allowed) {
    return (
      <div className="page-container">
        <StateEmpty
          title="この操作は許可されていません"
          reason="レビューは経理（ACCOUNTING）と管理者（ADMIN）のみが使えます。監査役は読み取り専用です。"
          action={
            <Link href="/audit" className="btn-secondary">
              監査ログ・KPI へ
            </Link>
          }
        />
      </div>
    );
  }

  const highlights = detail ? buildHighlights(detail) : [];
  const shownHighlights = highlightOpen ? highlights : highlights.slice(0, 3);
  const rag = detail ? buildRagSources(detail.timeline) : null;
  const activeTabId = `triage-tab-${tab}`;

  return (
    <div className="page-container" data-testid="review-page">
      <header className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="page-title">レビュー・ワークベンチ</h1>
          <p className="mt-1 text-caption text-ink-secondary">
            要確認・要精査の伝票を確認し、承認・人手差戻し・却下を行います。AI 判定の記録は書き換えません。
          </p>
        </div>
        <div className="flex items-center gap-2 text-meta text-ink-muted">
          <span className="tabular-nums">
            要確認 {formatCount(counts.NEEDS_REVIEW_YELLOW)} 件 / 要精査{" "}
            {formatCount(counts.NEEDS_REVIEW_RED)} 件
          </span>
          <button type="button" className="btn-quiet" onClick={refreshDetail}>
            <RefreshCw
              aria-hidden="true"
              size={tokens.icon.sizeSmall}
              strokeWidth={tokens.icon.strokeWidth}
            />
            再読込
          </button>
        </div>
      </header>

      <div className="mt-4">
        <TriageTabs counts={counts} active={tab} onChange={setTab} />
      </div>

      {queueError ? (
        <div className="mt-4">
          <StateError
            code={queueError.code}
            message={queueError.message}
            traceId={queueError.traceId}
            retryable
            onRetry={refreshDetail}
          />
        </div>
      ) : null}

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        {/* 左ペイン: キュー一覧（§7.3） */}
        <section
          id="review-queue"
          role="tabpanel"
          aria-labelledby={activeTabId}
          className="panel flex min-h-0 flex-col"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-body font-medium text-ink">キュー</h2>
            <p className="text-meta text-ink-muted tabular-nums">
              {formatCount(filteredQueue.length)} 件を表示
              {search.trim() ? `（全 ${formatCount(queue.length)} 件から検索）` : ""}
            </p>
          </div>

          <div className="mt-2">
            <label className="field-label" htmlFor="review-search">
              キュー検索（伝票番号・申請者・件名。`/` で移動）
            </label>
            <div className="relative">
              <Search
                aria-hidden="true"
                size={tokens.icon.sizeSmall}
                strokeWidth={tokens.icon.strokeWidth}
                className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2"
                style={{ color: tokens.graphite.textMuted }}
              />
              <input
                id="review-search"
                ref={searchRef}
                className="field-input pl-8"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="例: EX-2026-0012"
              />
            </div>
          </div>

          <div className="mt-3 min-h-0 flex-1">
            {queueLoading ? <StateLoading rows={4} message="キューを読み込んでいます" /> : null}
            {!queueLoading && filteredQueue.length === 0 ? (
              <StateEmpty
                title={
                  search.trim()
                    ? "検索条件に一致する伝票はありません"
                    : "表示中のキューに該当する伝票はありません"
                }
                reason={
                  search.trim()
                    ? "検索語を変えるか、検索を消してキュー全体を表示してください。"
                    : "このタブの伝票は 0 件です。他のタブに移動すると別のキューを確認できます。"
                }
                countEvidence={
                  search.trim()
                    ? `このタブの全 ${formatCount(queue.length)} 件から 0 件`
                    : `このタブ 0 件 / 自動承認は ${formatCount(counts.AUTO_APPROVED)} 件です`
                }
              />
            ) : null}
            {!queueLoading && filteredQueue.length > 0 ? (
              <ul className="flex flex-col gap-1">
                {filteredQueue.map((item) => (
                  <ClaimRow
                    key={item.id}
                    claim={item}
                    selected={item.id === selectedId}
                    onSelect={() => setSelectedId(item.id)}
                    buttonRef={(element) => {
                      rowRefs.current[item.id] = element;
                    }}
                  />
                ))}
              </ul>
            ) : null}
          </div>

          <p className="mt-2 text-meta text-ink-muted tabular-nums">
            表示 {formatCount(filteredQueue.length)} 件 / このタブ {formatCount(queue.length)} 件
            {queue.length >= 100 ? "（先頭 100 件）" : ""}
          </p>
        </section>

        {/* 右ペイン: インスペクション（§7.3） */}
        <section aria-label="インスペクション" className="flex flex-col gap-4">
          {conflict ? (
            <StateConflictError
              code={conflict.code}
              message={conflict.message}
              traceId={conflict.traceId}
              onReload={() => {
                setConflict(null);
                refreshDetail();
              }}
            />
          ) : null}

          {actionError ? (
            actionError.code === "SoD_RULE_VIOLATION" ? (
              <section role="alert" className="panel border-l-4 border-danger-dot">
                <h3 className="flex items-center gap-1 text-subhead font-medium text-ink">
                  <ShieldAlert
                    aria-hidden="true"
                    size={tokens.icon.sizeDefault}
                    strokeWidth={tokens.icon.strokeWidth}
                    style={{ color: tokens.semantic.red.dot }}
                  />
                  自分の申請は承認できません（職務分掌）
                </h3>
                <p className="mt-1 max-w-prose text-body text-ink-secondary">
                  {actionError.message} 他の経理に引き継いでください。
                </p>
                {detail ? (
                  <div className="mt-2">
                    <CopyToClipboard
                      value={handoffText(detail)}
                      label="引継メモ"
                    />
                  </div>
                ) : null}
              </section>
            ) : (
              <StateError
                code={actionError.code}
                message={actionError.message}
                traceId={actionError.traceId}
                retryable={actionError.retryable}
                onRetry={() => {
                  setActionError(null);
                }}
              />
            )
          ) : null}

          {actionResult ? (
            <div
              role="status"
              aria-live="polite"
              className="panel border-l-4 border-success-dot"
            >
              <p className="text-caption font-medium text-success">
                {ACTION_LABEL[actionResult.action]}しました（状態 {actionResult.status}・監査ログ #
                {actionResult.audit_log_id}）
              </p>
              <p className="mt-1 text-meta text-ink-secondary tabular-nums">
                AI 判定は変えていません（triage {actionResult.decision_diff.from_triage_tier ?? "—"} →{" "}
                {actionResult.decision_diff.to_triage_tier ?? "—"} / 科目{" "}
                {actionResult.decision_diff.from_account_code ?? "—"} →{" "}
                {actionResult.decision_diff.to_account_code ?? "—"}）
              </p>
            </div>
          ) : null}

          {detailLoading ? <StateLoading rows={4} message="伝票を読み込んでいます" /> : null}
          {!detailLoading && detailError ? (
            <StateError
              code={detailError.code}
              message={detailError.message}
              traceId={detailError.traceId}
              retryable
              onRetry={refreshDetail}
            />
          ) : null}
          {!detailLoading && !detailError && !detail ? (
            <StateEmpty
              title="確認する伝票が選ばれていません"
              reason="左のキューから伝票を選ぶと、ここに判定根拠と操作が表示されます。"
              countEvidence={`このタブ ${formatCount(queue.length)} 件`}
            />
          ) : null}

          {detail ? (
            <>
              <section className="panel" aria-labelledby="inspection-heading">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <h2 id="inspection-heading" className="text-subhead font-medium text-ink">
                      <span className="mono">{detail.claim_no}</span>
                      <span className="ml-2 text-caption text-ink-secondary">{detail.title}</span>
                    </h2>
                    <p className="mt-1 text-meta text-ink-muted">
                      {detail.applicant_display_name}・{detail.department}・申請{" "}
                      {formatDateTime(detail.submitted_at)}・科目{" "}
                      {accountLabel(detail.selected_account_code)}
                    </p>
                    <p
                      className="mt-2 max-w-prose text-caption text-ink-secondary"
                      data-testid="purpose-masked"
                    >
                      使途（マスク済み）: {detail.purpose_masked_text || "記録なし"}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <TriageBadge status={detail.status} />
                    <span className="text-caption text-ink tabular-nums">
                      {formatYen(detail.total_amount)}
                    </span>
                    <span className="text-caption text-ink-secondary tabular-nums">
                      {formatRate(detail.confidence_score)}
                    </span>
                  </div>
                </div>
                {isSelf ? (
                  <p className="mt-2 flex items-center gap-1 text-caption text-warning">
                    <CircleAlert
                      aria-hidden="true"
                      size={tokens.icon.sizeSmall}
                      strokeWidth={tokens.icon.strokeWidth}
                    />
                    自分の申請です。承認・差戻し・却下はできません（職務分掌）。
                  </p>
                ) : null}
                <p className="mt-2">
                  <Link href={`/claims/${detail.id}`} className="btn-link">
                    伝票詳細（判定タイムライン）を開く
                    <ArrowRight
                      aria-hidden="true"
                      size={tokens.icon.sizeSmall}
                      strokeWidth={tokens.icon.strokeWidth}
                    />
                  </Link>
                </p>
              </section>

              {/* 1. 論点ハイライト（最大 3 件 + 他 N 件） */}
              <section aria-label="論点ハイライト" className="panel">
                <div className="flex flex-wrap items-baseline justify-between gap-1">
                  <h3 className="text-body font-medium text-ink">論点ハイライト</h3>
                  <span className="text-meta text-ink-muted tabular-nums">
                    {formatCount(highlights.length)} 件
                  </span>
                </div>
                {highlights.length === 0 ? (
                  <p className="mt-1 text-caption text-ink-secondary">
                    記録された論点はありません。判定根拠（下のゲート）を確認してください。
                  </p>
                ) : (
                  <>
                    <ul className="mt-2 flex flex-col gap-1">
                      {shownHighlights.map((text) => (
                        <li key={text} className="flex items-start gap-1 text-caption text-ink-secondary">
                          <span
                            aria-hidden="true"
                            className="mt-1 inline-block h-2 w-2 shrink-0 rounded-tag"
                            style={{ backgroundColor: tokens.semantic.amber.dot }}
                          />
                          {text}
                        </li>
                      ))}
                    </ul>
                    {highlights.length > 3 ? (
                      <button
                        type="button"
                        className="btn-quiet mt-1"
                        onClick={() => setHighlightOpen((current) => !current)}
                        aria-expanded={highlightOpen}
                      >
                        {highlightOpen ? "折りたたむ" : `他 ${formatCount(highlights.length - 3)} 件`}
                      </button>
                    ) : null}
                  </>
                )}
              </section>

              {/* 2. T-1 チェックリスト */}
              <RuleChecklist timeline={detail.timeline} />

              {/* 3. 原本とマスク済み OCR */}
              <section aria-label="原本と OCR" className="panel">
                <div className="flex flex-wrap items-baseline justify-between gap-1">
                  <h3 className="text-body font-medium text-ink">原本と OCR（マスク済み）</h3>
                  <span className="text-meta text-ink-muted">
                    モック OCR（デモデータ）
                  </span>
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
                          {formatYen(item.amount_incl_tax)}・税率 {item.tax_rate}%
                        </p>
                        <p className="mt-1 whitespace-pre-line break-all text-caption text-ink-secondary">
                          {item.masked_ocr_text || "マスク済み OCR の記録がありません。"}
                        </p>
                      </div>
                    ))
                  )}
                </div>
              </section>

              {/* 4. AI 判定根拠（推奨科目・RAG・veto） */}
              <ReasonPanel
                timeline={detail.timeline}
                selectedAccountCode={detail.selected_account_code}
                recommendedAccountCode={detail.recommended_account_code}
                accountMatched={detail.account_matched}
              />
              {rag ? (
                <RagSourceCard
                  data={rag}
                  openCode={ragOpenCode}
                  onOpen={setRagOpenCode}
                  onClose={() => setRagOpenCode(null)}
                />
              ) : null}

              {/* 5. アクションバー（主動作は 1 つ） */}
              <section aria-label="レビューの操作" className="panel">
                <h3 className="text-body font-medium text-ink">判定</h3>
                {actionDisabledReason ? (
                  <div className="mt-2 rounded-card border border-hairline bg-surface-raised p-3">
                    <p className="text-caption text-ink-secondary">{actionDisabledReason}</p>
                    {isSelf ? (
                      <div className="mt-2 flex flex-wrap items-center gap-2">
                        <p className="text-meta text-ink-muted">
                          他の経理へ引き継ぐときは、次の文面をコピーして渡してください（画面から担当の付け替えは行いません）。
                        </p>
                        <CopyToClipboard value={handoffText(detail)} label="引継メモ" />
                      </div>
                    ) : null}
                  </div>
                ) : (
                  <>
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={actionBusy}
                        onClick={() => {
                          void handleAction("APPROVE");
                        }}
                        data-testid="approve-button"
                      >
                        <ClipboardCheck
                          aria-hidden="true"
                          size={tokens.icon.sizeSmall}
                          strokeWidth={tokens.icon.strokeWidth}
                        />
                        {primaryLabel}
                      </button>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={actionBusy}
                        onClick={() => {
                          setActionError(null);
                          setComposer("RETURN");
                        }}
                      >
                        <Undo2
                          aria-hidden="true"
                          size={tokens.icon.sizeSmall}
                          strokeWidth={tokens.icon.strokeWidth}
                        />
                        人手で差戻し
                      </button>
                      <button
                        type="button"
                        className="btn-quiet"
                        disabled={actionBusy}
                        onClick={() => {
                          setActionError(null);
                          setComposer("REJECT");
                        }}
                      >
                        <XCircle
                          aria-hidden="true"
                          size={tokens.icon.sizeSmall}
                          strokeWidth={tokens.icon.strokeWidth}
                        />
                        却下
                      </button>
                    </div>
                    <p className="mt-2 text-meta text-ink-muted">
                      ショートカット: Ctrl/⌘+Enter で{primaryLabel}、R で人手差戻し、Esc で閉じる。
                    </p>
                  </>
                )}

                {composer ? (
                  <div className="mt-3 rounded-card border border-hairline bg-surface-raised p-3">
                    <label className="field-label" htmlFor="review-comment">
                      {composer === "RETURN"
                        ? "差戻しの理由（申請者にそのまま渡ります・必須）"
                        : "却下の理由（必須）"}
                    </label>
                    <textarea
                      id="review-comment"
                      ref={composerRef}
                      className="field-input h-auto py-2"
                      rows={3}
                      maxLength={2000}
                      value={comment}
                      onChange={(event) => setComment(event.target.value)}
                    />
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={actionBusy || !comment.trim()}
                        onClick={() => {
                          if (composer) void handleAction(composer);
                        }}
                      >
                        {composer === "RETURN" ? "差戻しを実行" : "却下を実行"}
                      </button>
                      <button
                        type="button"
                        className="btn-quiet"
                        onClick={() => {
                          setComposer(null);
                          setComment("");
                        }}
                      >
                        取り消す
                      </button>
                    </div>
                  </div>
                ) : null}
              </section>
            </>
          ) : null}
        </section>
      </div>
    </div>
  );
}

/* ==========================================================================
 * 表示用の導出
 * ========================================================================== */

/** 論点ハイライト（§7.3）。材料は伝票詳細の記録だけで、推測の文章を作らない。 */
function buildHighlights(detail: ClaimDetail): string[] {
  const highlights: string[] = [];
  const stage4 = [...detail.timeline]
    .reverse()
    .find((entry) => entry.stage === "STAGE4_DECISION");
  const gates = readGates(stage4);

  for (const gate of gates) {
    if (gate.passed) continue;
    const text = GATE_HIGHLIGHTS[gate.gate];
    if (text) highlights.push(text);
  }
  if (detail.status_detail) {
    const text = STATUS_DETAIL_HIGHLIGHTS[detail.status_detail];
    if (text) highlights.push(text);
  }
  if (
    detail.account_matched === false &&
    !highlights.some((text) => text.startsWith("選択科目と AI 推奨科目"))
  ) {
    highlights.push("選択科目と AI 推奨科目が一致していません（スコア上限 0.86）。");
  }
  if (detail.return_guidance_text) {
    const firstLine = detail.return_guidance_text.split("\n")[0]?.trim();
    if (firstLine) highlights.push(`差戻し文面: ${firstLine}`);
  }
  return [...new Set(highlights)];
}

function readGates(
  entry: ClaimTimelineEntry | undefined,
): Array<{ gate: string; passed: boolean }> {
  const snapshot = entry?.output_snapshot;
  if (!snapshot || !Array.isArray(snapshot.gates)) return [];
  return snapshot.gates.flatMap((raw) => {
    if (typeof raw !== "object" || raw === null) return [];
    const record = raw as Record<string, unknown>;
    if (typeof record.gate !== "string" || typeof record.passed !== "boolean") return [];
    return [{ gate: record.gate, passed: record.passed }];
  });
}

/** 引継メモ（§7.3「引継ボタン」。担当の付け替え API は無いため文面だけを渡す）。 */
function handoffText(detail: ClaimDetail): string {
  return `伝票 ${detail.claim_no} の承認をお願いします。申請者 ${detail.applicant_display_name}、金額 ${formatYen(
    detail.total_amount,
  )}、状態 ${detail.status}、AI スコア ${formatScore(detail.confidence_score)}。`;
}
