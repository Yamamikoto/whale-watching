/**
 * 数値・日付の整形（設計書 §7.0「数値フォーマット」）。
 *
 * 方針:
 * - 日本円は `¥12,340`（小数なし）・件数は `1,234`・日付は `YYYY-MM-DD HH:MM`（JST）。
 * - **フォーマットを一画面内で変えない**（§7.0）ので、整形はすべてこのファイルに集約する（§7.7）。
 * - サーバ応答（UTC の ISO 文字列）をそのまま出さず、必ず JST に変換して出す（§6.9 NFR-T1 と同じ境界）。
 * - 値が計算できないものは 0 や空を作らず「—」を出す（§7.4「見せかけの数値を作らない」）。
 */

/**
 * 金額・件数・日数を揃えるクラス（§7.0「`tabular-nums` で金額・件数・日付を揃える」）。
 * §8.2 S4 の検査は、このクラスが数値を含む要素に付いているかを見る。
 */
export const tabularNumsClass = "tabular-nums";

/** 数値を含む要素で使うスタイル指定（トークンの `font-variant-numeric` を集約して返す）。 */
export const tabularNumsStyle = {
  fontVariantNumeric: "tabular-nums",
} as const;

/** 値が取れないときの一貫した空表記（§7.0・§7.2「未作成なら `—`」）。 */
export const EMPTY_VALUE = "—";

const JST_TIME_ZONE = "Asia/Tokyo";

/** 数値の桁区切り（`1,234`）。丸めはしない（表示桁の切り捨てだけ行う）。 */
export function formatCount(value: number): string {
  return new Intl.NumberFormat("ja-JP", { maximumFractionDigits: 0 }).format(
    value,
  );
}

/** 日本円（小数なし・`¥12,340`）。 */
export function formatYen(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return EMPTY_VALUE;
  }
  return `¥${formatCount(Math.round(value))}`;
}

/** 件数（`1,234 件`）。 */
export function formatCountWithUnit(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return EMPTY_VALUE;
  }
  return `${formatCount(value)} 件`;
}

/**
 * レートを `92.9%` のように表す（§8.3 の検算と同じ 1 桁表示。割れないため 0 を作らない）。
 * `value` は 0〜1 の比率（KpiMetric の `value` と同じ形）を想定する。
 */
export function formatRate(
  value: number | null | undefined,
  options: { digits?: number } = {},
): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return EMPTY_VALUE;
  }
  const digits = options.digits ?? 1;
  return `${(value * 100).toFixed(digits)}%`;
}

/** 回数（`0.03 回`）。§8.3 の平均往復回数のような小数値を表す。 */
export function formatRounds(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return EMPTY_VALUE;
  }
  return `${value.toFixed(2)} 回`;
}

/** 目標の表記（`以上 85%` / `以下 15%`）。§7.4 の比較対象として常に書く。 */
export function formatTarget(
  operator: string,
  value: number,
  unit: "rate" | "rounds" = "rate",
): string {
  const label =
    operator === "<=" ? "以下" : operator === ">=" ? "以上" : `${operator}`;
  const shown = unit === "rate" ? formatRate(value) : `${value.toFixed(2)} 回`;
  return `${label} ${shown}`;
}

/** 表示のミリ秒（`340 ms` / `2.1 秒`。時間単位なので丸めてから出す）。 */
export function formatDurationMs(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return EMPTY_VALUE;
  }
  if (value < 1000) {
    return `${formatCount(value)} ms`;
  }
  return `${(value / 1000).toFixed(1)} 秒`;
}

/** タイムスタンプを JST の `YYYY-MM-DD HH:MM` に変換する（§7.0・§7.6）。 */
export function formatDateTime(
  value: string | Date | null | undefined,
): string {
  const parts = jstParts(value);
  if (!parts) return EMPTY_VALUE;
  return `${parts.date} ${parts.time}`;
}

/** JST の `YYYY-MM-DD` の日付だけ（§7.4 の期間見出し用）。 */
export function formatDate(value: string | Date | null | undefined): string {
  return jstParts(value)?.date ?? EMPTY_VALUE;
}

/** 期間の見出し（`2026-11-01 〜 2026-11-30`。境界を 1 画面で揃える）。 */
export function formatDateRange(
  from: string | Date | null | undefined,
  to: string | Date | null | undefined,
): string {
  const start = formatDate(from);
  const end = formatDate(to);
  if (start === EMPTY_VALUE && end === EMPTY_VALUE) return EMPTY_VALUE;
  return `${start} 〜 ${end}`;
}

/** リロック解除までの秒数を「残り 4 分 30 秒」で出す（§5.8・§7.9）。 */
export function formatCountdown(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || seconds <= 0) {
    return "";
  }
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  if (minutes === 0) return `残り ${rest} 秒`;
  return rest === 0 ? `残り ${minutes} 分` : `残り ${minutes} 分 ${rest} 秒`;
}

/**
 * ハッシュの省略表示（§7.2「SHA-256 の先頭 16 桁」/ §7.4 の row_hash）。
 * 省略したことを `…` でなく語で書く（コピー対象は別に出せるようにする）。
 */
export function formatHash(value: string | null | undefined, head = 16): string {
  if (!value) return EMPTY_VALUE;
  if (value.length <= head) return value;
  return `${value.slice(0, head)}…`;
}

/** 空文字・null を UI の「—」に寄せる（§7.0 の空表記を統一する）。 */
export function formatOptional(
  value: string | number | null | undefined,
): string {
  if (value === null || value === undefined || value === "") return EMPTY_VALUE;
  return String(value);
}

/** スコア（`0.92`。§7.3 の AI スコアは % ではなく値そのものを扱うため桁数だけ揃える）。 */
export function formatScore(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return EMPTY_VALUE;
  }
  return value.toFixed(2);
}

/** JST に変換した `YYYY-MM-DD` と `HH:MM` をセットで返す（内部ヘルパ）。 */
function jstParts(value: string | Date | null | undefined):
  | { date: string; time: string }
  | null {
  if (value === null || value === undefined || value === "") return null;
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: JST_TIME_ZONE,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(date);
  const read = (type: Intl.DateTimeFormatPartTypes): string =>
    parts.find((part) => part.type === type)?.value ?? "";
  const dateText = `${read("year")}-${read("month")}-${read("day")}`;
  const timeText = `${read("hour")}:${read("minute")}`;
  if (dateText === "--") return null;
  return { date: dateText, time: timeText };
}

/** 整形ヘルパの一覧（§7.7「トリム・数値フォーマットは lib/format.ts に集約」）。 */
export const format = {
  count: formatCount,
  yen: formatYen,
  countWithUnit: formatCountWithUnit,
  rate: formatRate,
  rounds: formatRounds,
  target: formatTarget,
  durationMs: formatDurationMs,
  dateTime: formatDateTime,
  date: formatDate,
  dateRange: formatDateRange,
  countdown: formatCountdown,
  hash: formatHash,
  optional: formatOptional,
  score: formatScore,
  empty: EMPTY_VALUE,
  tabularClass: tabularNumsClass,
} as const;

export default format;
