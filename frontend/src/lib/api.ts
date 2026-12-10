/**
 * API ラッパ（設計書 §6.0 / §6.1）。
 *
 * - ブラウザからは常に `/api/v1/...` だけを呼ぶ（§6.1 の同一オリジン・リバースプロキシ）。
 * - 書き込みは CSRF 二重送信（`GET /auth/csrf-token` の本文を `X-CSRF-Token` に載せる）。
 *   `CSRF_TOKEN_INVALID` の 403 はトークンを 1 度だけ取り直して再試行する。
 * - 全リクエストへ `X-Requested-With: XMLHttpRequest` を付ける（fetch は自動付与されないため、
 *   Cloudflare Access にセッション切れへ 401 で返させる。デプロイ計画書 §8.1）。
 * - 401 は 1 回だけ自動 bootstrap を試み、成功時のみ元のリクエストを 1 回再送する
 *   （§8.3「ユーザー操作は不要」・C4）。auth 系パス（config / access / login）は対象外で
 *   ループとレート消費の無駄を防ぐ。local モードでも試行は走るが /auth/access は 403 で
 *   即座に失敗として扱われ、再試行には進まない。
 * - 403 の未登録メール（`ACCESS_USER_NOT_PROVISIONED`）はアプリ誘導で `/forbidden` へ寄る
 *   （§8.2。email は PII なので URL に載せない）。
 * - 冪等キー（`Idempotency-Key`）は呼び出し側が発行して渡す（§6.0(a）。同じ操作の再送で
 *   初回本文が 200 で返る）。
 * - エラーは §6.0(b) の `{ error: { code, message, trace_id, retryable } }` を読み、
 *   `ApiError` に寄せる。画面は `code` で 409（楽観ロック）・403（職務分掌）を分岐する。
 * - `raw_ocr_text` は応答に含まれないため、ここでも扱わない（ADR-03）。
 */

import type {
  AuthConfig,
  ClaimCreateRequest,
  ClaimDetail,
  ClaimListResponse,
  ClaimResubmitResponse,
  CsrfTokenResponse,
  MeResponse,
  PipelineRunResponse,
  PreCheckRequest,
  PreCheckResponse,
  ReceiptUploadResponse,
  ReviewRequest,
  ReviewResponse,
  SubmitResponse,
} from "./types";

const API_BASE = "/api/v1";

/**
 * 全リクエストの共通ヘッダ。`X-Requested-With` は Cloudflare Access 向け（§8.1）。
 * fetch は XHR と違い自動付与されないため、無いとセッション切れで Access が 302（HTML）を
 * 返してしまう。API 本文は §6.0(b) の JSON 前提なので `Accept` も常に同じ。
 */
const API_REQUEST_HEADERS = {
  Accept: "application/json",
  "X-Requested-With": "XMLHttpRequest",
} as const;

export type ApiErrorInfo = {
  status: number;
  code: string;
  message: string;
  traceId: string | null;
  retryable: boolean;
  details: unknown[];
  retryAfterSeconds: number | null;
};

/** §6.0(b) のエラー本文を、画面が分岐に使える形にしたもの。 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly traceId: string | null;
  readonly retryable: boolean;
  readonly details: unknown[];
  readonly retryAfterSeconds: number | null;

  constructor(info: ApiErrorInfo) {
    super(info.message);
    this.name = "ApiError";
    this.status = info.status;
    this.code = info.code;
    this.traceId = info.traceId;
    this.retryable = info.retryable;
    this.details = info.details;
    this.retryAfterSeconds = info.retryAfterSeconds;
  }
}

export type ApiResult<T> =
  | { ok: true; data: T; status: number }
  | { ok: false; error: ApiError };

type RequestOptions = {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  /** JSON 本文（`FormData` を使うときは指定しない） */
  body?: unknown;
  formData?: FormData;
  signal?: AbortSignal;
  /** 書き込み API は true（既定 true）。GET では false にして余計な往復をしない */
  csrf?: boolean;
  idempotencyKey?: string;
};

let cachedCsrfToken: string | null = null;

/** CSRF トークン（二重送信の本文側）。403 のときは `force` で取り直す。 */
export async function getCsrfToken(force = false): Promise<string> {
  if (cachedCsrfToken && !force) return cachedCsrfToken;
  const response = await fetch(`${API_BASE}/auth/csrf-token`, {
    method: "GET",
    credentials: "include",
    headers: API_REQUEST_HEADERS,
    cache: "no-store",
  });
  const text = await response.text();
  if (!response.ok) {
    throw toApiError(response.status, text, response.headers.get("Retry-After"));
  }
  const body = parseJson<CsrfTokenResponse>(text);
  if (!body?.csrf_token) {
    throw new ApiError({
      status: response.status,
      code: "INVALID_RESPONSE",
      message: "CSRF トークンを取得できませんでした。ログインし直してください。",
      traceId: null,
      retryable: false,
      details: [],
      retryAfterSeconds: null,
    });
  }
  cachedCsrfToken = body.csrf_token;
  return body.csrf_token;
}

