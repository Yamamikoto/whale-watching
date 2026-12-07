import type { Metadata } from "next";

import { LoginForm } from "@/components/LoginForm";

/**
 * ログイン画面（設計書 §7.9「左に短い説明（何のアプリか 1 文）、右にフォーム」。§7.1 の方向どおり装飾はしない）。
 * chrome（サイドナビ・デモ banner）は付けさない。§7.9 は「その画面で完結させる」ため。
 */

export const metadata: Metadata = {
  title: "ログイン | 経費精算AIエージェント",
  description: "社内経費の申請・承認・監査を、証跡を残して扱うための画面です。",
};

export default function LoginPage({
  searchParams,
}: {
  searchParams: { next?: string };
}) {
  const nextPath = searchParams?.next ?? "/";
  return (
    <main className="min-h-dvh bg-page">
      <div className="mx-auto flex w-full max-w-content flex-col gap-8 px-6 py-10 md:min-h-dvh md:flex-row md:items-center md:gap-8">
        <section className="md:flex-1">
          <h1 className="text-page-title font-medium text-ink">
            経費精算AIエージェント
          </h1>
          <p className="mt-2 max-w-prose text-subhead text-ink-secondary">
            領収書の添付から承認までを、証跡を残しながら 1 画面で完結させる、
            経理と申請者のための社内ツールです。
          </p>
          <p className="mt-4 max-w-prose text-caption text-ink-muted">
            AI が判定した内容は、必ず根拠（ルール・参照した規程・ハッシュ）と一緒に残ります。
            AI が決めるのは提案までで、承認は人間が行います。
          </p>
        </section>
        <div className="md:flex-1 md:flex md:justify-end">
          <LoginForm nextPath={nextPath} />
        </div>
      </div>
    </main>
  );
}
