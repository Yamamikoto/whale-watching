"use client";

/**
 * ログイン入口（デプロイ計画書 §9 C4・§8.2 の `auth_mode` 分岐）。
 * 設計書 §7.9「入力は ID とパスワードの 2 つだけ。**主動作は 1 つ**（ログイン）。
 * エラーはフォーム上部に 1 行で出し、`code` は表示せず日本語の理由のみ。ロック中は残り時間を出す（§5.8）」。
 * §7.7 の `LoginForm`。
 *
 * - local → 従来どおりのパスワードフォーム（挙動は C4 でも不変）
 * - access → OTP 済み前提の続行画面（`AccessContinuePanel`。主動作は「続行」1 つ）
 *
 * - 401 の本文はユーザー列挙を隠すため同じ文言です（§8.2 A1-02）
 * - 429（`LOGIN_LOCKed`）は `Retry-After` の秒数をそのまま countdown に使う
 * - パスワード・トークンなどの秘密値は画面にもログにも出さない（AGENTS のセキュリティ規定）
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { bootstrapAccessSession, getAuthConfig } from "@/lib/api";
import { formatCountdown } from "@/lib/format";
import type { AuthConfig } from "@/lib/types";

const JSON_HEADERS = {
  "Content-Type": "application/json",
  Accept: "application/json",
} as const;

type LoginError = {
  message: string;
  /** §6.0(b) の `code`。§7.9 の规定では画面に出さないため、状態としてだけ持つ */
  code: string | null;
  /** §5.8 の `Retry-After`（秒）。ロック中の残り時間を出す */
  retryAfter: number | null;
  traceId: string | null;
};

type LoginResult = {
  ok: boolean;
  error: LoginError | null;
};

/**
 * ログイン画面のエントリポイント（§9 C4）。`GET /auth/config`（api.ts 共有）で
 * モードが決まるまで、どちらのフォームも出さない（既知のモードだけ描画する）。
 */