/** CSRF トークンのメモリ保持を捨てる（ログアウト・権限変更のあとに使う）。 */
export function clearCsrfToken(): void {
  cachedCsrfToken = null;
}

/* ==========================================================================
 * デプロイ計画書 §8.2 / §8.3（C4）: 認証設定の共有と Access bootstrap
 * ========================================================================== */

let authConfigPromise: Promise<AuthConfig> | null = null;

/**
 * `GET /auth/config`（§8.2 手順 2 の `auth_mode` 判別）。プロミスを 1 度だけ取得して
 * AppShell と LoginForm（続行画面）で共有する。失敗時のみキャッシュを捨てて再試行可。
 */
export function getAuthConfig(): Promise<AuthConfig> {
  if (authConfigPromise) return authConfigPromise;
  authConfigPromise = apiRequest<AuthConfig>("/auth/config", {
    method: "GET",
    csrf: false,
  })
    .then((config) => {
      if (config.auth_mode !== "local" && config.auth_mode !== "access") {
        throw new ApiError({
          status: 200,
          code: "INVALID_RESPONSE",
          message: "認証設定を読み取れませんでした。時間をおいて再試行してください。",
          traceId: null,
          retryable: true,
          details: [],
          retryAfterSeconds: null,
        });
      }
      return config;
    })
    .catch((error: unknown) => {
      authConfigPromise = null;
      throw error;
    });
  return authConfigPromise;
}

export type BootstrapResult = { ok: true } | { ok: false; error: ApiError };

let bootstrapInFlight: Promise<BootstrapResult> | null = null;

/**
 * `POST /auth/access`（アプリセッション切れの自動 bootstrap。§8.3・C4）。
 * 実行中が 1 件のときは待機中 caller とプロミスを共有する（同時 401 で
 * Access 側の 10 回/分/IP 制限 `AUTH_ACCESS_RATE_LIMIT` を消費しすぎないため）。
 * 成功時は応答の CSRF をメモリへ取り込む（次の二重送信の取り直しを 1 往復減らす）。
 * 失敗時の未登録メール 403 は `apiRequest` 側で `/forbidden` へ誘導済み
 * （ここは `{ ok: false }` を返すだけ。画面側は誘導を待つ）。
 */
export function bootstrapAccessSession(): Promise<BootstrapResult> {
  if (!bootstrapInFlight) {
    bootstrapInFlight = runAccessBootstrap().finally(() => {
      bootstrapInFlight = null;
    });
  }
  return bootstrapInFlight;
}

/** bootstrap 応答（`LoginResponse` と同形）の中でフロントが読むのは CSRF だけ。 */
type BootstrapBody = { csrf_token?: string };

async function runAccessBootstrap(): Promise<BootstrapResult> {
  const result = await apiResult<BootstrapBody>("/auth/access", {
    method: "POST",
    csrf: false,
  });
  if (result.ok) {
    const token = result.data?.csrf_token;
    if (typeof token === "string" && token.length > 0) {
      cachedCsrfToken = token;
    } else {
      clearCsrfToken();
    }
    return { ok: true };
  }
  // 403 の誘導は apiRequest 側で処理済み（ここは呼び出し元への結果だけを返す）
  return { ok: false, error: result.error };
}

/** 403 `ACCESS_USER_NOT_PROVISIONED`（§8.2）はアプリ誘導で /forbidden へ寄せる。 */
function noteEmailNotProvisioned(error: ApiError): void {
  if (error.code !== "ACCESS_USER_NOT_PROVISIONED") return;
  if (typeof window === "undefined") return;
  if (window.location.pathname === "/forbidden") return;
  // email は PII なので URL に載せない。reason だけ画面側文言の分岐に使う
  window.location.assign(`/forbidden?reason=ACCESS_USER_NOT_PROVISIONED`);
}

/**
 * 401 bootstrap はセッション経路だけ対象。auth 系（config / access / login）は
 * ループ防止と制限消費抑止のため除外する。
 */
const AUTH_FLOW_PATHS = ["/auth/access", "/auth/config", "/auth/login"];

function isAutoBootstrapTarget(path: string): boolean {
  const relative = path.startsWith("http")
    ? new URL(path).pathname.slice(API_BASE.length)
    : path;
  return !AUTH_FLOW_PATHS.some((prefix) => relative.startsWith(prefix));
}

/** §6.0(a) の冪等キー（作成・提出・レビュー・再提出で必ず渡す）。 */
export function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  // `randomUUID` が無い環境（古いブラウザ）でも一意性を落とさないための代替
  const random = Math.random().toString(16).slice(2);
  return `${Date.now().toString(16)}-${random}-${random}`;
}

