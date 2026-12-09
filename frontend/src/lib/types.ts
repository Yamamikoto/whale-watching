/**
 * API 応答の型（設計書 §6 の shape）と、画面で使う参照データ。
 *
 * - 形はサーバーの JSON（snake_case）をそのまま写す。画面側で勝手に別名へ寄せない
 *   （`format.ts` の整形だけを通す）。
 * - `raw_ocr_text` は API が返さない（ADR-03）。ここにも型として置かない
 *   （`masked_ocr_text` だけを持つ）。
 * - 画面固有の表示型（`ClaimRow` が必要とする語など）は各コンポーネント側に置く。
 */

/* ==========================================================================
 * 1. 共通・認証
 * ========================================================================== */

export type RoleCode = "APPLICANT" | "ACCOUNTING" | "ADMIN" | "AUDITOR";

export type SessionUser = {
  user_code: string;
  display_name: string;
  department: string;
  role_code: RoleCode;
};

export type MeResponse = {
  user: SessionUser;
  permissions: Record<string, boolean>;
};

export type CsrfTokenResponse = {
  csrf_token: string;
  expires_at: string;
};

/**
 * `GET /api/v1/auth/config` の応答（デプロイ計画書 §8.2 表。C3 で F3 拡張込みの最新形）。
 * `session_ttl_hours` はアプリセッションの絶対時間（local=8 / access=12。§8.3）、
 * `access_logout_url` は access モード + `ACCESS_APP_ORIGIN` 設定時だけ値が入る（§8.1・§8.4）。
 */
export type AuthConfig = {
  auth_mode: "local" | "access";
  access_team_domain: string | null;
  session_ttl_hours: number;
  access_logout_url: string | null;
};

/** §6.0(b) のエラー本文（`api.ts` が `ApiError` に読み替える）。 */
export type ApiErrorEnvelope = {
  error: {
    code: string;
    message: string;
    trace_id: string;
    retryable?: boolean;
    details?: unknown[];
  };
};

/* ==========================================================================
 * 2. 伝票（§4.2・§4.3・§6.4〜§6.7）
 * ========================================================================== */

export type ClaimStatus =
  | "DRAFT"
  | "PROCESSING"
  | "RETURNED_BY_AI"
  | "RETURNED_BY_HUMAN"
  | "NEEDS_REVIEW_YELLOW"
  | "NEEDS_REVIEW_RED"
  | "AUTO_APPROVED"
  | "APPROVED"
  | "REJECTED"
  | "CANCELLED"
  | "SUPERSEDED";

export type TriageTier = "GREEN" | "YELLOW" | "RED" | "RETURNED";

export type ItemKind = "TRANSPORT" | "HOTEL" | "MEAL" | "TAXI" | "OTHER";

export type ClaimAttendees = {
  internal: number | null;
  external: number | null;
  external_companies: string[];
  attendee_names: string[];
};

export type ClaimSummaryCounts = {
  green: number;
  approved: number;
  yellow: number;
  red: number;
  returned: number;
  needs_human: number;
};

export type ClaimListItem = {
  id: number;
  claim_no: string;
  title: string;
  applicant_user_code: string;
  applicant_display_name: string;
  department: string;
  status: ClaimStatus;
  triage_tier: TriageTier | null;
  confidence_score: number | null;
  total_amount: number;
  selected_account_code: string;
  resubmit_seq: number;
  parent_claim_id: number | null;
  submitted_at: string | null;
  decided_at: string | null;
  created_at: string;
};

export type ClaimListResponse = {
  items: ClaimListItem[];
  next_cursor: string | null;
  summary: ClaimSummaryCounts;
  limit: number;
  sort: string;
};

export type ClaimItem = {
  id: number;
  receipt_file_id: number | null;
  item_kind: string;
  vendor_name: string;
  receipt_date: string;
  stay_start_date: string | null;
  nights: number | null;
  meal_breakfast_amount: number | null;
  amount_excl_tax: number;
  tax_amount: number;
  amount_incl_tax: number;
  tax_rate: number;
  invoice_t_number: string | null;
  is_invoice_valid: boolean | null;
  is_transitional_80: boolean;
  invoice_status_note: string | null;
  /** マスク済みの OCR 本文だけ（生 OCR は API が返さない。ADR-03） */
  masked_ocr_text: string;
  ocr_confidence: number | null;
};

export type ReceiptFileMeta = {
  id: number;
  sha256: string;
  mime_type: string;
  byte_size: number;
  image_width: number | null;
  image_height: number | null;
  quality_status: string;
  quality_detail: Record<string, unknown> | null;
  ocr_source: string;
  uploaded_at: string;
};

