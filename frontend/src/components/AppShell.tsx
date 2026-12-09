"use client";

/**
 * アプリ共通の shell（設計書 §7.0 / §7.1 / §7.6 / §7.7 の `AppShell`）。
 *
 * - サイドナビ 240〜280px（トークンの `layout.sidebarWidth` = 256px）
 * - 未ログインなら `/login` へ寄る（§7.2・§7.9）
 * - デモ稼働の表示は常時（§7.2・§7.3「モック OCR / llm_mode の表示は常時」。§7.4 の「デモと実結果を混在させない」のため）
 * - 画面の装飾はしない（chrome は静かに。密度のあるのは §7.5 の伝票詳細＝Momets）
 *
 * 状態の取得は `useShellSession` に集約し、各画面は `useShell()` で受け取る
 * （画面ごとに同じ fetch を作らせない）。
 */

import {
  BarChart3,
  ClipboardList,
  FileText,
  LayoutDashboard,
  ShieldCheck,
} from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";

import { DemoModeBanner } from "./DemoModeBanner";
import { SideNav, type NavItem } from "./SideNav";
import { StateLoading } from "./StateLoading";
import { StateError } from "./StateError";
import { clearCsrfToken, getCsrfToken } from "../lib/api";
import type { AuthConfig } from "../lib/types";

/** `GET /auth/me` の応答（§6.0(e)。画面が必要になる語だけを受け取る）。 */
export type SessionUser = {
  user_code: string;
  display_name: string;
  department: string;
  role_code: "APPLICANT" | "ACCOUNTING" | "ADMIN" | "AUDITOR";
};

export type Session = {
  user: SessionUser;
  permissions: Record<string, boolean>;
};

type ShellState = {
  session: Session | null;
  loading: boolean;
  error: string | null;
  traceId: string | null;
  reload: () => void;
  logout: () => void;
};

const SHELL_CONTEXT = createContext<ShellState | null>(null);

const JSON_HEADERS = { Accept: "application/json" } as const;

type MaybeErrorBody = {
  error?: { message?: string; trace_id?: string };
};

/** §6.0(b) のエラー本文を読める形に寄せる（文字化け・空本文でも落とさない）。 */
function readError(body: unknown): { message: string; traceId: string | null } {
  const fallback = {
    message: "画面を読み込めませんでした。時間をおいて再試行してください。",
    traceId: null,
  };
  if (typeof body !== "string" || body.length === 0) return fallback;
  let parsed: MaybeErrorBody;
  try {
    parsed = JSON.parse(body) as MaybeErrorBody;
  } catch {
    return fallback;
  }
  return {
    message: parsed?.error?.message ?? fallback.message,
    traceId: parsed?.error?.trace_id ?? null,
  };
}

async function fetchSession(signal: AbortSignal): Promise<Session> {
  const response = await fetch("/api/v1/auth/me", {
    method: "GET",
    credentials: "include",
    headers: JSON_HEADERS,
    signal,
  });
  const text = await response.text();
  if (response.status === 401) {
    throw new UnauthorizedError();
  }
  if (!response.ok) {
    const detail = readError(text);
    throw new ShellRequestError(detail.message, detail.traceId);
  }
  return JSON.parse(text) as Session;
}

class UnauthorizedError extends Error {}

class ShellRequestError extends Error {
  constructor(
    message: string,
    readonly requestTraceId: string | null,
  ) {
    super(message);
  }
}

/**
 * §8.2 の `GET /auth/config` から Access ログアウト URL だけを取り出す（C3。
 * 値が有るときだけ true（=access デプロイで `ACCESS_APP_ORIGIN` 設定済み）。
 * 失敗・設定無しは null＝ローカル開発は従来どおり /login へ寄せる。
 */