/** 1 回のリクエスト。失敗は `ApiError` を throw する（呼び出し側で分岐）。 */
export async function apiRequest<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const method = options.method ?? "GET";
  const useCsrf = options.csrf ?? method !== "GET";
  const url = path.startsWith("http") ? path : `${API_BASE}${path}`;

  const send = async (token: string | null): Promise<Response> => {
    const headers: Record<string, string> = { ...API_REQUEST_HEADERS };
    if (!options.formData) headers["Content-Type"] = "application/json";
    if (token) headers["X-CSRF-Token"] = token;
    if (options.idempotencyKey) {
      headers["Idempotency-Key"] = options.idempotencyKey;
    }
    return fetch(url, {
      method,
      credentials: "include",
      headers,
      cache: "no-store",
      signal: options.signal,
      body: options.formData
        ? options.formData
        : options.body === undefined
          ? undefined
          : JSON.stringify(options.body),
    });
  };

  let token: string | null = null;
  if (useCsrf) token = await getCsrfToken();
  let response = await send(token);

  // CSRF の不一致だけは 1 度だけ取り直して再試行する（§5.8 の二重送信）
  if (response.status === 403 && useCsrf) {
    const firstText = await response.clone().text();
    if (parseJson<{ error?: { code?: string } }>(firstText)?.error?.code === "CSRF_TOKEN_INVALID") {
      clearCsrfToken();
      token = await getCsrfToken(true);
      response = await send(token);
    }
  }

  // 401: auth 系（config / access / login）以外なら自動 bootstrap を 1 回だけ試し、
  // 成功時のみ元のリクエストを 1 回だけ再送する（§8.3・C4。local では 403 で失敗し再試行しない）
  if (response.status === 401 && isAutoBootstrapTarget(path)) {
    const bootstrapped = await bootstrapAccessSession();
    if (bootstrapped.ok) {
      // bootstrap 応答で取り込んだ CSRF（未設定なら取り直し）で再送する
      const retryToken = useCsrf ? await getCsrfToken() : null;
      response = await send(retryToken);
    }
  }

  const text = await response.text();
  if (!response.ok) {
    const error = toApiError(response.status, text, response.headers.get("Retry-After"));
    // 未登録メール（§8.2）は誘導先 `/forbidden` の画面文言に任せる
    noteEmailNotProvisioned(error);
    throw error;
  }
  if (!text) return {} as T;
  return parseJson<T>(text) as T;
}

/** `apiRequest` の結果を `{ ok }` で返す版（画面の `try/catch` を減らす）。 */
export async function apiResult<T>(
  path: string,
  options: RequestOptions = {},
): Promise<ApiResult<T>> {
  try {
    const data = await apiRequest<T>(path, options);
    return { ok: true, data, status: 200 };
  } catch (error) {
    return { ok: false, error: ensureApiError(error) };
  }
}

/* ==========================================================================
 * 画面で使うショートカット
 * ========================================================================== */

export function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  return apiRequest<T>(path, { method: "GET", csrf: false, signal });
}

export function postJson<T>(
  path: string,
  body: unknown,
  options: { idempotencyKey?: string; signal?: AbortSignal } = {},
): Promise<T> {
  return apiRequest<T>(path, {
    method: "POST",
    body,
    idempotencyKey: options.idempotencyKey,
    signal: options.signal,
  });
}

export function putJson<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  return apiRequest<T>(path, { method: "PUT", body, signal });
}

/** `GET /auth/me`（AppShell と同じ形。画面内の単発取得用）。 */
export function fetchMe(signal?: AbortSignal): Promise<MeResponse> {
  return getJson<MeResponse>("/auth/me", signal);
}

/** `POST /receipts`（Multipart。CSRF ヘッダ付き。`purpose_hint` は任意）。 */
export function uploadReceipt(
  file: File,
  options: { purposeHint?: string; signal?: AbortSignal } = {},
): Promise<ReceiptUploadResponse> {
  const form = new FormData();
  form.append("file", file);
  if (options.purposeHint) form.append("purpose_hint", options.purposeHint);
  return apiRequest<ReceiptUploadResponse>("/receipts", {
    method: "POST",
    formData: form,
    signal: options.signal,
  });
}

/** `DELETE /receipts/{id}`（提出前の原本の取り消し。所有者・未使用のみ）。 */
export function deleteReceipt(receiptId: number): Promise<void> {
  return apiRequest<void>(`/receipts/${receiptId}`, { method: "DELETE" });
}

/* ==========================================================================
 * 画面（t14）が使う API の薄い束
 * ========================================================================== */

