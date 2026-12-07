"use client";

/**
 * サイドナビ（設計書 §7.0「ナビ行 32〜36 + 間隔 2〜4」「セクションラベルは上 24 / 下 8」。§7.7 `SideNav`）。
 *
 * - 幅はトークンの `layout.sidebarWidth`（256px）だけを使う
 * - 選択行は surface step + hairline（§7.0。グラデ・グローなし）
 * - フォーカスは 2px リング（§7.6。`globals.css` の `:focus-visible` に従う）
 * - ロール別に出す（§6.10。持っていない導線を出さない）
 */

import Link from "next/link";
import { usePathname } from "next/navigation";
import { LogOut, type LucideIcon } from "lucide-react";

import { tokens } from "@/lib/design-tokens";
import { useShell } from "./AppShell";

export type NavItem = {
  href: string;
  label: string;
  icon: LucideIcon;
};

type SideNavProps = {
  items: readonly NavItem[];
  onLogout: () => void;
};

export function SideNav({ items, onLogout }: SideNavProps) {
  const pathname = usePathname();
  const { session } = useShell();
  const user = session?.user ?? null;

  return (
    <nav
      aria-label="メインナビ"
      style={{ width: tokens.layout.sidebarWidth }}
      className="flex h-full flex-col bg-surface"
    >
      <div className="px-4 py-4">
        <Link
          href="/"
          className="flex h-9 items-center gap-1 rounded-control text-wordmark font-medium text-ink"
        >
          <span
            aria-hidden="true"
            className="inline-block h-4 w-icon-box rounded-tag bg-accent"
          />
          経費精算AIエージェント
        </Link>
      </div>

      <ul className="flex flex-1 flex-col gap-1 px-4">
        {items.map((item) => {
          const active = isActive(pathname, item.href);
          const Icon = item.icon;
          return (
            <li key={item.href}>
              <Link
                href={item.href}
                aria-current={active ? "page" : undefined}
                className={
                  active
                    ? "flex h-row-compact items-center gap-1 rounded-control bg-surface-selected px-2 font-medium text-accent"
                    : "flex h-row-compact items-center gap-1 rounded-control px-2 text-nav text-ink-secondary hover:bg-surface-raised hover:text-ink"
                }
              >
                <Icon
                  aria-hidden="true"
                  className="shrink-0"
                  size={tokens.icon.sizeDefault}
                  strokeWidth={tokens.icon.strokeWidth}
                />
                <span className="truncate">{item.label}</span>
              </Link>
            </li>
          );
        })}
      </ul>

      <div className="border-t border-hairline px-4 py-4">
        {user ? (
          <div className="mb-2">
            <p className="text-body font-medium text-ink">{user.display_name}</p>
            <p className="text-meta text-ink-muted">
              {roleLabel(user.role_code)}・{user.department}
            </p>
            <p className="text-meta text-ink-muted">社員番号 {user.user_code}</p>
          </div>
        ) : null}
        <button type="button" className="btn-quiet w-full" onClick={onLogout}>
          <LogOut
            aria-hidden="true"
            size={tokens.icon.sizeSmall}
            strokeWidth={tokens.icon.strokeWidth}
          />
          ログアウト
        </button>
      </div>
    </nav>
  );
}

/** 先頭のリンクは `"/"` だけ一致させ、他は prefix で見る（§7.1 の見易さ）。 */
function isActive(pathname: string | null, href: string): boolean {
  if (!pathname) return false;
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

const ROLE_LABEL: Record<string, string> = {
  APPLICANT: "申請者",
  ACCOUNTING: "経理",
  ADMIN: "管理者",
  AUDITOR: "監査役",
};

export function roleLabel(roleCode: string | undefined): string {
  if (!roleCode) return "未ログイン";
  return ROLE_LABEL[roleCode] ?? roleCode;
}