export type ClaimChainNode = {
  id: number;
  claim_no: string;
  resubmit_seq: number;
  status: ClaimStatus;
  created_at: string;
};

export type ClaimTimelineEntry = {
  id: number;
  chain_seq: number;
  trace_id: string;
  stage: string;
  event_code: string;
  actor_type: string;
  actor_user_code: string | null;
  rule_code: string | null;
  model: string | null;
  prompt_version: string | null;
  llm_mode: string | null;
  execution_time_ms: number;
  output_snapshot: Record<string, unknown> | null;
  row_hash: string;
  created_at: string;
};

export type ClaimDetail = {
  id: number;
  claim_no: string;
  title: string;
  applicant_user_code: string;
  applicant_display_name: string;
  department: string;
  status: ClaimStatus;
  status_detail: string | null;
  triage_tier: TriageTier | null;
  confidence_score: number | null;
  total_amount: number;
  selected_account_code: string;
  recommended_account_code: string | null;
  account_matched: boolean | null;
  /** マスク済みの使途だけ（生 `purpose_text` は API が返さない。§4.2 / §5.1） */
  purpose_masked_text: string;
  attendees_json: {
    internal_count?: number | null;
    external_count?: number | null;
    external_companies?: string[];
    attendee_names_masked?: string[];
  };
  ai_reasoning_summary: string | null;
  return_guidance_text: string | null;
  resubmit_seq: number;
  parent_claim_id: number | null;
  version: number;
  submitted_at: string | null;
  decided_at: string | null;
  created_at: string;
  updated_at: string;
  items: ClaimItem[];
  receipt_files: ReceiptFileMeta[];
  timeline: ClaimTimelineEntry[];
  parent: ClaimChainNode | null;
  children: ClaimChainNode[];
};

/** §6.4 の作成本文（`total_amount` はサーバーが再計算し、不一致なら 422）。 */
export type ClaimCreateRequest = {
  title: string;
  purpose_text: string;
  selected_account_code: string;
  attendees: ClaimAttendees;
  receipt_items: ClaimItemInput[];
  total_amount: number;
};

export type ClaimItemInput = {
  item_kind: ItemKind;
  vendor_name: string;
  receipt_date: string;
  amount_excl_tax: number;
  tax_amount: number;
  amount_incl_tax: number;
  tax_rate: 8 | 10;
  invoice_t_number: string | null;
  is_transitional_80: boolean;
  stay_start_date: string | null;
  nights: number | null;
  meal_breakfast_amount: number | null;
  is_invoice_valid: boolean | null;
  receipt_file_id: number | null;
};

export type ClaimResubmitResponse = {
  new_claim_id: number;
  parent_claim_id: number;
  resubmit_seq: number;
  inherited: string[];
};

/* ==========================================================================
 * 3. 事前チェック（§6.3）
 * ========================================================================== */

export type PreCheckFinding = {
  error_code: string;
  field: string;
  group: string;
  message: string;
  suggested_action: string;
};

export type PreCheckDerived = {
  expiry_days_left: number | null;
  per_person_amount: number | null;
  expected_tax_amount: number | null;
};

export type PreCheckResponse = {
  is_valid: boolean;
  blocking: PreCheckFinding[];
  warnings: PreCheckFinding[];
  derived: PreCheckDerived;
  rule_engine_version: string;
  latency_ms: number;
};

export type PreCheckItem = {
  item_kind: ItemKind;
  vendor_name: string;
  receipt_date: string | null;
  amount_excl_tax: number;
  tax_amount: number;
  amount_incl_tax: number;
  tax_rate: 8 | 10;
  invoice_t_number: string | null;
  is_transitional_80: boolean;
  stay_start_date: string | null;
  nights: number | null;
  meal_breakfast_amount: number | null;
  is_invoice_valid: boolean | null;
  receipt_file_id: number | null;
};

export type PreCheckRequest = {
  selected_account_code: string;
  claim_date: string | null;
  attendees: {
    internal: number | null;
    external: number | null;
    external_companies: string[];
  };
  purpose_text: string;
  receipt_items: PreCheckItem[];
  pre_approval_no: string | null;
};

/* ==========================================================================
 * 4. 原本（§6.2）
 * ========================================================================== */

export type OcrSource = "MOCK" | "MOCK_PLUS_MANUAL" | "REAL";

export type DetectedFields = {
  masked_ocr_text: string;
  vendor_name: string | null;
  receipt_date: string | null;
  amount_excl_tax: number | null;
  tax_amount: number | null;
  amount_incl_tax: number | null;
  tax_rate: number | null;
  invoice_t_number: string | null;
  ocr_source: OcrSource;
  ocr_version: string;
  ocr_confidence: number;
  masking_applied: Record<string, number>;
};

