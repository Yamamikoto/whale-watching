"use client";

/**
 * 経費精算の申請（設計書 §7.2）。
 *
 * - ヘッダ: 伝票番号（未作成なら `—`）・状態バッジ・最終保存日時。主動作は「AI 事前チェック」と「提出」の 2 つ。
 * - フォームは 1 カラム 4 ブロック（基本情報 → 領収書と明細 → 使途・同席者 → 科目選択）。
 * - 領収書はアップロード後にサムネ + SHA-256 の先頭 16 桁。モック OCR には常時「デモデータ」ラベル。
 * - 事前チェック（§6.3）は 200 + `is_valid:false` をそのまま見せ、`field` の入力欄を赤枠にする。
 *   「警告 0 件」を演出せず、不備が無いときは「確認済み」と出す。
 * - 提出は `POST /claims` → `POST /claims/{id}/submit`（202）。`GET /pipeline-runs/{id}` を
 *   1.5 秒間隔で追い、Stage と % と経過秒を出す（§7.6 / NFR-M1）。完了後に ResultSummaryCard を開く。
 * - 生 `purpose_text` は API が返さない（§4.2）。画面も `purpose_masked_text` しか受け取らない。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import {
  CheckCircle2,
  FileUp,
  Plus,
  RotateCcw,
  Send,
  Trash2,
} from "lucide-react";

import { AppShell, useShell } from "@/components/AppShell";
import { PipelineProgress } from "@/components/PipelineProgress";
import {
  PrecheckInline,
  parseItemField,
} from "@/components/PrecheckInline";
import { ReceiptViewer } from "@/components/ReceiptViewer";
import { ResultSummaryCard } from "@/components/ResultSummaryCard";
import { StateConflictError, StateError } from "@/components/StateError";
import { StateEmpty } from "@/components/StateEmpty";
import { TriageBadge } from "@/components/TriageBadge";
import {
  ApiError,
  claimsApi,
  deleteReceipt,
  ensureApiError,
  isConflict,
  newIdempotencyKey,
  pipelineApi,
  uploadReceipt,
} from "@/lib/api";
import { tokens } from "@/lib/design-tokens";
import {
  formatCount,
  formatDateTime,
  formatHash,
  formatYen,
  EMPTY_VALUE,
} from "@/lib/format";
import {
  ACCOUNT_CODE_CANDIDATES,
  findAccount,
  type ClaimDetail,
  type ClaimItemInput,
  type ClaimStatus,
  type DetectedFields,
  type ItemKind,
  type PipelineRunResponse,
  type PreCheckResponse,
  type ReceiptFileMeta,
  type ReceiptUploadResponse,
} from "@/lib/types";

/* ==========================================================================
 * ローカル型・定数
 * ========================================================================== */

type ItemDraft = ClaimItemInput & { localId: string };

type UploadedReceipt = {
  meta: ReceiptFileMeta;
  previewUrl: string | null;
  detected: DetectedFields | null;
  fileName: string;
};

type ApplyPreset = {
  id: string;
  label: string;
  description: string;
  title: string;
  purpose: string;
  accountCode: string;
  internal: number;
  external: number;
  companies: string[];
  items: Array<Omit<ClaimItemInput, "receipt_file_id">>;
};

const ITEM_KIND_OPTIONS: ReadonlyArray<{ value: ItemKind; label: string }> = [
  { value: "TRANSPORT", label: "交通（鉄道・バス）" },
  { value: "HOTEL", label: "宿泊" },
  { value: "MEAL", label: "飲食" },
  { value: "TAXI", label: "タクシー" },
  { value: "OTHER", label: "その他" },
];

const POLL_INTERVAL_MS = 1500;
const TERMINAL_RUN_STATUSES = new Set(["SUCCESS", "FAILED"]);

let localIdCounter = 0;

function nextLocalId(): string {
  localIdCounter += 1;
  return `item-${localIdCounter}`;
}

