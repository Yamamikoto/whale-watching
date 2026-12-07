import type { Metadata, Viewport } from "next";

import { tokens } from "@/lib/design-tokens";
import "./globals.css";

/**
 * 最上位レイアウト（設計書 §7.6「全 UI 文言は日本語」。§2.4 の開発起動と同じ port 3000 で動く前提）。
 *
 * here で AppShell を直接には挟まない: `/login` は装飾なし（§7.9）、403 / 404 / 5xx も chrome を持たない
 * （§7.6「それぞれ専用ページ」）。各画面が自分の必要な shell を選ぶ（§7.7）。
 */
export const metadata: Metadata = {
  title: "経費精算AIエージェント",
  description:
    "領収書の添付から承認までを、証跡を残しながら 1 画面で完結させる、経理と申請者のための社内ツール（設計書 §7.1）。",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  // 色値はここに書かない（§7.0「色は design-tokens に集約」。design-tokens の面色と同じ値を使う）
  themeColor: tokens.graphite.card,
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="ja">
      <body className="min-h-dvh bg-page font-sans text-ink antialiased">
        {children}
      </body>
    </html>
  );
}
