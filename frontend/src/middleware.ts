/**
 * nonce 付き CSP（デプロイ計画書 §8.5・C4）。Next.js 14 App Router の公式パターン。
 *
 * 方針（§8.5 の指定どおり。足し引きしない）:
 * - `script-src 'self' 'nonce-…' 'strict-dynamic'` — Next.js はこの nonce を
 *   自分のインラインスクリプトへ自動的に付ける（v13.4.20 以降。本構成は 14.2.35）
 * - `style-src 'self' 'unsafe-inline'` / `img-src 'self' data: blob:` /
 *   `connect-src 'self'` / `frame-ancestors 'none'`
 * - nonce を付けるには dynamic レンダリングが必須（公式 docs の注記）で、
 *   ルート layout に `export const dynamic = "force-dynamic"` を入れてある。
 *   これが無いとビルド時プリレンド HTML に nonce が当たらず CSP 違反になる。
 * - matcher は静的ファイル・API（rewrite 先＝バックエンドに CSP は不要）・prefetch を
 *   除外する（公式 docs の推奨どおり）。
 *
 * nonce はリクエストごとに生成する。Edge 実行系の `btoa` を使う（`Buffer` は Edge で
 * 使えないため公式例の代替）。
 */

import { NextResponse, type NextRequest } from "next/server";

const CSP_DIRECTIVES = [
  "script-src 'self' 'nonce-NONCE_PLACEHOLDER' 'strict-dynamic'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "connect-src 'self'",
  "frame-ancestors 'none'",
] as const;

export function middleware(request: NextRequest) {
  const nonce = btoa(crypto.randomUUID());
  const cspHeader = CSP_DIRECTIVES.map((directive) =>
    directive.replace("NONCE_PLACEHOLDER", nonce),
  ).join("; ");

  // サーバーレンダリング側にも CSP を届かせ、Next.js のスクリプトへ nonce を当てさせる。
  // ブラウザへの強制はレスポンスヘッダ（同じ値をそのまま設定）
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("Content-Security-Policy", cspHeader);

  const response = NextResponse.next({
    request: { headers: requestHeaders },
  });
  response.headers.set("Content-Security-Policy", cspHeader);
  return response;
}

export const config = {
  matcher: [
    {
      // API route・静的ファイル・favicon を除外（Next.js 公式 docs の推奨）
      source: "/((?!api|_next/static|_next/image|favicon.ico).*)",
      missing: [
        { type: "header", key: "next-router-prefetch" },
        { type: "header", key: "purpose", value: "prefetch" },
      ],
    },
  ],
};
