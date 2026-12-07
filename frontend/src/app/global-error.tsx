"use client";

/**
 * ルートレイアウト由来のエラー（`layout.tsx` が壊れたとき专用的に html を描く。Next.js の规定）。
 * §7.6 の 5xx 面と同じ形（追跡番号 + 再読込）を、chrome なしで出す。
 */

import { useEffect } from "react";

export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("[アプリ全体で処理できないエラー]", error.digest ?? "trace_id なし");
  }, [error]);

  return (
    <html lang="ja">
      <body className="min-h-dvh bg-page font-sans text-ink antialiased">
        <main className="page-container py-10">
          <section className="panel max-w-prose" role="alert">
            <p className="text-caption text-ink-muted">処理できませんでした</p>
            <h1 className="mt-1 text-subhead font-medium text-ink">
              アプリを起動できませんでした
            </h1>
            <p className="mt-2 text-body text-ink-secondary">
              読み込みをやり直しても表示できないときは、ページを再読み込みしてください。
            </p>
            <p className="mt-3 text-meta text-ink-muted">
              追跡番号 {error.digest ?? "trace_id なし"}
            </p>
            <div className="mt-4">
              <button type="button" className="btn-primary" onClick={reset}>
                再読み込み
              </button>
            </div>
          </section>
        </main>
      </body>
    </html>
  );
}
