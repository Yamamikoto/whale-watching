"use client";

/**
 * ロール別ダッシュボード（設計書 §7.1・§7.2「未ログイン時は /login へ」。§7.4 への導線）。
 *
 * 数値は §8.3 の検証済み値だけを `/audit` に載せる（§7.0「検証できない主張を書かない」）。
 * ここでは API が返す語（自分・ロール・部署）だけを使い、件数など取れない値は書かない。
 */

import Link from "next/link";
import { BarChart3, FileText, ShieldCheck } from "lucide-react";

import { AppShell, useShell } from "@/components/AppShell";
import { roleLabel } from "@/components/SideNav";
import { StateEmpty } from "@/components/StateEmpty";
import { tokens } from "@/lib/design-tokens";

const ROLE_GUIDE: Record<string, { title: string; body: string }> = {
  APPLICANT: {
    title: "申請者としての案内",
    body: "申請を作る → AI 事前チェックで不備を確認 → 提出、の順に進みます。提出後は AI が判定し、要確認の分だけ経理へ回ります。",
  },
  ACCOUNTING: {
    title: "経理としての案内",
    body: "自分の申請は承認できません（職務分掌）。要確認・要精査の伝票から順に確認し、承認・人手差戻し・却下を選びます。",
  },
  ADMIN: {
    title: "管理者としての案内",
    body: "閾値と期限の設定を変更できます（変更は管理者のみ）。KPI は閾値の現在値と一緒に /audit で確認します。",
  },
  AUDITOR: {
    title: "監査役としての案内",
    body: "読み取り専用です。KPI・監査ログ・改ざん検証を /audit で確認できます（承認操作は行いません）。",
  },
} as const;

export default function DashboardPage() {
  return (
    <AppShell>
      <DashboardContent />
    </AppShell>
  );
}

function DashboardContent() {
  const { session } = useShell();
  const user = session?.user ?? null;
  if (!user) {
    return (
      <StateEmpty
        title="セッションが見つかりません"
        reason="ログインし直すと、自分の伝票と承認待ちの一覧に戻れます。"
        action={
          <Link href="/login" className="btn-primary">
            ログインする
          </Link>
        }
      />
    );
  }

  const guide = ROLE_GUIDE[user.role_code] ?? {
    title: "案内",
    body: "この画面では操作できる導線だけを並べています。",
  };
  const role = user.role_code;

  return (
    <div className="page-container">
      <header>
        <h1 className="page-title">{`${user.display_name} さんのダッシュボード`}</h1>
        <p className="mt-1 text-caption text-ink-secondary">
          ロール {roleLabel(role)} / 部署 {user.department} / 社員番号 {user.user_code}
        </p>
      </header>

      <section className="mt-6">
        <h2 className="text-body font-medium text-ink">{guide.title}</h2>
        <p className="mt-1 max-w-prose text-body text-ink-secondary">
          {guide.body}
        </p>
      </section>

      <nav aria-label="よく使う操作" className="mt-6 grid gap-3 md:grid-cols-3">
        {role === "APPLICANT" || role === "ACCOUNTING" || role === "ADMIN" ? (
          <ShellLink href="/apply" icon={<FileText size={tokens.icon.sizeDefault} strokeWidth={tokens.icon.strokeWidth} />} title="経費精算の申請" body="領収書を添えて、使途・金額・日付を入力します。" />
        ) : null}
        {role === "ACCOUNTING" || role === "ADMIN" ? (
          <ShellLink href="/review" icon={<ShieldCheck size={tokens.icon.sizeDefault} strokeWidth={tokens.icon.strokeWidth} />} title="レビュー" body="要確認と要精査の伝票を確認します。" />
        ) : null}
        <ShellLink href="/audit" icon={<BarChart3 size={tokens.icon.sizeDefault} strokeWidth={tokens.icon.strokeWidth} />} title="監査ログ・KPI" body="KPI・判定内訳・閾値・改ざん検証を確認します。" />
      </nav>
    </div>
  );
}

/** 導線カード（§7.0「バッジにしない」。色は主動作のアクセントだけに留める）。 */
function ShellLink({
  href,
  icon,
  title,
  body,
}: {
  href: string;
  icon: React.ReactNode;
  title: string;
  body: string;
}) {
  return (
    <Link
      href={href}
      className="panel flex items-start gap-1 hover:border-hairline-strong"
    >
      <span className="mt-1 text-ink-secondary">{icon}</span>
      <span>
        <span className="block text-body font-medium text-ink">{title}</span>
        <span className="mt-1 block text-caption text-ink-secondary">{body}</span>
      </span>
    </Link>
  );
}
