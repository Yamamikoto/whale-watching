import type { Metadata } from "next";
import Link from "next/link";

/**
 * 403（操作できない）ページ（設計書 §7.6「403: 誰の・どの操作をどこで試したかと戻り導線、`trace_id` を表示」。
 * `/forbidden` はその画面で完結させる（§7.9）。
 *
 * デプロイ計画書 §8.2 の **未登録メール**（`ACCESS_USER_NOT_PROVISIONED`）は、
 * api.ts が `/forbidden?reason=…` で誘導する。email 自体は PII なので運ばず、
 * reason だけをここに使う（画面にもログにもアドレス値を出さない）。
 */

export const metadata: Metadata = {
  title: "操作できません | 経費精算AIエージェント",
};

const EMAIL_NOT_PROVISIONED_REASON = "ACCESS_USER_NOT_PROVISIONED";

export default function ForbiddenPage({
  searchParams,
}: {
  searchParams: {
    reason?: string;
    trace_id?: string;
    subject?: string;
    action?: string;
    from?: string;
  };
}) {
  const traceId = searchParams?.trace_id ?? null;
  const subject = searchParams?.subject ?? "この操作";
  const action = searchParams?.action ?? "試した操作";
  const from = searchParams?.from ?? "/";
  // Access bootstrap の未登録メール導線（§8.2・C4）かどうか
  const emailNotProvisioned = searchParams?.reason === EMAIL_NOT_PROVISIONED_REASON;
  return (
    <main className="min-h-dvh bg-page">
      <div className="page-container py-10">
        <section className="panel max-w-prose" role="alert">
          <p className="text-caption text-ink-muted">403</p>
          {emailNotProvisioned ? (
            <>
              <h1 className="mt-1 text-subhead font-medium text-ink">
                このメールアドレスは登録されていません
              </h1>
              <p className="mt-2 text-body text-ink-secondary">
                Cloudflare Access でサインインしたメールアドレスは、
                このアプリに登録されていません。アカウントは自動では作られません。
                管理者に登録を依頼し、登録できてからページを読み直してください。
              </p>
              <div className="mt-4">
                <Link href="/" className="btn-primary">
                  トップへ戻る
                </Link>
              </div>
            </>
          ) : (
            <>
              <h1 className="mt-1 text-subhead font-medium text-ink">
                操作できません
              </h1>
              {/* §7.6 の规定どおり「誰の・どの操作をどこで試したか」を先に書く */}
              <p className="mt-2 text-body text-ink-secondary">
                {subject}について、{action}を試みましたが、現在のロールでは実行できません。
                同じ部署の自分以外、自分の伝票の承認（職務分掌）、読み取り専用のロールなど、
                実行できない理由が重なっている可能性があります。
              </p>
              {traceId ? (
                <p className="mt-3 text-meta text-ink-muted">
                  trace_id <span className="mono">{traceId}</span>
                </p>
              ) : null}
              <div className="mt-4 flex flex-wrap gap-1">
                <Link href={from} className="btn-primary">
                  元の一覧に戻る
                </Link>
                <Link href="/audit" className="btn-secondary">
                  監査ログ・KPI
                </Link>
              </div>
            </>
          )}
        </section>
      </div>
    </main>
  );
}