export const claimsApi = {
  precheck(payload: PreCheckRequest, signal?: AbortSignal): Promise<PreCheckResponse> {
    return postJson<PreCheckResponse>("/claims/precheck", payload, { signal });
  },
  create(payload: ClaimCreateRequest, idempotencyKey: string): Promise<ClaimDetail> {
    return postJson<ClaimDetail>("/claims", payload, { idempotencyKey });
  },
  submit(claimId: number, version: number, idempotencyKey: string): Promise<SubmitResponse> {
    return postJson<SubmitResponse>(
      `/claims/${claimId}/submit`,
      { version },
      { idempotencyKey },
    );
  },
  list(query: {
    status?: string;
    limit?: number;
    cursor?: string | null;
    sort?: string;
  }): Promise<ClaimListResponse> {
    const params = new URLSearchParams();
    if (query.status) params.set("status", query.status);
    params.set("limit", String(query.limit ?? 100));
    params.set("sort", query.sort ?? "-created_at");
    if (query.cursor) params.set("cursor", query.cursor);
    return getJson<ClaimListResponse>(`/claims?${params.toString()}`);
  },
  detail(claimId: number, signal?: AbortSignal): Promise<ClaimDetail> {
    return getJson<ClaimDetail>(`/claims/${claimId}`, signal);
  },
  resubmit(claimId: number, version: number, idempotencyKey: string): Promise<ClaimResubmitResponse> {
    return postJson<ClaimResubmitResponse>(
      `/claims/${claimId}/resubmit`,
      { version },
      { idempotencyKey },
    );
  },
  review(claimId: number, payload: ReviewRequest, idempotencyKey: string): Promise<ReviewResponse> {
    return postJson<ReviewResponse>(`/claims/${claimId}/review`, payload, { idempotencyKey });
  },
};

export const pipelineApi = {
  async run(runId: number, signal?: AbortSignal): Promise<PipelineRunResponse> {
    return getJson<PipelineRunResponse>(`/pipeline-runs/${runId}`, signal);
  },
};

/* ==========================================================================
 * 内部ヘルパ
 * ========================================================================== */

function parseJson<T>(text: string): T | null {
  if (!text) return null;
  try {
    return JSON.parse(text) as T;
  } catch {
    return null;
  }
}

/** §6.0(b) の本文を `ApiError` に落とす（本文が壊れていても落ちない）。 */
function toApiError(status: number, text: string, retryAfterHeader?: string | null): ApiError {
  const body = parseJson<{
    error?: {
      code?: string;
      message?: string;
      trace_id?: string;
      retryable?: boolean;
      details?: unknown[];
    };
  }>(text);
  const error = body?.error;
  const fallbackMessages: Record<number, string> = {
    400: "入力の内容を確認してください。",
    401: "ログインし直してください。",
    403: "この操作は許可されていません。",
    404: "対象が見つかりません。",
    409: "他の操作と競合しました。最新の内容を確認してください。",
    422: "入力の内容では処理できません。",
    429: "回数の上限に達しました。しばらく待ってからお試しください。",
    500: "処理できませんでした。時間をおいて再試行してください。",
    503: "混み合っています。少し時間をおいてください。",
  };
  return new ApiError({
    status,
    code: error?.code ?? `HTTP_${status}`,
    message: error?.message ?? fallbackMessages[status] ?? "処理できませんでした。",
    traceId: error?.trace_id ?? null,
    retryable: Boolean(error?.retryable),
    details: Array.isArray(error?.details) ? error.details : [],
    retryAfterSeconds: parseRetryAfter(retryAfterHeader),
  });
}

/** `Retry-After`（秒）を数値にする（無い・数値でないときは null）。 */
function parseRetryAfter(value: string | null | undefined): number | null {
  if (!value) return null;
  const seconds = Number(value);
  return Number.isFinite(seconds) && seconds > 0 ? Math.floor(seconds) : null;
}

/** `catch` で受けた値を `ApiError` に寄せる（ネットワーク断も画面が扱える形にする）。 */
export function ensureApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  if (error instanceof DOMException && error.name === "AbortError") {
    return new ApiError({
      status: 0,
      code: "ABORTED",
      message: "操作を中断しました。",
      traceId: null,
      retryable: false,
      details: [],
      retryAfterSeconds: null,
    });
  }
  return new ApiError({
    status: 0,
    code: "NETWORK_ERROR",
    message: "接続できませんでした。時間をおいて再試行してください。",
    traceId: null,
    retryable: true,
    details: [],
    retryAfterSeconds: null,
  });
}

/** §6.0(b) の `retryable` と 409 を、画面のボタン表示に使える形で返す。 */
export function isRetryable(error: ApiError): boolean {
  return error.retryable || error.status === 409 || error.status >= 500 || error.status === 0;
}

/** 409 の競合（楽観ロック・状態遷移・冪等・処理中）かどうか。 */
export function isConflict(error: ApiError): boolean {
  return error.status === 409;
}
