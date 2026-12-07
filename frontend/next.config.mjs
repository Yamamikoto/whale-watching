/**
 * Next.js 設定（設計書 §2.4 / §6.1）。
 *
 * §6.1 の規定どおり **同一オリジンにリバースプロキシする**（:3000 が :8000 の `/api/v1/*` を転送する）。
 * これによりブラウザ側のリクエストは常に `/api/v1/...` だけで済み、C_origins の設定も
 * クッキーの `SameSite` も変えない（§6.1 の「直接結ぶ場合のみ allow_origins」を使わない）。
 * 転送先は `API_INTERNAL_ORIGIN` で変えられる（既定は §2.4 の開発起動と同じ 127.0.0.1:8000）。
 */

const API_INTERNAL_ORIGIN = process.env.API_INTERNAL_ORIGIN ?? "http://127.0.0.1:8000";

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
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
