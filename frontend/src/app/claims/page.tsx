"use client";

/**
 * 自分の伝票一覧（サイドバー「自分の伝票」の着地点。設計書 §4.9 `GET /claims` / §7.1）。
 *
 * - `AppShell` の中に置き、左のナビを常時表示する（詳細から戻る導線を失わない）。
 * - 一覧は `claimsApi.list`（カーソル・ステータス絞り込み）。行は詳細 `/claims/{id}` へのリンク。
 * - 色は design-tokens のみ。行は surface step + hairline で、色だけで状態を表さない（TriageBadge がラベルを持つ）。
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { RotateCw } from "lucide-react";

import { AppShell, useShell } from "@/components/AppShell";
import { StateEmpty } from "@/components/StateEmpty";
import { StateError } from "@/components/StateError";
import { StateLoading } from "@/components/StateLoading";
import { TriageBadge } from "@/components/TriageBadge";
import { claimsApi, ensureApiError, type ApiError } from "@/lib/api";
import { tokens } from "@/lib/design-tokens";
import { formatDateTime, formatYen } from "@/lib/format";
import { accountLabel, type ClaimListItem } from "@/lib/types";

const STATUS_OPTIONS = [
  { value: "", label: "すべて" },
  { value: "DRAFT", label: "下書き" },
  { value: "PROCESSING", label: "処理中" },
  { value: "NEEDS_REVIEW_YELLOW", label: "要確認（黄）" },
  { value: "NEEDS_REVIEW_RED", label: "要確認（赤）" },
  { value: "RETURNED_BY_AI", label: "AI 差戻し" },
  { value: "RETURNED_BY_HUMAN", label: "人手差戻し" },
  { value: "AUTO_APPROVED", label: "自動承認" },
  { value: "APPROVED", label: "承認済み" },
  { value: "REJECTED", label: "却下" },
  { value: "CANCELLED", label: "取消" },
] as const;

const PAGE_SIZE = 50;

export default function ClaimsPage() {
  return (
    <AppShell>
      <ClaimsContent />
    </AppShell>
  );
}

function ClaimsContent() {
  const { session } = useShell();
  const role = session?.user.role_code ?? null;
  const allowed =
    role === "APPLICANT" ||
    role === "ACCOUNTING" ||
    role === "ADMIN" ||
    role === "AUDITOR";
  const privileged =
    role === "ACCOUNTING" || role === "ADMIN" || role === "AUDITOR";

  const [status, setStatus] = useState("");
  const [items, setItems] = useState<ClaimListItem[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [appending, setAppending] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    if (!allowed) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    claimsApi
      .list({
        status: status || undefined,
        limit: PAGE_SIZE,
        sort: "-created_at",
      })
      .then((response) => {
        if (cancelled) return;
        setItems(response.items);
        setNextCursor(response.next_cursor);
      })
      .catch((raw) => {
        if (cancelled) return;
        setError(ensureApiError(raw));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [allowed, status, nonce]);

  const loadMore = useCallback(() => {
    if (!nextCursor || appending) return;
    setAppending(true);
    setError(null);
    claimsApi
      .list({
        status: status || undefined,
        limit: PAGE_SIZE,
        cursor: nextCursor,
        sort: "-created_at",
      })
      .then((response) => {
        setItems((current) => [...current, ...response.items]);
        setNextCursor(response.next_cursor);
      })
      .catch((raw) => setError(ensureApiError(raw)))
      .finally(() => setAppending(false));
  }, [appending, nextCursor, status]);

  if (!allowed) {
    return (
      <div className="page-container">
        <StateEmpty
          title="この画面は利用できません"
          reason="伝票一覧は、申請者・経理・管理者・監査のみ利用できます。"
          action={
            <Link href="/" className="btn-primary">
              ダッシュボードへ戻る
            </Link>
          }
        />
      </div>
    );
  }

  return (
    <div className="page-container">
      <header className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="page-title">{privileged ? "全ての伝票" : "自分の伝票"}</h1>
          <p className="mt-1 text-caption text-ink-secondary">
            {privileged
              ? `全ロールの伝票と、AI・人間の判定状況の一覧です${
                  role === "AUDITOR" ? "（読み取り専用）" : ""
                }。`
              : "提出した伝票と、AI・人間の判定状況の一覧です。"}
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1">
            <span className="field-label">状態</span>
            <select
              className="field-input w-auto"
              value={status}
              onChange={(event) => setStatus(event.target.value)}
            >
              {STATUS_OPTIONS.map((option) => (
                <option key={option.value || "all"} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => setNonce((current) => current + 1)}
          >
            <RotateCw
              aria-hidden="true"
              size={tokens.icon.sizeSmall}
              strokeWidth={tokens.icon.strokeWidth}
            />
            更新
          </button>
        </div>
      </header>

      {error ? (
        <div className="mt-4">
          <StateError
            code={error.code}
            message={error.message}
            traceId={error.traceId}
            retryable={error.retryable}
            onRetry={() => setNonce((current) => current + 1)}
          />
        </div>
      ) : loading ? (
        <div className="mt-4">
          <StateLoading rows={6} message="伝票を読み込んでいます" />
        </div>
      ) : items.length === 0 ? (
        <div className="mt-4">
          <StateEmpty
            title="伝票がありません"
            reason={
              status
                ? "この状態の伝票はありません。別の状態を選んでください。"
                : privileged
                  ? "表示できる伝票がありません。"
                  : "まだ伝票を提出していません。経費精算の申請から作成できます。"
            }
            action={
              role === "APPLICANT" ? (
                <Link href="/apply" className="btn-primary">
                  経費精算の申請へ
                </Link>
              ) : undefined
            }
          />
        </div>
      ) : (
        <>
          <ul
            className="panel mt-4 flex flex-col gap-1 p-1"
            aria-label="伝票一覧"
          >
            {items.map((item) => (
              <li key={item.id}>
                <Link
                  href={`/claims/${item.id}`}
                  data-testid={`claim-list-row-${item.id}`}
                  className="flex min-h-row-default items-center gap-2 rounded-control border border-transparent px-3 py-1 hover:bg-surface-raised"
                >
                  <span className="flex min-w-0 flex-1 flex-col justify-center gap-1">
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="mono truncate">{item.claim_no}</span>
                      <TriageBadge status={item.status} />
                      {item.resubmit_seq > 1 ? (
                        <span className="text-meta text-ink-muted">
                          再提出 {item.resubmit_seq}
                        </span>
                      ) : null}
                    </span>
                    <span className="flex flex-wrap items-center gap-2 text-meta text-ink-muted">
                      <span className="tabular-nums">
                        {item.submitted_at
                          ? formatDateTime(item.submitted_at)
                          : "未提出"}
                      </span>
                      <span>{item.applicant_display_name}</span>
                      <span>{item.department}</span>
                      <span className="truncate">
                        {accountLabel(item.selected_account_code)}
                      </span>
                    </span>
                  </span>
                  <span className="shrink-0 text-caption text-ink tabular-nums">
                    {formatYen(item.total_amount)}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
          {nextCursor ? (
            <div className="mt-2 flex justify-center">
              <button
                type="button"
                className="btn-quiet"
                onClick={loadMore}
                disabled={appending}
              >
                {appending ? "読み込み中…" : "次を表示"}
              </button>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
