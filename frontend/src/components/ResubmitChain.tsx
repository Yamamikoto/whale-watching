"use client";

/**
 * 再提出チェーン（設計書 §7.5「ヘッダに伝票番号 + 改ざんロックのアイコン。親→子のチェーン
 * （`resubmit_seq` を番号付きリストで表示）」。§6.5 の `parent_claim_id` / `resubmit_seq`）。
 *
 * - 親・自分・子を `resubmit_seq` の順に並べ、自分を強調する（色だけに依存せずラベルを持つ）。
 * - 旧伝票が不変であることは値（status）で示す（§5.4「親は SUPERSEDED」）。
 */

import Link from "next/link";

import { formatDateTime } from "@/lib/format";
import type { ClaimChainNode, ClaimDetail } from "@/lib/types";

import { TriageBadge } from "./TriageBadge";

type ChainRow = ClaimChainNode & { current: boolean };

export function ResubmitChain({ claim }: { claim: ClaimDetail }) {
  const rows: ChainRow[] = [];
  if (claim.parent) rows.push({ ...claim.parent, current: false });
  rows.push({
    id: claim.id,
    claim_no: claim.claim_no,
    resubmit_seq: claim.resubmit_seq,
    status: claim.status,
    created_at: claim.created_at,
    current: true,
  });
  for (const child of claim.children) {
    rows.push({ ...child, current: false });
  }
  rows.sort((a, b) => a.resubmit_seq - b.resubmit_seq);

  const hasChain = rows.length > 1;

  return (
    <section aria-label="再提出のチェーン" className="panel">
      <div className="flex flex-wrap items-baseline justify-between gap-1">
        <h3 className="text-body font-medium text-ink">再提出のチェーン</h3>
        <p className="text-meta text-ink-muted tabular-nums">
          {hasChain ? `${rows.length} 件（再提出 ${rows.length - 1} 回）` : "初回提出（再提出なし）"}
        </p>
      </div>

      <ol className="mt-3 flex flex-col gap-1">
        {rows.map((row) => (
          <li
            key={`${row.id}-${row.resubmit_seq}`}
            data-testid={`chain-row-${row.resubmit_seq}`}
            className={
              row.current
                ? "flex flex-wrap items-center gap-2 rounded-control border border-hairline-strong bg-surface-selected px-3 py-1"
                : "flex flex-wrap items-center gap-2 rounded-control border border-transparent px-3 py-1"
            }
          >
            <span className="w-6 shrink-0 text-caption text-ink-muted tabular-nums">
              {row.resubmit_seq}
            </span>
            {row.current ? (
              <span className="text-caption font-medium text-ink" data-testid="chain-current">
                {row.claim_no}（この伝票）
              </span>
            ) : (
              <Link href={`/claims/${row.id}`} className="mono">
                {row.claim_no}
              </Link>
            )}
            <TriageBadge status={row.status} />
            <span className="text-meta text-ink-muted tabular-nums">
              作成 {formatDateTime(row.created_at)}
            </span>
          </li>
        ))}
      </ol>

      {hasChain ? (
        <p className="mt-2 text-meta text-ink-muted">
          差戻し後の修正は同じ伝票を書き換えず、内容を引き継いだ新しい伝票（`parent_claim_id`）で行います。
          旧伝票は読み取り専用です。
        </p>
      ) : null}
    </section>
  );
}
