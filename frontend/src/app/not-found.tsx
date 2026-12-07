import Link from "next/link";

/**
 * 404（設計書 §7.6「404: 伝票が見つかりません + 一覧・検索への導線」。§7.9 はその画面で完結させる）。
 *
 * URL を推測して見つけられたことにしない（§7.0「検証できない主張禁止」）。
 */

export default function NotFound() {
  return (
    <main className="min-h-dvh bg-page">
      <div className="page-container py-10">
        <section className="panel max-w-prose" role="alert">
          <p className="text-caption text-ink-muted">404</p>
          <h1 className="mt-1 text-subhead font-medium text-ink">
            伝票が見つかりません
          </h1>
          <p className="mt-2 text-body text-ink-secondary">
            指定した住所に対応する伝票はありません。削除されたか、URL を書き換えた
            のかもしれません。一覧と検索から見つけてください。
          </p>
          <div className="mt-4 flex flex-wrap gap-1">
            <Link href="/claims" className="btn-primary">
              自分の伝票一覧
            </Link>
            <Link href="/audit" className="btn-secondary">
              監査ログで検索
            </Link>
          </div>
        </section>
      </div>
    </main>
  );
}