async function readAccessLogoutUrl(): Promise<string | null> {
  try {
    const response = await fetch("/api/v1/auth/config", {
      method: "GET",
      credentials: "include",
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    if (!response.ok) return null;
    const config = (await response.json()) as AuthConfig;
    return config.access_logout_url || null;
  } catch {
    return null;
  }
}

/**
 * shell が使うセッション状態（認証画面だけ `enforce: false` で使う）。
 * 401 のときは `/login` へ寄せ、それ以外は §7.6 のエラー面へ出す。
 */
export function useShellSession(options: { enforce?: boolean } = {}): ShellState {
  const { enforce = true } = options;
  const router = useRouter();
  const pathname = usePathname();
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [traceId, setTraceId] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  const reload = useCallback(() => {
    setLoading(true);
    setError(null);
    setAttempt((current) => current + 1);
  }, []);

  /**
   * ログアウト（C3・§8.4）: CSRF 二重送信付きでアプリセッションを失効させ、
   * access デプロイ（`/auth/config` に Access ログアウト URL がある）ときだけ
   * そこへ全ページ遷移する。local は従来どおり `/login` のまま。
   * 失敗時も従来どおり /login へ寄せる（サーバー側だけ残る可能性はセッション失効で無効）。
   */
  const logout = useCallback(() => {
    void (async () => {
      let accessLogoutUrl: string | null = null;
      try {
        const csrfToken = await getCsrfToken();
        const response = await fetch("/api/v1/auth/logout", {
          method: "POST",
          credentials: "include",
          cache: "no-store",
          headers: { ...JSON_HEADERS, "X-CSRF-Token": csrfToken },
        });
        if (response.ok) {
          accessLogoutUrl = await readAccessLogoutUrl();
        }
      } catch {
        // 失敗（CSRF 取得不可・セッション失効含む）は握って /login へ寄せる（従来動作）
      }
      clearCsrfToken();
      if (accessLogoutUrl) {
        window.location.assign(accessLogoutUrl);
        return;
      }
      router.replace("/login");
    })();
  }, [router]);

  useEffect(() => {
    const controller = new AbortController();

    async function load(): Promise<void> {
      try {
        const nextSession = await fetchSession(controller.signal);
        setSession(nextSession);
        setLoading(false);
      } catch (requestError) {
        if (controller.signal.aborted) return;
        if (requestError instanceof UnauthorizedError) {
          setSession(null);
          setLoading(false);
          if (enforce) {
            router.replace(`/login?next=${encodeURIComponent(pathname ?? "/")}`);
          }
          return;
        }
        setError(
          requestError instanceof ShellRequestError
            ? requestError.message
            : "接続できませんでした。時間をおいて再試行してください。",
        );
        setTraceId(
          requestError instanceof ShellRequestError
            ? requestError.requestTraceId
            : null,
        );
        setLoading(false);
      }
    }

    void load();
    return () => controller.abort();
  }, [attempt, enforce, pathname, router]);

  return { session, loading, error, traceId, reload, logout };
}

/** §6.10 の権限マトリクスに沿ったナビ（ロールが持たない導線を出さない）。 */
function navItemsFor(session: Session | null): NavItem[] {
  const role = session?.user.role_code;
  const items: NavItem[] = [
    { href: "/", label: "ダッシュボード", icon: LayoutDashboard },
  ];
  if (role === "APPLICANT" || role === "ACCOUNTING" || role === "ADMIN") {
    items.push({ href: "/apply", label: "経費精算の申請", icon: FileText });
    items.push({
      href: "/claims",
      label: role === "APPLICANT" ? "自分の伝票" : "全ての伝票",
      icon: ClipboardList,
    });
  }
  if (role === "AUDITOR") {
    items.push({ href: "/claims", label: "全ての伝票", icon: ClipboardList });
  }
  if (role === "ACCOUNTING" || role === "ADMIN") {
    items.push({ href: "/review", label: "レビュー", icon: ShieldCheck });
  }
  items.push({ href: "/audit", label: "監査ログ・KPI", icon: BarChart3 });
  return items;
}

export function AppShell({ children }: { children: ReactNode }) {
  const { session, loading, error, traceId, reload, logout } = useShellSession();

  return (
    <SHELL_CONTEXT.Provider
      value={{ session, loading, error, traceId, reload, logout }}
    >
      <div className="flex min-h-dvh bg-page">
        <aside
          data-print-hide
          className="sticky top-0 hidden h-dvh shrink-0 border-r border-hairline bg-surface lg:block"
        >
          <SideNav items={navItemsFor(session)} onLogout={logout} />
        </aside>
        <div className="flex min-w-0 flex-1 flex-col">
          <div data-print-hide>
            <DemoModeBanner />
          </div>
          <main className="min-w-0 flex-1 px-6 py-8">
            {loading ? (
              <StateLoading rows={4} message="画面を読み込んでいます" />
            ) : error ? (
              <StateError message={error} traceId={traceId} onRetry={reload} />
            ) : (
              children
            )}
          </main>
        </div>
      </div>
    </SHELL_CONTEXT.Provider>
  );
}

/** shell の状態を読む（各画面はここでセッションを受け取る）。 */
export function useShell(): ShellState {
  const context = useContext(SHELL_CONTEXT);
  if (context === null) {
    throw new Error("useShell は AppShell の内側でのみ使えます");
  }
  return context;
}
