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
 * （画面ごとに同じ fetch を作らない）。セッション読み取り・logout は `src/lib/api.ts`
 * 経由（C4）。api.ts が `X-Requested-With`（§8.1）と 401 時の自動 bootstrap 1 回
 * 再試行（§8.3）と 403 `CSRF_TOKEN_INVALID` の再取得→1 回再試行（C3-F1 の
 * 対応＝ここではなく apiRequest 側で全経路に付与される）を持つ。
 * それでも 401 のときだけ未ログインとして `/login` へ寄る。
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
import {
  apiResult,
  clearCsrfToken,
  ensureApiError,
  getAuthConfig,
  getJson,
} from "../lib/api";

/** §6.0(e) の `GET /auth/me` が返すセッション（画面が必要になる語だけ受け取る）。 */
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

/**
 * shell が使うセッション状態（認証画面だけ `enforce: false` で使う）。
 * api.ts 経由の読み取りで、401 は access モードの bootstrap 再試行後も未解決の
 * ときだけ `/login` へ寄せ、それ以外は §7.6 のエラー面へ出す（local は従来どおり）。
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
   * ログアウト（C3・§8.4＋C4・C3-F1）: api.ts 共通経路の CSRF 二重送信で送る。
   * 403 `CSRF_TOKEN_INVALID` の再取得→1 回再試行は apiRequest に集約済みで、
   * ここでは持たない（`/audit` ページ側の CSRF も同じ api.ts の共有トークンを使う）。
   * access デプロイ（`/auth/config` に Access ログアウト URL がある）ときだけ
   * そこへ全ページ遷移する。local は従来どおり `/login` のまま。
   * 失敗時も従来どおり /login へ寄せる（サーバー側だけ残る可能性はセッション失効で無効）。
   */
  const logout = useCallback(() => {
    void (async () => {
      let accessLogoutUrl: string | null = null;
      const result = await apiResult("/auth/logout", { method: "POST" });
      if (result.ok) {
        const config = await getAuthConfig().catch(() => null);
        accessLogoutUrl = config?.access_logout_url ?? null;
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
        const nextSession = await getJson<Session>("/auth/me", controller.signal);
        setSession(nextSession);
        setLoading(false);
      } catch (requestError) {
        if (controller.signal.aborted) return;
        const apiError = ensureApiError(requestError);
        if (apiError.status === 401) {
          setSession(null);
          setLoading(false);
          if (enforce) {
            router.replace(`/login?next=${encodeURIComponent(pathname ?? "/")}`);
          }
          return;
        }
        setError(apiError.message);
        setTraceId(apiError.traceId);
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