export function LoginForm({ nextPath }: { nextPath: string }) {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [configError, setConfigError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getAuthConfig()
      .then((loaded) => {
        if (!cancelled) setConfig(loaded);
      })
      .catch(() => {
        if (!cancelled) {
          setConfigError("認証設定を読み込めませんでした。ページを開き直してください。");
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // §7.6 どおりローディングとエラーを区別する。auth_mode 判別前はフォームを出さない
  if (configError) {
    return (
      <div className="panel-raised w-full max-w-md">
        <h1 className="text-subhead font-medium text-ink">ログイン</h1>
        <p className="mt-2 text-caption text-danger">{configError}</p>
        <div className="mt-4">
          <button
            type="button"
            className="btn-primary"
            onClick={() => window.location.reload()}
          >
            やり直す
          </button>
        </div>
      </div>
    );
  }
  if (!config) {
    return (
      <div className="panel-raised w-full max-w-md" aria-busy="true">
        <h1 className="text-subhead font-medium text-ink">ログイン</h1>
        <p className="mt-2 text-caption text-ink-muted">認証設定を読んでいます</p>
      </div>
    );
  }
  if (config.auth_mode === "access") {
    return <AccessContinuePanel nextPath={nextPath} />;
  }
  return <LocalLoginForm nextPath={nextPath} />;
}

/**
 * Access の OTP を通過済みの続行画面（§8.2 手順 2〜3・§9 C4）。
 * アプリセッション（§8.3 の 30 分スライド / 12 時間絶対）は「続行」で
 * `POST /auth/access` を呼んで発行する。未登録メール（403）は api.ts 側が
 * `/forbidden` へ誘導するため、この画面はそのまま表示されない。
 */
function AccessContinuePanel({ nextPath }: { nextPath: string }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const handleContinue = async (): Promise<void> => {
    setBusy(true);
    setMessage(null);
    const result = await bootstrapAccessSession();
    setBusy(false);
    if (result.ok) {
      window.location.assign(safeNext(nextPath));
      return;
    }
    // 誘導済み（/forbidden へ迁移中）も含む。誘導されない失敗のみ server の
    // 日本語メッセージをそのまま出す（§7.9「理由のみ」。code は表示しない）
    setMessage(result.error.message);
  };

  return (
    <div className="panel-raised w-full max-w-md">
      <h1 className="text-subhead font-medium text-ink">続行</h1>
      <p className="mt-2 max-w-prose text-body text-ink-secondary">
        Cloudflare Access でのサインインは完了しています。続行すると、
        このアプリのセッションを作成して元の画面に戻ります。
      </p>
      {/* §7.9「エラーはフォーム上部に 1 行」。`code` は表示しない */}
      <div aria-live="polite" role="status">
        {message ? (
          <p className="mt-2 text-caption text-danger">{message}</p>
        ) : null}
      </div>
      <div className="mt-4">
        {/* 主動作は 1 つだけ（§7.9） */}
        <button
          type="button"
          className="btn-primary"
          disabled={busy}
          onClick={() => {
            void handleContinue();
          }}
        >
          {busy ? "続行しています" : "続行"}
        </button>
      </div>
    </div>
  );
}

/** ローカル開発（`AUTH_MODE=local`）のパスワードログイン（C4 でも挙動不変）。 */
function LocalLoginForm({ nextPath }: { nextPath: string }) {
  const [userCode, setUserCode] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<LoginError | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [lockSeconds, setLockSeconds] = useState<number | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const clearLockCountdown = useCallback(() => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const startLockCountdown = useCallback(
    (seconds: number) => {
      clearLockCountdown();
      setLockSeconds(seconds);
      timerRef.current = setInterval(() => {
        setLockSeconds((current) => {
          if (current === null) return null;
          if (current <= 1) {
            clearLockCountdown();
            return null;
          }
          return current - 1;
        });
      }, 1000);
    },
    [clearLockCountdown],
  );

  useEffect(() => clearLockCountdown, [clearLockCountdown]);

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    const result = await submitLogin({ userCode, password });
    setSubmitting(false);
    if (result.ok) {
      window.location.assign(safeNext(nextPath));
      return;
    }
    setError(result.error);
    if (result.error?.code === "LOGIN_LOCKED" && result.error.retryAfter) {
      startLockCountdown(result.error.retryAfter);
    }
  };

  const locked = lockSeconds !== null;

  return (
    <form
      className="panel-raised w-full max-w-md"
      onSubmit={(event) => {
        void handleSubmit(event);
      }}
      aria-busy={submitting}
    >
      <h1 className="text-subhead font-medium text-ink">ログイン</h1>

      {/* §7.9「エラーはフォーム上部に 1 行で出す」。`code` は表示しない。 */}
      <div aria-live="polite" role="status">
        {error ? (
          <p className="mt-2 text-caption text-danger">
            {lockSeconds !== null && error.code === "LOGIN_LOCKED"
              ? `${error.message} ${formatCountdown(lockSeconds)}`
              : error.message}
          </p>
        ) : null}
      </div>

      <div className="mt-4 flex flex-col gap-3">
        <div>
          <label className="field-label" htmlFor="login-user-code">
            社員番号
          </label>
          <input
            id="login-user-code"
            name="user_code"
            className="field-input"
            autoComplete="username"
            value={userCode}
            onChange={(event) => setUserCode(event.target.value)}
            required
            maxLength={32}
          />
        </div>
        <div>
          <label className="field-label" htmlFor="login-password">
            パスワード
          </label>
          <input
            id="login-password"
            name="password"
            type="password"
            className="field-input"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
            maxLength={256}
          />
        </div>
      </div>

      <div className="mt-4 flex items-center gap-1">
        {/* 主動作は 1 つだけ（§7.9）。ロック中は押せないが、理由文は上に出す */}
        <button type="submit" className="btn-primary" disabled={submitting || locked}>
          {submitting ? "ログインしています" : "ログイン"}
        </button>
        {locked ? (
          <span className="text-caption text-ink-muted">
            {formatCountdown(lockSeconds)}
          </span>
        ) : null}
      </div>
    </form>
  );
}

/** `POST /api/v1/auth/login`（本文は §5.8 の 2 語だけ。レスポンスの秘密値は触らない）。 */
async function submitLogin(input: {
  userCode: string;
  password: string;
}): Promise<LoginResult> {
  try {
    const response = await fetch("/api/v1/auth/login", {
      method: "POST",
      credentials: "include",
      headers: JSON_HEADERS,
      body: JSON.stringify({ user_code: input.userCode, password: input.password }),
    });
    const text = await response.text();
    if (response.ok) {
      return { ok: true, error: null };
    }
    let parsed: { error?: { code?: string; message?: string; trace_id?: string } };
    try {
      parsed = JSON.parse(text) as {
        error?: { code?: string; message?: string; trace_id?: string };
      };
    } catch {
      parsed = {};
    }
    const retryAfterHeader = response.headers.get("Retry-After");
    const retryAfter = retryAfterHeader ? Number(retryAfterHeader) : null;
    return {
      ok: false,
      error: {
        // §7.9: 日本語の理由のみ（サーバの message を使う）
        message:
          parsed?.error?.message ??
          "IDまたはパスワードが正しくありません。",
        code: parsed?.error?.code ?? null,
        retryAfter: Number.isFinite(retryAfter) ? retryAfter : null,
        traceId: parsed?.error?.trace_id ?? null,
      },
    };
  } catch {
    return {
      ok: false,
      error: {
        message: "接続できませんでした。時間をおいてもう一度お試しください。",
        code: null,
        retryAfter: null,
        traceId: null,
      },
    };
  }
}

/**
 * 遷移先は同一オリジンだけを通す（§7.9 の「戻り導線」。C4-F1 対応: `?next=` に
 * `//host` や `/\host` のようなプロトコル相対を渡すと外部ホストへ飛んでしまうため、
 * 同一オリジンの相対パスだけを受け取る）。
 */
function safeNext(nextPath: string): string {
  if (!nextPath.startsWith("/") || nextPath.startsWith("//") || nextPath.startsWith("/\\")) {
    return "/";
  }
  return nextPath;
}
