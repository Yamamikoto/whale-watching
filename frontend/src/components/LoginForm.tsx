"use client";

/**
 * ログインフォーム（設計書 §7.9「入力は ID とパスワードの 2 つだけ。**主動作は 1 つ**（ログイン）。
 * エラーはフォーム上部に 1 行で出し、`code` は表示せず日本語の理由のみ。ロック中は残り時間を出す（§5.8）」。
 * §7.7 の `LoginForm`）。
 *
 * - 401 の本文はユーザー列挙を隠すため同じ文言です（§8.2 A1-02）
 * - 429（`LOGIN_LOCKed`）は `Retry-After` の秒数をそのまま countdown に使う
 * - パスワード・トークンなどの秘密値は画面にもログにも出さない（AGENTS のセキュリティ規定）
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { formatCountdown } from "@/lib/format";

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

export function LoginForm({ nextPath }: { nextPath: string }) {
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

/** 遷移先は自ドメイン内だけが安全（外部へ飛ばさない。§7.9 の「戻り導線」） */
function safeNext(nextPath: string): string {
  if (!nextPath || !nextPath.startsWith("/")) return "/";
  return nextPath;
}
