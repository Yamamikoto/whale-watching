/**
 * Next.js 設定（設計書 §2.4 / §6.1 / デプロイ計画書 §9 C4）。
 *
 * §6.1 の規定どおり **同一オリジンにリバースプロキシする**（:3000 が :8000 の `/api/v1/*` を転送する）。
 * これによりブラウザ側のリクエストは常に `/api/v1/...` だけで済み、C_origins の設定も
 * クッキーの `SameSite` も変えない（§6.1 の「直接結ぶ場合のみ allow_origins」を使わない）。
 * 転送先は `API_INTERNAL_ORIGIN` で変えられる（既定は §2.4 の開発起動と同じ 127.0.0.1:8000）。
 * 開発時の rewrite は維持する（Cloudflare Containers では同一オリジンのリバースを
 * Worker が担う。C4 の受入は `output: "standalone"` 化のみで、開発導線は変えない）。
 */

const API_INTERNAL_ORIGIN = process.env.API_INTERNAL_ORIGIN ?? "http://127.0.0.1:8000";

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // §9 C4（デプロイ計画書）: Cloudflare Containers で使うスタンドアラン出力。
  // `.next/standalone` の server.js だけで起動できる形にし、node_modules の同梱を辿る。
  // （開発・`next start` 時の挙動は変えない。CSP は src/middleware.ts・§8.5）
  output: "standalone",
  // 開発時に 127.0.0.1 で開いても /_next/* が cross-origin 扱いにならないようにする
  // （未設定だと警告、設定すると許可外のオリジンは 403 になる）。
  allowedDevOrigins: ["127.0.0.1"],
  async rewrites() {
    return [
      {
        source: "/api/v1/:path*",
        destination: `${API_INTERNAL_ORIGIN}/api/v1/:path*`,
      },
    ];
  },
};

export default nextConfig;