export type ReceiptUploadResponse = {
  receipt_file_id: number;
  sha256: string;
  quality_status: string;
  quality_detail: Record<string, unknown>;
  detected_fields: DetectedFields | null;
};

/* ==========================================================================
 * 5. パイプライン（§6.0(f)）
 * ========================================================================== */

export type SubmitResponse = {
  claim_id: number;
  status: "PROCESSING";
  pipeline_run_id: number;
  trace_id: string;
  poll_url: string;
};

export type PipelineStageProgress = {
  stage: string;
  percent: number;
  stage0?: string;
  stage1?: string;
  stage2?: string;
  stage3?: string;
  stage4?: string;
  stage5?: string;
  warn_count?: number;
};

export type PipelineRunResponse = {
  pipeline_run_id: number;
  claim_id: number;
  kind: string;
  status: "QUEUED" | "RUNNING" | "SUCCESS" | "FAILED";
  trace_id: string;
  stage_progress: PipelineStageProgress;
  error_code: string | null;
  deterministic_latency_ms: number | null;
  llm_latency_ms: number | null;
  total_latency_ms: number | null;
  started_at: string | null;
  finished_at: string | null;
};

/* ==========================================================================
 * 6. レビュー（§6.6）
 * ========================================================================== */

export type ReviewAction = "APPROVE" | "RETURN" | "REJECT";

export type ReviewRequest = {
  action: ReviewAction;
  override_account_code?: string;
  comment?: string;
  version: number;
};

export type ReviewResponse = {
  claim_id: number;
  action: ReviewAction;
  status: ClaimStatus;
  triage_tier: TriageTier | null;
  version: number;
  comment: string | null;
  decision_diff: {
    from_status: string;
    to_status: string;
    from_triage_tier: TriageTier | null;
    to_triage_tier: TriageTier | null;
    from_account_code: string | null;
    to_account_code: string | null;
  };
  decided_at: string | null;
  audit_log_id: number;
};

/* ==========================================================================
 * 7. 参照データ（勘定科目・デモプリセット）
 * ========================================================================== */

/**
 * 勘定科目の候補（§4.6）。値は `backend/app/db/seed_data/account_codes.json` の
 * 参照データと同じもの（秘密値・個人情報ではない）。
 *
 * **注意**: 科目一覧を返す API がまだ無いため、画面はこの定数を参照する。
 * 科目 API（例 `GET /configs/account-codes`）ができたら、この定数を差し替える
 * （`/apply` の説明文にも「参照データ」であることを書く）。
 */
export type AccountCodeCandidate = {
  code: string;
  name: string;
  category: string;
  person_limit_amount: number | null;
  requires_pre_approval: boolean;
  description: string;
};

export const ACCOUNT_CODE_CANDIDATES: readonly AccountCodeCandidate[] = [
  {
    code: "5110",
    name: "旅費交通費",
    category: "TRAVEL",
    person_limit_amount: null,
    requires_pre_approval: false,
    description:
      "社外移動に係る運賃・交通機関の利用料。宿泊を伴う出張は事前申請（TRIP）と突合する。",
  },
  {
    code: "5120",
    name: "会議費",
    category: "MEAL_INTERNAL",
    person_limit_amount: 3000,
    requires_pre_approval: false,
    description:
      "社内メンバーのみの飲食を伴う会議。1 人あたり基準額は役職別上限（role_limits）が優先される。",
  },
  {
    code: "5140",
    name: "接待交際費",
    category: "MEAL_EXTERNAL",
    person_limit_amount: 10000,
    requires_pre_approval: false,
    description:
      "社外取引先を含む飲食・接待。同席者名と取引先名の入力要件と、1 人あたり上限の判定に従う。",
  },
  {
    code: "5170",
    name: "福利厚生費",
    category: "WELLBEING",
    person_limit_amount: null,
    requires_pre_approval: false,
    description: "全社行事など福利厚生として取り扱う費用。",
  },
  {
    code: "5190",
    name: "水道光会議費",
    category: "OTHER",
    person_limit_amount: null,
    requires_pre_approval: false,
    description:
      "光熱水費およびその他費用。勘定科目の切り分けに迷う場合は経理レビューへ回す。",
  },
] as const;

/** 科目コードから候補を引く（見つからなければ `null`。推測で名前を作らない）。 */
export function findAccount(code: string | null | undefined): AccountCodeCandidate | null {
  if (!code) return null;
  return ACCOUNT_CODE_CANDIDATES.find((candidate) => candidate.code === code) ?? null;
}

/** 科目の表示名（未登録ならコードをそのまま出す）。 */
export function accountLabel(code: string | null | undefined): string {
  if (!code) return "—";
  const found = findAccount(code);
  return found ? `${found.name}（${found.code}）` : code;
}