function jstToday(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Tokyo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

function addDays(isoDate: string, days: number): string {
  const date = new Date(`${isoDate}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function blankItem(receiptDate: string): ItemDraft {
  return {
    localId: nextLocalId(),
    item_kind: "OTHER",
    vendor_name: "",
    receipt_date: receiptDate,
    amount_excl_tax: 0,
    tax_amount: 0,
    amount_incl_tax: 0,
    tax_rate: 10,
    invoice_t_number: null,
    is_transitional_80: false,
    stay_start_date: null,
    nights: null,
    meal_breakfast_amount: null,
    is_invoice_valid: null,
    receipt_file_id: null,
  };
}

function presets(today: string): ApplyPreset[] {
  const recent = addDays(today, -3);
  const old = addDays(today, -60);
  return [
    {
      id: "preset-1",
      label: "正常な出張旅費",
      description: "ホテルと新幹線。決定論ルールを通る基準の例（原本は 2 件添付）",
      title: "東京出張（客先打合せ）",
      purpose: "新規開発チームとの東京出張。客先での打合せと宿泊を伴う。",
      accountCode: "5110",
      internal: 1,
      external: 1,
      companies: ["株式会社サンプル商事"],
      items: [
        {
          item_kind: "TRANSPORT",
          vendor_name: "JR東日本（新幹線）",
          receipt_date: recent,
          amount_excl_tax: 19091,
          tax_amount: 1909,
          amount_incl_tax: 21000,
          tax_rate: 10,
          invoice_t_number: "T1234567890123",
          is_transitional_80: false,
          stay_start_date: null,
          nights: null,
          meal_breakfast_amount: null,
          is_invoice_valid: true,
        },
        {
          item_kind: "HOTEL",
          vendor_name: "テストホテル新宿別館",
          receipt_date: recent,
          amount_excl_tax: 10455,
          tax_amount: 1045,
          amount_incl_tax: 11500,
          tax_rate: 10,
          invoice_t_number: "T1234567890124",
          is_transitional_80: false,
          stay_start_date: recent,
          nights: 1,
          meal_breakfast_amount: 1500,
          is_invoice_valid: true,
        },
      ],
    },
    {
      id: "preset-2",
      label: "T 番号不備",
      description: "未登録の T 番号。事前チェックで赤枠になり、提出すると AI 差戻し",
      title: "客先訪問の交通費（T 番号不備）",
      purpose: "客先訪問のための交通費。T 番号の確認待ち。",
      accountCode: "5110",
      internal: 1,
      external: 0,
      companies: [],
      items: [
        {
          item_kind: "TAXI",
          vendor_name: "タクシー（テスト）",
          receipt_date: recent,
          amount_excl_tax: 3000,
          tax_amount: 300,
          amount_incl_tax: 3300,
          tax_rate: 10,
          invoice_t_number: "T9999999999999",
          is_transitional_80: false,
          stay_start_date: null,
          nights: null,
          meal_breakfast_amount: null,
          is_invoice_valid: null,
        },
      ],
    },
    {
      id: "preset-3",
      label: "夜間飲食グレーゾーン",
      description: "会議費で 1 人 4,000 円。1 人あたり基準額を超える例（警告）",
      title: "取引先との会食（夜間）",
      purpose: "株式会社サンプル商事との打合せ後の会食（接待として確認が必要）。",
      accountCode: "5120",
      internal: 2,
      external: 2,
      companies: ["株式会社サンプル商事"],
      items: [
        {
          item_kind: "MEAL",
          vendor_name: "居酒屋テスト 新宿店",
          receipt_date: addDays(today, -5),
          amount_excl_tax: 14545,
          tax_amount: 1455,
          amount_incl_tax: 16000,
          tax_rate: 10,
          invoice_t_number: "T1234567890111",
          is_transitional_80: false,
          stay_start_date: null,
          nights: null,
          meal_breakfast_amount: null,
          is_invoice_valid: true,
        },
      ],
    },
    {
      id: "preset-4",
      label: "期限超過",
      description: "領収書日付が 60 日前。提出時に期限（既定 10 日）で止まる",
      title: "交通費（期限超過）",
      purpose: "客先訪問のための交通費。領収書の日付が古い例。",
      accountCode: "5110",
      internal: 1,
      external: 0,
      companies: [],
      items: [
        {
          item_kind: "TRANSPORT",
          vendor_name: "私鉄（テスト）",
          receipt_date: old,
          amount_excl_tax: 19091,
          tax_amount: 1909,
          amount_incl_tax: 21000,
          tax_rate: 10,
          invoice_t_number: "T1234567890125",
          is_transitional_80: false,
          stay_start_date: null,
          nights: null,
          meal_breakfast_amount: null,
          is_invoice_valid: true,
        },
      ],
    },
    {
      id: "preset-5",
      label: "同一原本の重複",
      description: "同じ内容の明細を 2 件。同じ原本を付けると重複で止まる",
      title: "同一原本の重複（テスト）",
      purpose: "同一の領収書を二重に添付した例（交通費の重複精算）。",
      accountCode: "5110",
      internal: 1,
      external: 0,
      companies: [],
      items: [
        {
          item_kind: "TRANSPORT",
          vendor_name: "私鉄（テスト）",
          receipt_date: recent,
          amount_excl_tax: 19091,
          tax_amount: 1909,
          amount_incl_tax: 21000,
          tax_rate: 10,
          invoice_t_number: "T1234567890126",
          is_transitional_80: false,
          stay_start_date: null,
          nights: null,
          meal_breakfast_amount: null,
          is_invoice_valid: true,
        },
        {
          item_kind: "TRANSPORT",
          vendor_name: "私鉄（テスト）",
          receipt_date: recent,
          amount_excl_tax: 19091,
          tax_amount: 1909,
          amount_incl_tax: 21000,
          tax_rate: 10,
          invoice_t_number: "T1234567890126",
          is_transitional_80: false,
          stay_start_date: null,
          nights: null,
          meal_breakfast_amount: null,
          is_invoice_valid: true,
        },
      ],
    },
  ];
}

/* ==========================================================================
 * 画面
 * ========================================================================== */

export default function ApplyPage() {
  return (
    <AppShell>
      <ApplyContent />
    </AppShell>
  );
}

function ApplyContent() {
  const router = useRouter();
  const { session } = useShell();
  const role = session?.user.role_code ?? null;
  const today = useMemo(jstToday, []);

  const [title, setTitle] = useState("");
  const [claimDate, setClaimDate] = useState(today);
  const [purpose, setPurpose] = useState("");
  const [internalCount, setInternalCount] = useState("1");
  const [externalCount, setExternalCount] = useState("0");
  const [companiesText, setCompaniesText] = useState("");
  const [accountCode, setAccountCode] = useState("5110");
  const [items, setItems] = useState<ItemDraft[]>(() => [blankItem(today)]);
  const [receipts, setReceipts] = useState<UploadedReceipt[]>([]);

  const [precheck, setPrecheck] = useState<PreCheckResponse | null>(null);
  const [precheckStale, setPrecheckStale] = useState(false);
  const [precheckError, setPrecheckError] = useState<ApiError | null>(null);
  const [checking, setChecking] = useState(false);

  const [uploadError, setUploadError] = useState<ApiError | null>(null);
  const [receiptDeleteError, setReceiptDeleteError] = useState<ApiError | null>(null);
  const [pendingDeleteReceiptId, setPendingDeleteReceiptId] = useState<number | null>(null);
  const [deletingReceiptId, setDeletingReceiptId] = useState<number | null>(null);
  const [uploading, setUploading] = useState(false);
  const [openReceiptId, setOpenReceiptId] = useState<number | null>(null);

  const [claim, setClaim] = useState<ClaimDetail | null>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const [run, setRun] = useState<PipelineRunResponse | null>(null);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [pollError, setPollError] = useState<string | null>(null);
  const [resultClaim, setResultClaim] = useState<ClaimDetail | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<ApiError | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const startedAtRef = useRef<number | null>(null);
  const previewUrlsRef = useRef<string[]>([]);

  const presetList = useMemo(() => presets(claimDate || today), [claimDate, today]);
  const totalAmount = useMemo(
    () => items.reduce((sum, item) => sum + toAmount(item.amount_incl_tax), 0),
    [items],
  );
  const account = findAccount(accountCode);
  const busyPipeline = runId !== null && (run === null || !TERMINAL_RUN_STATUSES.has(run.status));

  const markDirty = useCallback(() => {
    setPrecheckStale((current) => current || precheck !== null);
  }, [precheck]);

  // 401 はログインへ（§7.2）。画面遷移だけを担当し、本文は消さない。
  const handleError = useCallback(
    (error: ApiError) => {
      if (error.status === 401) {
        router.replace(`/login?next=${encodeURIComponent("/apply")}`);
      }
    },
    [router],
  );

  /* ---------------------------------------------------------------------
   * 事前チェック
   * ------------------------------------------------------------------- */
  const runPrecheck = useCallback(async () => {
    setChecking(true);
    setPrecheckError(null);
    setFormError(null);
    try {
      const result = await claimsApi.precheck({
        selected_account_code: accountCode,
        claim_date: claimDate || null,
        attendees: {
          internal: toNullableNumber(internalCount),
          external: toNullableNumber(externalCount),
          external_companies: splitList(companiesText),
        },
        purpose_text: purpose,
        receipt_items: items.map((item) => ({
          item_kind: item.item_kind,
          vendor_name: item.vendor_name,
          receipt_date: item.receipt_date || null,
          amount_excl_tax: toAmount(item.amount_excl_tax),
          tax_amount: toAmount(item.tax_amount),
          amount_incl_tax: toAmount(item.amount_incl_tax),
          tax_rate: item.tax_rate,
          invoice_t_number: item.invoice_t_number,
          is_transitional_80: item.is_transitional_80,
          stay_start_date: item.stay_start_date || null,
          nights: toNullableNumber(item.nights),
          meal_breakfast_amount: toNullableNumber(item.meal_breakfast_amount),
          is_invoice_valid: item.is_invoice_valid,
          receipt_file_id: item.receipt_file_id,
        })),
        pre_approval_no: null,
      });
      setPrecheck(result);
      setPrecheckStale(false);
    } catch (raw) {
      const error = ensureApiError(raw);
      handleError(error);
      setPrecheckError(error);
    } finally {
      setChecking(false);
    }
  }, [
    accountCode,
    claimDate,
    companiesText,
    externalCount,
    handleError,
    internalCount,
    items,
    purpose,
  ]);

  /* ---------------------------------------------------------------------
   * 原本のアップロード（§6.2）
   * ------------------------------------------------------------------- */
  const handleUpload = useCallback(
    async (file: File | null) => {
      if (!file) return;
      setUploading(true);
      setUploadError(null);
      try {
        const response: ReceiptUploadResponse = await uploadReceipt(file);
        const previewUrl = file.type.startsWith("image/")
          ? URL.createObjectURL(file)
          : null;
        if (previewUrl) previewUrlsRef.current.push(previewUrl);
        const meta: ReceiptFileMeta = {
          id: response.receipt_file_id,
          sha256: response.sha256,
          mime_type: file.type || "application/octet-stream",
          byte_size: file.size,
          image_width: null,
          image_height: null,
          quality_status: response.quality_status,
          quality_detail: response.quality_detail,
          ocr_source: response.detected_fields?.ocr_source ?? "MOCK",
          uploaded_at: new Date().toISOString(),
        };
        setReceipts((current) => {
          // 同一 SHA-256（同じ原本）は 1 件にまとめる（React の key 重複と二重表示を防ぐ）
          if (current.some((entry) => entry.meta.id === response.receipt_file_id)) {
            if (previewUrl) {
              URL.revokeObjectURL(previewUrl);
              previewUrlsRef.current = previewUrlsRef.current.filter(
                (url) => url !== previewUrl,
              );
            }
            return current.map((entry) =>
              entry.meta.id === response.receipt_file_id
                ? { ...entry, detected: response.detected_fields ?? entry.detected }
                : entry,
            );
          }
          return [
            ...current,
            {
              meta,
              previewUrl,
              detected: response.detected_fields,
              fileName: file.name,
            },
          ];
        });
        // 未添付の明細 1 件にだけ結び付ける（同じ原本を複数明細に付けると重複で止まるため）
        setItems((current) => {
          const target = current.findIndex((item) => item.receipt_file_id === null);
          if (target < 0) return current;
          return current.map((item, index) =>
            index === target ? { ...item, receipt_file_id: response.receipt_file_id } : item,
          );
        });
        setPrecheckStale(precheck !== null);
      } catch (raw) {
        const error = ensureApiError(raw);
        handleError(error);
        setUploadError(error);
      } finally {
        setUploading(false);
      }
    },
    [handleError, precheck],
  );

  /* ---------------------------------------------------------------------
   * 提出（§6.4 → §6.0(f)）とポーリング
   * ------------------------------------------------------------------- */
  const buildItemsPayload = useCallback(
    (): ClaimItemInput[] =>
      items.map((item) => ({
        item_kind: item.item_kind,
        vendor_name: item.vendor_name.trim(),
        receipt_date: item.receipt_date,
        amount_excl_tax: toAmount(item.amount_excl_tax),
        tax_amount: toAmount(item.tax_amount),
        amount_incl_tax: toAmount(item.amount_incl_tax),
        tax_rate: item.tax_rate,
        invoice_t_number: item.invoice_t_number?.trim() || null,
        is_transitional_80: item.is_transitional_80,
        stay_start_date: item.stay_start_date || null,
        nights: toNullableNumber(item.nights),
        meal_breakfast_amount: toNullableNumber(item.meal_breakfast_amount),
        is_invoice_valid: item.is_invoice_valid,
        receipt_file_id: item.receipt_file_id,
      })),
    [items],
  );

  const handleSubmit = useCallback(async () => {
    setFormError(null);
    setSubmitError(null);
    if (claim !== null && claim.status !== "DRAFT") {
      setFormError("この伝票は提出済みです。「新しく作る」から次の申請を作成してください。");
      return;
    }
    if (!title.trim()) {
      setFormError("件名を入力してください。");
      return;
    }
    if (!purpose.trim()) {
      setFormError("使途を入力してください。");
      return;
    }
    if (items.length === 0) {
      setFormError("明細を 1 件以上入力してください。");
      return;
    }
    if (items.some((item) => !item.vendor_name.trim())) {
      setFormError("すべての明細に支払先を入力してください。");
      return;
    }
    if (totalAmount <= 0) {
      setFormError("金額（税込）を入力してください。");
      return;
    }

    setSubmitting(true);
    try {
      let detail = claim;
      if (!detail) {
        detail = await claimsApi.create(
          {
            title: title.trim(),
            purpose_text: purpose,
            selected_account_code: accountCode,
            attendees: {
              internal: toNullableNumber(internalCount),
              external: toNullableNumber(externalCount),
              external_companies: splitList(companiesText),
              attendee_names: [],
            },
            receipt_items: buildItemsPayload(),
            total_amount: totalAmount,
          },
          newIdempotencyKey(),
        );
        setClaim(detail);
      }
      const submitted = await claimsApi.submit(
        detail.id,
        detail.version,
        newIdempotencyKey(),
      );
      setRunId(submitted.pipeline_run_id);
      startedAtRef.current = Date.now();
      setElapsedSeconds(0);
      setRun(null);
      setPollError(null);
      setResultClaim(null);
    } catch (raw) {
      const error = ensureApiError(raw);
      handleError(error);
      setSubmitError(error);
    } finally {
      setSubmitting(false);
    }
  }, [
    accountCode,
    buildItemsPayload,
    claim,
    companiesText,
    externalCount,
    handleError,
    internalCount,
    items,
    purpose,
    title,
    totalAmount,
  ]);

  // 経過秒（§7.6「経過秒」）
  useEffect(() => {
    if (runId === null || (run !== null && TERMINAL_RUN_STATUSES.has(run.status))) return;
    const timer = window.setInterval(() => {
      if (startedAtRef.current !== null) {
        setElapsedSeconds(Math.floor((Date.now() - startedAtRef.current) / 1000));
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [run, runId]);

  // ポーリング（§6.0(f)。1.5 秒間隔 = 2 秒以内）
  useEffect(() => {
    if (runId === null) return;
    let cancelled = false;
    let timer: number | null = null;

    const tick = async (): Promise<void> => {
      try {
        const next = await pipelineApi.run(runId);
        if (cancelled) return;
        setRun(next);
        setPollError(null);
        if (TERMINAL_RUN_STATUSES.has(next.status)) {
          try {
            const detail = await claimsApi.detail(next.claim_id);
            if (cancelled) return;
            setClaim(detail);
            setResultClaim(detail);
          } catch (raw) {
            const error = ensureApiError(raw);
            setPollError(error.message);
          }
          return;
        }
      } catch (raw) {
        if (cancelled) return;
        const error = ensureApiError(raw);
        setPollError(error.message);
      }
      timer = window.setTimeout(() => {
        void tick();
      }, POLL_INTERVAL_MS);
    };

    void tick();
    return () => {
      cancelled = true;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [runId]);

  // アップロードしたプレビューの後始末
  useEffect(() => {
    const urls = previewUrlsRef.current;
    return () => {
      for (const url of urls) URL.revokeObjectURL(url);
    };
  }, []);

  /* ---------------------------------------------------------------------
   * プリセット・リセット・明細操作
   * ------------------------------------------------------------------- */
  const applyPreset = useCallback(
    (preset: ApplyPreset) => {
      setTitle(preset.title);
      setPurpose(preset.purpose);
      setAccountCode(preset.accountCode);
      setInternalCount(String(preset.internal));
      setExternalCount(String(preset.external));
      setCompaniesText(preset.companies.join("、"));
      setItems(
        preset.items.map((item) => ({
          ...item,
          localId: nextLocalId(),
          receipt_file_id: null,
        })),
      );
      setPrecheck(null);
      setPrecheckStale(false);
      setPrecheckError(null);
      setFormError(null);
    },
    [],
  );

  const resetForm = useCallback(() => {
    for (const url of previewUrlsRef.current) URL.revokeObjectURL(url);
    previewUrlsRef.current = [];
    setReceipts([]);
    setItems([blankItem(today)]);
    setTitle("");
    setPurpose("");
    setAccountCode("5110");
    setInternalCount("1");
    setExternalCount("0");
    setCompaniesText("");
    setClaim(null);
    setRunId(null);
    setRun(null);
    setElapsedSeconds(0);
    setResultClaim(null);
    setSubmitError(null);
    setFormError(null);
    setPrecheck(null);
    setPrecheckStale(false);
    setUploadError(null);
    startedAtRef.current = null;
  }, [today]);

  const updateItem = useCallback(
    (localId: string, patch: Partial<ItemDraft>) => {
      setItems((current) =>
        current.map((item) => (item.localId === localId ? { ...item, ...patch } : item)),
      );
      setPrecheckStale(precheck !== null);
    },
    [precheck],
  );

  const removeItem = useCallback(
    (localId: string) => {
      setItems((current) => current.filter((item) => item.localId !== localId));
      setPrecheckStale(precheck !== null);
    },
    [precheck],
  );

  const deleteUploadedReceipt = useCallback(
    async (receiptId: number) => {
      setDeletingReceiptId(receiptId);
      setReceiptDeleteError(null);
      try {
        await deleteReceipt(receiptId);
        const target = receipts.find((entry) => entry.meta.id === receiptId);
        if (target?.previewUrl) {
          URL.revokeObjectURL(target.previewUrl);
          previewUrlsRef.current = previewUrlsRef.current.filter(
            (url) => url !== target.previewUrl,
          );
        }
        setReceipts((current) => current.filter((entry) => entry.meta.id !== receiptId));
        setItems((current) =>
          current.map((item) =>
            item.receipt_file_id === receiptId ? { ...item, receipt_file_id: null } : item,
          ),
        );
        setOpenReceiptId((current) => (current === receiptId ? null : current));
        setPendingDeleteReceiptId(null);
        setPrecheckStale(precheck !== null);
      } catch (raw) {
        setReceiptDeleteError(ensureApiError(raw));
      } finally {
        setDeletingReceiptId(null);
      }
    },
    [precheck, receipts],
  );

  const addItem = useCallback(() => {
    setItems((current) => [...current, blankItem(claimDate || today)]);
    setPrecheckStale(precheck !== null);
  }, [claimDate, precheck, today]);

  /* ---------------------------------------------------------------------
   * 赤枠の対象（§7.2「field を赤枠で囲み」）
   * ------------------------------------------------------------------- */
  const blockingFields = useMemo(
    () => new Set((precheck?.blocking ?? []).map((finding) => finding.field)),
    [precheck],
  );
  const itemInvalid = useCallback(
    (index: number, key: string): boolean =>
      blockingFields.has(`receipt_items[${index}].${key}`),
    [blockingFields],
  );
  const topInvalid = useCallback(
    (key: string): boolean => blockingFields.has(key),
    [blockingFields],
  );

  // 事前チェックの指摘がある明細 index（原本未添付の注意にも使う）
  const itemHasBlocking = useCallback(
    (index: number): boolean => {
      for (const field of blockingFields) {
        const parsed = parseItemField(field);
        if (parsed?.index === index) return true;
      }
      return false;
    },
    [blockingFields],
  );

  if (role === "AUDITOR") {
    return (
      <div className="page-container">
        <StateEmpty
          title="この画面は申請できません"
          reason="監査役は読み取り専用です。伝票の閲覧と監査ログの確認はできます。"
          action={
            <Link href="/audit" className="btn-secondary">
              監査ログ・KPI へ
            </Link>
          }
        />
      </div>
    );
  }

  const headerStatus: ClaimStatus | null = claim?.status ?? null;

  return (
    <div className="page-container" data-testid="apply-page">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h1 className="page-title">経費精算の申請</h1>
          <div className="mt-2 flex flex-wrap items-center gap-2 text-caption text-ink-secondary">
            <span>
              伝票番号{" "}
              <span className="mono" data-testid="claim-no">
                {claim?.claim_no ?? EMPTY_VALUE}
              </span>
            </span>
            <TriageBadge status={headerStatus ?? "DRAFT"} labelOverride={headerStatus ? undefined : "未作成"} />
            <span className="tabular-nums">
              最終保存 {claim ? formatDateTime(claim.updated_at) : EMPTY_VALUE}
            </span>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-1">
          {claim ? (
            <Link href={`/claims/${claim.id}`} className="btn-quiet">
              伝票詳細
            </Link>
          ) : null}
          <button type="button" className="btn-quiet" onClick={resetForm}>
            <RotateCcw
              aria-hidden="true"
              size={tokens.icon.sizeSmall}
              strokeWidth={tokens.icon.strokeWidth}
            />
            新しく作る
          </button>
        </div>
      </header>

      {/* デモ用プリセット（§7.2「地味なテキストリンク」。バッジにしない） */}
      <section aria-label="デモ用プリセット" className="mt-3">
        <p className="text-meta text-ink-muted">
          デモ用プリセット（入力欄を埋めるだけです。原本は別途添付してください）
        </p>
        <ul className="mt-1 flex flex-wrap gap-2">
          {presetList.map((preset) => (
            <li key={preset.id}>
              <button
                type="button"
                className="text-caption text-ink-secondary underline decoration-hairline-strong underline-offset-2 hover:text-ink"
                title={preset.description}
                onClick={() => applyPreset(preset)}
                data-testid={`preset-${preset.id}`}
              >
                {preset.label}
              </button>
            </li>
          ))}
        </ul>
      </section>

      {formError ? (
        <p role="alert" className="mt-3 text-caption text-danger">
          {formError}
        </p>
      ) : null}

      {submitError ? (
        isConflict(submitError) ? (
          <div className="mt-3">
            <StateConflictError
              code={submitError.code}
              message={submitError.message}
              traceId={submitError.traceId}
              onReload={() => {
                setSubmitError(null);
                if (claim) {
                  void claimsApi
                    .detail(claim.id)
                    .then((detail) => setClaim(detail))
                    .catch(() => undefined);
                }
              }}
            />
          </div>
        ) : (
          <div className="mt-3">
            <StateError
              code={submitError.code}
              message={submitError.message}
              traceId={submitError.traceId}
              retryable={submitError.retryable}
              onRetry={() => {
                setSubmitError(null);
              }}
            />
          </div>
        )
      ) : null}

      <div className="mt-6 flex flex-col gap-8">
        {/* 1. 基本情報 */}
        <section aria-labelledby="apply-basic">
          <h2 id="apply-basic" className="section-label">
            1. 基本情報
          </h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="field-label" htmlFor="apply-department">
                申請部署
              </label>
              <input
                id="apply-department"
                className="field-input"
                value={session?.user.department ?? EMPTY_VALUE}
                readOnly
                aria-readonly="true"
              />
            </div>
            <div>
              <label className="field-label" htmlFor="apply-date">
                発生日
              </label>
              <input
                id="apply-date"
                type="date"
                className={
                  topInvalid("claim_date") ? "field-input border-danger-border" : "field-input"
                }
                aria-invalid={topInvalid("claim_date")}
                value={claimDate}
                onChange={(event) => {
                  setClaimDate(event.target.value);
                  markDirty();
                }}
              />
            </div>
            <div className="sm:col-span-2">
              <label className="field-label" htmlFor="apply-title">
                件名
              </label>
              <input
                id="apply-title"
                className="field-input"
                value={title}
                maxLength={200}
                onChange={(event) => {
                  setTitle(event.target.value);
                  markDirty();
                }}
                placeholder="例: 東京出張（客先打合せ）"
              />
            </div>
            <div>
              <span className="field-label">金額（税込・明細の合計）</span>
              <p className="field-input flex items-center tabular-nums" data-testid="apply-total">
                {formatYen(totalAmount)}
              </p>
              <p className="mt-1 text-meta text-ink-muted">
                合計はサーバーが明細から再計算します（申請値と違うと 422）。
              </p>
            </div>
            <div>
              <label className="field-label" htmlFor="apply-account">
                勘定科目
              </label>
              <select
                id="apply-account"
                className={
                  topInvalid("selected_account_code")
                    ? "field-input border-danger-border"
                    : "field-input"
                }
                aria-invalid={topInvalid("selected_account_code")}
                value={accountCode}
                onChange={(event) => {
                  setAccountCode(event.target.value);
                  markDirty();
                }}
              >
                {ACCOUNT_CODE_CANDIDATES.map((candidate) => (
                  <option key={candidate.code} value={candidate.code}>
                    {candidate.name}（{candidate.code}）
                  </option>
                ))}
              </select>
              <p className="mt-1 text-meta text-ink-secondary" data-testid="account-description">
                {account ? account.description : "科目の説明を取得できません。"}
              </p>
              <p className="text-meta text-ink-muted">AI 推奨: 推奨未確定（提出後に判定）</p>
            </div>
          </div>
        </section>

        {/* 2. 領収書と明細 */}
        <section aria-labelledby="apply-receipt">
          <h2 id="apply-receipt" className="section-label">
            2. 領収書の添付と明細
          </h2>

          <div className="panel">
            <div className="flex flex-wrap items-center gap-2">
              <label className="btn-secondary cursor-pointer" htmlFor="apply-file">
                <FileUp
                  aria-hidden="true"
                  size={tokens.icon.sizeSmall}
                  strokeWidth={tokens.icon.strokeWidth}
                />
                {uploading ? "アップロードしています" : "原本をアップロード"}
              </label>
              <input
                id="apply-file"
                type="file"
                accept="image/jpeg,image/png,application/pdf"
                className="sr-only"
                disabled={uploading}
                onChange={(event) => {
                  const file = event.target.files?.[0] ?? null;
                  event.target.value = "";
                  void handleUpload(file);
                }}
              />
              <span className="text-meta text-ink-muted">
                JPEG / PNG / PDF・6MB 以下。モック OCR の結果には「デモデータ」ラベルを付けます。
              </span>
            </div>

            {uploadError ? (
              <div
                role="alert"
                className="mt-3 rounded-card border border-danger-border bg-danger-surface p-3"
                data-testid="upload-error"
              >
                <p className="text-caption font-medium text-danger">
                  原本を受け付けられませんでした
                </p>
                <p className="mt-1 text-caption text-ink-secondary">{uploadError.message}</p>
                {uploadError.details.length > 0 ? (
                  <ul className="mt-1 flex flex-col gap-1 text-meta text-ink-secondary">
                    {uploadError.details.map((detail, index) => (
                      <li key={`upload-detail-${index}`}>{describeDetail(detail)}</li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : null}

            {receiptDeleteError ? (
              <div
                role="alert"
                className="mt-3 rounded-card border border-danger-border bg-danger-surface p-3"
              >
                <p className="text-caption font-medium text-danger">原本を取り消せませんでした</p>
                <p className="mt-1 text-caption text-ink-secondary">{receiptDeleteError.message}</p>
              </div>
            ) : null}

            {receipts.length === 0 ? (
              <p className="mt-3 text-caption text-ink-muted">
                原本はまだ添付されていません。原本なしの明細は R-1 で不合格になります。
              </p>
            ) : (
              <ul className="mt-3 flex flex-col gap-3">
                {receipts.map((entry) => (
                  <li key={entry.meta.id} className="rounded-card border border-hairline p-3">
                    <div className="flex flex-wrap items-center justify-end gap-1">
                      {pendingDeleteReceiptId === entry.meta.id ? (
                        <>
                          <span className="text-meta text-ink-secondary">
                            この原本を取り消しますか？
                          </span>
                          <button
                            type="button"
                            className="btn-quiet"
                            onClick={() => void deleteUploadedReceipt(entry.meta.id)}
                            disabled={deletingReceiptId === entry.meta.id}
                          >
                            {deletingReceiptId === entry.meta.id ? "取り消し中…" : "取り消す"}
                          </button>
                          <button
                            type="button"
                            className="btn-quiet"
                            onClick={() => setPendingDeleteReceiptId(null)}
                          >
                            やめる
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="btn-quiet"
                          onClick={() => {
                            setPendingDeleteReceiptId(entry.meta.id);
                            setReceiptDeleteError(null);
                          }}
                          aria-label="この原本を取り消す"
                        >
                          <Trash2
                            aria-hidden="true"
                            size={tokens.icon.sizeSmall}
                            strokeWidth={tokens.icon.strokeWidth}
                          />
                          原本を取り消す
                        </button>
                      )}
                    </div>
                    <ReceiptViewer
                      receipt={entry.meta}
                      previewUrl={entry.previewUrl}
                      open={openReceiptId === entry.meta.id}
                      onOpen={() => setOpenReceiptId(entry.meta.id)}
                      onClose={() => setOpenReceiptId(null)}
                    />
                    {entry.detected ? (
                      <div className="mt-2 rounded-control bg-surface-raised p-2">
                        <p className="flex items-center gap-1 text-meta text-ink-secondary">
                          <CheckCircle2
                            aria-hidden="true"
                            size={tokens.icon.sizeSmall}
                            strokeWidth={tokens.icon.strokeWidth}
                            style={{ color: tokens.semantic.green.dot }}
                          />
                          デモデータ（モック OCR・{entry.detected.ocr_version}・信頼度{" "}
                          {entry.detected.ocr_confidence.toFixed(1)}）
                        </p>
                        <p className="mt-1 whitespace-pre-line break-all text-meta text-ink-secondary">
                          {entry.detected.masked_ocr_text}
                        </p>
                        <p className="mt-1 text-meta text-ink-muted">
                          SHA-256 {formatHash(entry.meta.sha256, 16)}・{entry.fileName}
                        </p>
                      </div>
                    ) : (
                      <p className="mt-2 text-meta text-ink-muted">
                        既存の原本を再利用しました（OCR の再表示はありません）。
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="mt-4 flex flex-col gap-3">
            {items.map((item, index) => (
              <div
                key={item.localId}
                className={
                  itemHasBlocking(index)
                    ? "panel border-danger-border"
                    : "panel"
                }
                data-testid={`item-${index}`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-body font-medium text-ink tabular-nums">
                    明細 {formatCount(index + 1)}
                    {item.receipt_file_id === null ? (
                      <span className="ml-2 text-meta text-danger">原本が未添付です</span>
                    ) : null}
                  </h3>
                  <div className="flex items-center gap-1">
                    <label className="field-label mb-0" htmlFor={`item-receipt-${item.localId}`}>
                      添付原本
                    </label>
                    <select
                      id={`item-receipt-${item.localId}`}
                      className="field-input w-24"
                      value={item.receipt_file_id ?? ""}
                      onChange={(event) =>
                        updateItem(item.localId, {
                          receipt_file_id: event.target.value ? Number(event.target.value) : null,
                        })
                      }
                    >
                      <option value="">未添付</option>
                      {receipts.map((entry) => (
                        <option key={entry.meta.id} value={entry.meta.id}>
                          #{entry.meta.id}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="btn-quiet"
                      onClick={() => removeItem(item.localId)}
                      disabled={items.length <= 1}
                      aria-label={`明細 ${index + 1} を削除`}
                    >
                      <Trash2
                        aria-hidden="true"
                        size={tokens.icon.sizeSmall}
                        strokeWidth={tokens.icon.strokeWidth}
                      />
                      削除
                    </button>
                  </div>
                </div>

                <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  <div>
                    <label className="field-label" htmlFor={`item-kind-${item.localId}`}>
                      種別
                    </label>
                    <select
                      id={`item-kind-${item.localId}`}
                      className="field-input"
                      value={item.item_kind}
                      onChange={(event) =>
                        updateItem(item.localId, { item_kind: event.target.value as ItemKind })
                      }
                    >
                      {ITEM_KIND_OPTIONS.map((option) => (
                        <option key={option.value} value={option.value}>
                          {option.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-vendor-${item.localId}`}>
                      支払先
                    </label>
                    <input
                      id={`item-vendor-${item.localId}`}
                      className={
                        itemInvalid(index, "vendor_name")
                          ? "field-input border-danger-border"
                          : "field-input"
                      }
                      aria-invalid={itemInvalid(index, "vendor_name")}
                      value={item.vendor_name}
                      maxLength={200}
                      onChange={(event) =>
                        updateItem(item.localId, { vendor_name: event.target.value })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-date-${item.localId}`}>
                      発行日
                    </label>
                    <input
                      id={`item-date-${item.localId}`}
                      type="date"
                      className={
                        itemInvalid(index, "receipt_date")
                          ? "field-input border-danger-border"
                          : "field-input"
                      }
                      aria-invalid={itemInvalid(index, "receipt_date")}
                      value={item.receipt_date}
                      onChange={(event) =>
                        updateItem(item.localId, { receipt_date: event.target.value })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-excl-${item.localId}`}>
                      税抜金額
                    </label>
                    <input
                      id={`item-excl-${item.localId}`}
                      type="number"
                      min={0}
                      className={
                        itemInvalid(index, "amount_excl_tax")
                          ? "field-input border-danger-border"
                          : "field-input"
                      }
                      aria-invalid={itemInvalid(index, "amount_excl_tax")}
                      value={item.amount_excl_tax}
                      onChange={(event) =>
                        updateItem(item.localId, { amount_excl_tax: toAmount(event.target.value) })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-tax-${item.localId}`}>
                      消費税
                    </label>
                    <input
                      id={`item-tax-${item.localId}`}
                      type="number"
                      min={0}
                      className={
                        itemInvalid(index, "tax_amount")
                          ? "field-input border-danger-border"
                          : "field-input"
                      }
                      aria-invalid={itemInvalid(index, "tax_amount")}
                      value={item.tax_amount}
                      onChange={(event) =>
                        updateItem(item.localId, { tax_amount: toAmount(event.target.value) })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-incl-${item.localId}`}>
                      税込金額
                    </label>
                    <input
                      id={`item-incl-${item.localId}`}
                      type="number"
                      min={0}
                      className={
                        itemInvalid(index, "amount_incl_tax")
                          ? "field-input border-danger-border"
                          : "field-input"
                      }
                      aria-invalid={itemInvalid(index, "amount_incl_tax")}
                      value={item.amount_incl_tax}
                      onChange={(event) =>
                        updateItem(item.localId, { amount_incl_tax: toAmount(event.target.value) })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-rate-${item.localId}`}>
                      税率
                    </label>
                    <select
                      id={`item-rate-${item.localId}`}
                      className="field-input"
                      value={item.tax_rate}
                      onChange={(event) =>
                        updateItem(item.localId, {
                          tax_rate: Number(event.target.value) === 8 ? 8 : 10,
                        })
                      }
                    >
                      <option value={10}>10%</option>
                      <option value={8}>8%</option>
                    </select>
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-t-${item.localId}`}>
                      T 番号（T + 13 桁）
                    </label>
                    <input
                      id={`item-t-${item.localId}`}
                      className={
                        itemInvalid(index, "invoice_t_number")
                          ? "field-input border-danger-border"
                          : "field-input"
                      }
                      aria-invalid={itemInvalid(index, "invoice_t_number")}
                      value={item.invoice_t_number ?? ""}
                      maxLength={14}
                      onChange={(event) =>
                        updateItem(item.localId, {
                          invoice_t_number: event.target.value || null,
                        })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-invoice-${item.localId}`}>
                      T 番号の照合（モック）
                    </label>
                    <select
                      id={`item-invoice-${item.localId}`}
                      className="field-input"
                      value={
                        item.is_invoice_valid === null
                          ? "unknown"
                          : item.is_invoice_valid
                            ? "valid"
                            : "invalid"
                      }
                      onChange={(event) =>
                        updateItem(item.localId, {
                          is_invoice_valid:
                            event.target.value === "unknown"
                              ? null
                              : event.target.value === "valid",
                        })
                      }
                    >
                      <option value="unknown">未照合</option>
                      <option value="valid">有効（モック）</option>
                      <option value="invalid">無効（モック）</option>
                    </select>
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-stay-${item.localId}`}>
                      宿泊開始日（宿泊のみ）
                    </label>
                    <input
                      id={`item-stay-${item.localId}`}
                      type="date"
                      className="field-input"
                      value={item.stay_start_date ?? ""}
                      onChange={(event) =>
                        updateItem(item.localId, {
                          stay_start_date: event.target.value || null,
                        })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-nights-${item.localId}`}>
                      泊数（宿泊のみ）
                    </label>
                    <input
                      id={`item-nights-${item.localId}`}
                      type="number"
                      min={0}
                      max={365}
                      className={
                        itemInvalid(index, "nights")
                          ? "field-input border-danger-border"
                          : "field-input"
                      }
                      aria-invalid={itemInvalid(index, "nights")}
                      value={item.nights ?? ""}
                      onChange={(event) =>
                        updateItem(item.localId, {
                          nights: event.target.value ? Number(event.target.value) : null,
                        })
                      }
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor={`item-breakfast-${item.localId}`}>
                      朝食代（宿泊のみ）
                    </label>
                    <input
                      id={`item-breakfast-${item.localId}`}
                      type="number"
                      min={0}
                      className={
                        itemInvalid(index, "meal_breakfast_amount")
                          ? "field-input border-danger-border"
                          : "field-input"
                      }
                      aria-invalid={itemInvalid(index, "meal_breakfast_amount")}
                      value={item.meal_breakfast_amount ?? ""}
                      onChange={(event) =>
                        updateItem(item.localId, {
                          meal_breakfast_amount: event.target.value
                            ? Number(event.target.value)
                            : null,
                        })
                      }
                    />
                  </div>
                  <div className="flex items-end">
                    <label className="flex min-h-row-default items-center gap-2 text-caption text-ink-secondary">
                      <input
                        type="checkbox"
                        checked={item.is_transitional_80}
                        onChange={(event) =>
                          updateItem(item.localId, {
                            is_transitional_80: event.target.checked,
                          })
                        }
                      />
                      80% 経過措置を使う
                    </label>
                  </div>
                </div>
              </div>
            ))}

            <div>
              <button type="button" className="btn-quiet" onClick={addItem}>
                <Plus
                  aria-hidden="true"
                  size={tokens.icon.sizeSmall}
                  strokeWidth={tokens.icon.strokeWidth}
                />
                明細を追加
              </button>
            </div>
          </div>
        </section>

        {/* 3. 使途・同席者 */}
        <section aria-labelledby="apply-purpose">
          <h2 id="apply-purpose" className="section-label">
            3. 使途・同席者
          </h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="sm:col-span-2">
              <label className="field-label" htmlFor="apply-purpose-text">
                使途（何のための経費か）
              </label>
              <textarea
                id="apply-purpose-text"
                className={
                  topInvalid("purpose_text")
                    ? "field-input h-auto border-danger-border py-2"
                    : "field-input h-auto py-2"
                }
                aria-invalid={topInvalid("purpose_text")}
                value={purpose}
                maxLength={2000}
                rows={3}
                onChange={(event) => {
                  setPurpose(event.target.value);
                  markDirty();
                }}
                placeholder="例: 新規開発チームとの東京出張。客先での打合せと宿泊を伴う。"
              />
              <p className="mt-1 text-meta text-ink-muted">
                個人名・連絡先は保存時にマスクされます。画面にはマスク後の値だけを表示します。
              </p>
            </div>
            <div>
              <label className="field-label" htmlFor="apply-internal">
                社内の人数
              </label>
              <input
                id="apply-internal"
                type="number"
                min={0}
                max={999}
                className={
                  topInvalid("attendees.internal")
                    ? "field-input border-danger-border"
                    : "field-input"
                }
                aria-invalid={topInvalid("attendees.internal")}
                value={internalCount}
                onChange={(event) => {
                  setInternalCount(event.target.value);
                  markDirty();
                }}
              />
            </div>
            <div>
              <label className="field-label" htmlFor="apply-external">
                社外の人数
              </label>
              <input
                id="apply-external"
                type="number"
                min={0}
                max={999}
                className={
                  topInvalid("attendees.external")
                    ? "field-input border-danger-border"
                    : "field-input"
                }
                aria-invalid={topInvalid("attendees.external")}
                value={externalCount}
                onChange={(event) => {
                  setExternalCount(event.target.value);
                  markDirty();
                }}
              />
            </div>
            <div className="sm:col-span-2">
              <label className="field-label" htmlFor="apply-companies">
                社外の会社名（複数は「、」区切り）
              </label>
              <input
                id="apply-companies"
                className={
                  topInvalid("attendees.external_companies")
                    ? "field-input border-danger-border"
                    : "field-input"
                }
                aria-invalid={topInvalid("attendees.external_companies")}
                value={companiesText}
                onChange={(event) => {
                  setCompaniesText(event.target.value);
                  markDirty();
                }}
                placeholder="例: 株式会社サンプル商事"
              />
              <p className="mt-1 text-meta text-ink-muted">
                社外の人数が 1 名以上なら会社名が必須です（R-3）。個人名は入力しません。
              </p>
            </div>
          </div>
        </section>

        {/* 4. 確認と提出 */}
        <section aria-labelledby="apply-check">
          <h2 id="apply-check" className="section-label">
            4. 確認と提出
          </h2>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn-secondary"
              onClick={() => {
                void runPrecheck();
              }}
              disabled={checking || runId !== null}
              data-testid="precheck-button"
            >
              {checking ? "チェックしています" : "AI 事前チェック"}
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={() => {
                void handleSubmit();
              }}
              disabled={
                submitting ||
                busyPipeline ||
                (claim !== null && claim.status !== "DRAFT")
              }
              data-testid="submit-button"
            >
              <Send
                aria-hidden="true"
                size={tokens.icon.sizeSmall}
                strokeWidth={tokens.icon.strokeWidth}
              />
              {submitting ? "提出しています" : "提出"}
            </button>
            <span className="text-meta text-ink-muted">
              提出すると非同期で AI が判定します（受付はすぐに返ります）。
            </span>
          </div>

          <div className="mt-4 flex flex-col gap-4">
            <PrecheckInline
              result={precheck}
              stale={precheckStale}
              error={precheckError}
              onRetry={() => {
                setPrecheckError(null);
                void runPrecheck();
              }}
            />

            {runId !== null ? (
              <PipelineProgress run={run} elapsedSeconds={elapsedSeconds} pollError={pollError} />
            ) : null}

            {resultClaim ? (
              <ResultSummaryCard
                heading="提出後の判定結果"
                status={resultClaim.status}
                triageTier={resultClaim.triage_tier}
                confidenceScore={resultClaim.confidence_score}
                totalAmount={resultClaim.total_amount}
                selectedAccountCode={resultClaim.selected_account_code}
                recommendedAccountCode={resultClaim.recommended_account_code}
                accountMatched={resultClaim.account_matched}
                aiReasoningSummary={resultClaim.ai_reasoning_summary}
                returnGuidanceText={resultClaim.return_guidance_text}
                statusDetail={resultClaim.status_detail}
                claimHref={`/claims/${resultClaim.id}`}
              />
            ) : null}
          </div>
        </section>
      </div>
    </div>
  );
}

/* ==========================================================================
 * 小さなヘルパ（画面内の入力変換）
 * ========================================================================== */

function toAmount(value: number | string): number {
  const parsed = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) return 0;
  return Math.round(parsed);
}

function toNullableNumber(value: number | string | null): number | null {
  if (value === null) return null;
  if (typeof value === "string" && value.trim() === "") return null;
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function splitList(value: string): string[] {
  return value
    .split(/[、,]/)
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
}

function describeDetail(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (typeof detail === "object" && detail !== null) {
    const record = detail as Record<string, unknown>;
    const message = typeof record.message === "string" ? record.message : null;
    const type = typeof record.type === "string" ? record.type : null;
    if (message) return message;
    if (type) return type;
  }
  return "理由の詳細を取得できませんでした。";
}
