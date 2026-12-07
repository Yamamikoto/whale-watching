/**
 * API ラッパ（設計書 §6.0 / §6.1）。
 *
 * - ブラウザからは常に `/api/v1/...` だけを呼ぶ（§6.1 の同一オリジン・リバースプロキシ）。
 * - 書き込みは CSRF 二重送信（`GET /auth/csrf-token` の本文を `X-CSRF-Token` に載せる）。
 *   `CSRF_TOKEN_INVALID` の 403 はトークンを 1 度だけ取り直して再試行する。
 * - 冪等キー（`Idempotency-Key`）は呼び出し側が発行して渡す（§6.0(a）。同じ操作の再送で
 *   初回本文が 200 で返る）。
 * - エラーは §6.0(b) の `{ error: { code, message, trace_id, retryable } }` を読み、
 *   `ApiError` に寄せる。画面は `code` で 409（楽観ロック）・403（職務分掌）を分岐する。
 * - `raw_ocr_text` は応答に含まれないため、ここでも扱わない（ADR-03）。
 */

import type {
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
    headers: { Accept: "application/json" },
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
    const headers: Record<string, string> = { Accept: "application/json" };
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

  const text = await response.text();
  if (!response.ok) {
    throw toApiError(response.status, text, response.headers.get("Retry-After"));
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
