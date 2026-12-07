"use client";

/**
 * ルート単位のエラー面（設計書 §7.6「5xx: 『処理できませんでした』と `trace_id` と再試行」。
 * §7.9 の「その画面で完結」）。画面側で trace_id を取れない場合は、無いことを黙らせず書く。
 */

import { useEffect } from "react";
import Link from "next/link";

export default function RouteError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    // 秘密値・PII・生 OCR を混ぜないため、本文は出さず digest（追跡番号）だけを残す
    console.error("[画面で処理できないエラー]", error.digest ?? "trace_id なし");
  }, [error]);

  return (
    <main className="min-h-dvh bg-page">
      <div className="page-container py-10">
        <section className="panel max-w-prose" role="alert">
          <p className="text-caption text-ink-muted">処理できませんでした</p>
          <h1 className="mt-1 text-subhead font-medium text-ink">
            画面を表示できませんでした
        </h1>
          <p className="mt-2 text-body text-ink-secondary">
            時間をおいて再試行するか、一覧からもう一度開いてください。
            送信済みの内容が失われたかどうかは、ここで判断できません。
          </p>
          <p className="mt-3 text-meta text-ink-muted">
            追跡番号 {error.digest ?? "trace_id なし"}
          </p>
          <div className="mt-4 flex flex-wrap gap-1">
            <button type="button" className="btn-primary" onClick={reset}>
              再試行
            </button>
            <Link href="/claims" className="btn-secondary">
              自分の伝票一覧
            </Link>
          </div>
        </section>
      </div>
    </main>
  );
}
