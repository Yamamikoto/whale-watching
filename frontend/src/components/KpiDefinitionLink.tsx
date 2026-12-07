"use client";

/**
 * KPI 定義へのリンク（設計書 §7.4「KPI 定義へのリンク（ツールチップ／節へのアンカー）を必ず付ける（§8.3 の定義と一致すること）」）。
 * API が返す `definition` の文言だけを差し、§8.3 本文の写し合わせを確認できるようにする。
 * §7.7 の `KpiDefinitionLink`。
 */

import { Info } from "lucide-react";

import { tokens } from "@/lib/design-tokens";

export function KpiDefinitionLink({
  code,
  label,
  definition,
}: {
  /** KPI の `code`（§8.3 の指標キー。アンカー ID に使う） */
  code: string;
  label: string;
  /** §8.3 の定義文（`GET /audit/kpi` の `definition` と同じものを出す） */
  definition: string;
}) {
  const anchorId = `kpi-def-${code}`;
  return (
    <details className="relative">
      <summary className="flex cursor-pointer list-none items-center gap-1 text-caption text-ink-muted">
        <Info
          aria-hidden="true"
          size={tokens.icon.sizeSmall}
          strokeWidth={tokens.icon.strokeWidth}
        />
        {`定義（${label}）`}
      </summary>
      <div
        id={anchorId}
        className="mt-1 max-w-prose rounded-control border border-hairline bg-surface-raised p-3 text-caption text-ink-secondary"
      >
        <p className="mono">{code}</p>
        <p className="mt-1">{definition}</p>
        <p className="mt-1 text-meta text-ink-muted">
          定義は設計書 §8.3 と同じものを API から受け取っています。
        </p>
      </div>
    </details>
  );
}
