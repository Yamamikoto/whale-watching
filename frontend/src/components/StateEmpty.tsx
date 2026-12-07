/**
 * 空状態（設計書 §7.6「見出しは対象の名前 + 理由 + 次動作。**件数**で根拠を書く。絵文字・装飾イラストは禁止」。
 * §7.3「空状態は『表示中のキューに該当する伝票はありません（自動承認は 8 件です）』と件数で根拠を出す」）。
 */

import type { ReactNode } from "react";

export function StateEmpty({
  title,
  reason,
  countEvidence,
  action,
}: {
  /** 対象の名前（例:「審査待ちの伝票はありません」） */
  title: string;
  /** 理由（対象・理由・次の動作の順で書く。§7.6） */
  reason?: string;
  /** 根拠となる件数（数値で示す。§7.6「件数で根拠を書く」） */
  countEvidence?: ReactNode;
  /** 次動作（地味なテキスト導線。バッジにしない。§7.2） */
  action?: ReactNode;
}) {
  return (
    <section
      className="panel flex flex-col gap-1"
      role="status"
      aria-live="polite"
    >
      <h3 className="text-subhead font-medium text-ink">{title}</h3>
      {/* 理由（対象・理由・次の動作の順で書く。§7.6） */}
      {reason ? (
        <p className="max-w-prose text-body text-ink-secondary">{reason}</p>
      ) : null}
      {countEvidence ? (
        <p className="text-caption text-ink-muted tabular-nums">
          {countEvidence}
        </p>
      ) : null}
      {action ? <div className="mt-1">{action}</div> : null}
    </section>
  );
}
