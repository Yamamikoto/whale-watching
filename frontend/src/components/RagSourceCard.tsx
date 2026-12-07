"use client";

/**
 * RAG の根拠カード（設計書 §7.3「`rag_ref_codes`（クリックで §7.7 の `RagSourceCard` へ）」。
 *
 * - 材料は監査タイムラインの `STAGE3_RAG`（`RAG_RETRIEVED`）にある `source_codes` と
 *   `backend` / `index_version`。LLM が本文で引用した ID ではなく、**実際の検索結果**を出す
 *   （§5.5.2「実際の根拠は `rag_retrievals` が正」）。
 * - 参照断片（`snippet_masked`）は伝票詳細の応答に含まれないため、推測で書かず
 *   「取得できない」と明示する（§7.0）。
 */

import { FileSearch, X } from "lucide-react";

import { tokens } from "@/lib/design-tokens";
import type { ClaimTimelineEntry } from "@/lib/types";

export type RagSource = {
  code: string;
  backend: string | null;
  indexVersion: string | null;
};

export type RagSourceData = {
  /** `RAG_RETRIEVED` が記録されているか（0 件なら UNKNOWN = 根拠なし） */
  retrieved: boolean;
  hitCount: number | null;
  backend: string | null;
  indexVersion: string | null;
  sources: RagSource[];
};

/** タイムラインから根拠の一覧を作る（純関数）。 */
export function buildRagSources(
  timeline: readonly ClaimTimelineEntry[],
): RagSourceData {
  const rows = timeline.filter(
    (entry) => entry.stage === "STAGE3_RAG" && entry.event_code === "RAG_RETRIEVED",
  );
  const row = rows.at(-1);
  if (!row?.output_snapshot) {
    return {
      retrieved: false,
      hitCount: 0,
      backend: null,
      indexVersion: null,
      sources: [],
    };
  }
  const snapshot = row.output_snapshot;
  const codes = Array.isArray(snapshot.source_codes)
    ? snapshot.source_codes.filter((value): value is string => typeof value === "string")
    : [];
  const backend = typeof snapshot.backend === "string" ? snapshot.backend : null;
  const indexVersion = typeof snapshot.index_version === "string" ? snapshot.index_version : null;
  return {
    retrieved: true,
    hitCount:
      typeof snapshot.hit_count === "number" && Number.isFinite(snapshot.hit_count)
        ? snapshot.hit_count
        : codes.length,
    backend,
    indexVersion,
    sources: codes.map((code) => ({ code, backend, indexVersion })),
  };
}

export type RagSourceCardProps = {
  data: RagSourceData;
  /** 開いている根拠のコード（Esc は親が `onClose` で閉じる） */
  openCode: string | null;
  onOpen: (code: string) => void;
  onClose: () => void;
};

export function RagSourceCard({ data, openCode, onOpen, onClose }: RagSourceCardProps) {
  const open = data.sources.find((source) => source.code === openCode) ?? null;

  return (
    <section aria-label="RAG の根拠" className="panel">
      <div className="flex flex-wrap items-baseline justify-between gap-1">
        <h3 className="text-body font-medium text-ink">根拠（規程・過去仕訳）</h3>
        <p className="text-meta text-ink-muted tabular-nums">
          {data.retrieved
            ? `検索結果 ${data.hitCount ?? data.sources.length} 件 / ${data.backend ?? "—"} / index ${data.indexVersion ?? "—"}`
            : "検索結果の記録なし（UNKNOWN として扱われます）"}
        </p>
      </div>

      {data.sources.length === 0 ? (
        <p className="mt-2 text-caption text-ink-secondary">
          参照できる規程・過去仕訳が見つかっていません。根拠が無い場合は自動承認しません（fail-closed）。
        </p>
      ) : (
        <ul className="mt-2 flex flex-wrap gap-1">
          {data.sources.map((source) => (
            <li key={source.code}>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => onOpen(source.code)}
              >
                <FileSearch
                  aria-hidden="true"
                  size={tokens.icon.sizeSmall}
                  strokeWidth={tokens.icon.strokeWidth}
                />
                <span className="mono">{source.code}</span>
              </button>
            </li>
          ))}
        </ul>
      )}

      {open ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`根拠 ${open.code}`}
          className="fixed inset-0 z-50 flex items-center justify-center bg-page p-6"
        >
          <div className="panel-raised w-full max-w-lg">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h4 className="text-subhead font-medium text-ink">根拠 {open.code}</h4>
                <p className="mt-1 text-caption text-ink-secondary">
                  実際の検索結果（`rag_retrievals`）の要約です。LLM が引用した ID そのものではありません。
                </p>
              </div>
              <button type="button" className="btn-quiet" onClick={onClose}>
                <X
                  aria-hidden="true"
                  size={tokens.icon.sizeSmall}
                  strokeWidth={tokens.icon.strokeWidth}
                />
                閉じる
              </button>
            </div>
            <dl className="mt-3 grid gap-2 text-caption">
              <div className="flex gap-2">
                <dt className="w-24 shrink-0 text-ink-muted">参照元</dt>
                <dd className="mono break-all text-ink">{open.code}</dd>
              </div>
              <div className="flex gap-2">
                <dt className="w-24 shrink-0 text-ink-muted">backend</dt>
                <dd className="mono break-all text-ink">{open.backend ?? "—"}</dd>
              </div>
              <div className="flex gap-2">
                <dt className="w-24 shrink-0 text-ink-muted">index 版数</dt>
                <dd className="mono break-all text-ink">{open.indexVersion ?? "—"}</dd>
              </div>
            </dl>
            <p className="mt-3 text-caption text-ink-muted">
              参照断片（マスク済みスニペット）は伝票詳細の応答に含まれないため、この画面では表示できません。
              断片は監査ログの検索結果（`/audit`）で確認してください。
            </p>
            <div className="mt-4">
              <button type="button" className="btn-primary" onClick={onClose}>
                閉じる
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
