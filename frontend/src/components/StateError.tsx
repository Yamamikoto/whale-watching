"use client";

/**
 * エラー面（設計書 §7.6「§6.0(b) の `code` と日本語メッセージ + `trace_id` + 再試行（retryable のみ）」、
 * および §7.9 の共通規定「対象・理由・次の動作を必ず書く」。色は §7.0 のトークンだけを使う。
 *
 * 楽観ロックの競合（409）は §7.6 の规定どおり「内容の再確認」を促す導線に切り替える。
 */

import { useState } from "react";

export type ErrorStateProps = {
  /** §6.0(b) の `code`（技術語なので表示してよい。§7.9 のログイン画面では出さない） */
  code?: string | null;
  /** 日本語メッセージ（サーバ応答の `message` をそのまま使う。§7.6・§7.9） */
  message: string;
  /** 再試行できるか（§6.0(b) の `retryable` が false のときはボタンを出さない） */
  retryable?: boolean;
  onRetry?: () => void;
  traceId?: string | null;
  /** 409 などの「内容の再確認」導線（§7.6）。画面から差し替える場合用 */
  children?: React.ReactNode;
};

export function StateError({
  code,
  message,
  retryable = false,
  onRetry,
  traceId,
  children,
}: ErrorStateProps) {
  return (
    <section role="alert" className="panel border-l-4 border-danger-dot">
      <h3 className="text-subhead font-medium text-ink">処理できませんでした</h3>
      <p className="mt-1 max-w-prose text-body text-ink-secondary">{message}</p>
      <dl className="mt-3 flex flex-col gap-1 text-meta text-ink-muted">
        {code ? (
          <div className="flex gap-1">
            <dt className="shrink-0">コード</dt>
            <dd className="mono break-all">{code}</dd>
          </div>
        ) : null}
        {traceId ? (
          <div className="flex items-center gap-1">
            <dt className="shrink-0">trace_id</dt>
            <dd className="mono break-all">{traceId}</dd>
            <dd>
              <TraceIdCopy traceId={traceId} />
            </dd>
          </div>
        ) : null}
      </dl>
      <div className="mt-3 flex flex-wrap items-center gap-1">
        {children}
        {retryable && onRetry ? (
          <button type="button" className="btn-primary" onClick={onRetry}>
            再試行
          </button>
        ) : null}
      </div>
    </section>
  );
}

/**
 * 楽観ロックの競合（§7.6「409 は**楽観ロックの競合**として『内容の再確認』を促す導線」）。
 * §6.0(b) の 409 コードは `CONFLICT_VERSION` / `INVALID_STATE_TRANSITION` / `PIPELINE_BUSY` /
 * `IDEMPOTENCY_KEY_CONFLICT` / `IMMUTABLE_AFTER_RETURN` / `DUPLICATE_RECEIPT`。
 */
export function StateConflictError({
  code,
  message,
  onReload,
  traceId,
}: {
  code: string;
  message: string;
  onReload: () => void;
  traceId?: string | null;
}) {
  return (
    <StateError code={code} message={message} traceId={traceId}>
      <button type="button" className="btn-primary" onClick={onReload}>
        最新の内容を読み直す
      </button>
    </StateError>
  );
}

/** trace_id をその場でコピーできる導線（§7.6「コピー導線」。§7.4 のタイムラインと同じ形）。 */
export function TraceIdCopy({
  traceId,
  label = "コピー",
}: {
  traceId: string;
  label?: string;
}) {
  return <CopyToClipboard value={traceId} label={label} />;
}

/**
 * 値をその場でコピーできる導線（§7.6「印刷・コピー」・§7.4「`trace_id` をコピー可能」）。
 * 画面のどの値にも付けられるよう、ここで 1 実実だけ持つ（§7.7 の追加ファイルを作らない）。
 */
export function CopyToClipboard({
  value,
  label = "コピー",
}: {
  value: string;
  label?: string;
}) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn-quiet"
      onClick={() => {
        void navigator.clipboard.writeText(value).then(
          () => {
            setCopied(true);
            window.setTimeout(() => setCopied(false), 2000);
          },
          () => setCopied(false),
        );
      }}
    >
      {copied ? "コピーしました" : `${label} をコピー`}
    </button>
  );
}
