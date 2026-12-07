/**
 * デザイントークン（設計書 §7.0 / §7.1 の値だけを持つ唯一の源）。
 *
 * 値の出所:
 * - `.agents/skills/unslop/references/tokens.md`（4px スケール / graphite ramp / radius / タイポスケール）
 * - 設計書 §7.0 の表（アクセントブルー 1 色・状態色の文字指定・角張さ・数値フォーマット）
 * - 設計書 §7.1（World: 帳簿と検収の机 = graphite ramp + 署名インクの青 1 色）
 *
 * 他ファイルはこの値を参照するだけで、色・余白・角丸・フォントサイズをハードコードしない。
 * Tailwind はこのファイルを `tailwind.config.ts` 経由で読む（§7.7「各コンポーネントは design-tokens の値だけ参照」。
 */

/* ==========================================================================
 * 1. スページング（4px スケール。画面のリズムは 8px 基本 / 4px はコントロール内のみ）
 * ========================================================================== */

/** 4px スケールの目盛（tokens.md の 4,8,12,16,20,24,32,40,48,64,80,96 + 行高 36/44）。 */
export const spaceScale = {
  0: "0px",
  px: "1px", // hairline 専用（スケール外。境界線にのみ使う）
  0.5: "2px", // フォーカスリング・ドット間隔など極細の調整のみ
  1: "4px",
  2: "8px",
  3: "12px",
  4: "16px",
  5: "20px",
  6: "24px",
  8: "32px",
  9: "36px", // コンパクト行の高さ
  10: "40px",
  11: "44px", // タッチ領域
  12: "48px",
  14: "56px", // ページャヘッダ
  16: "64px",
  20: "80px",
  24: "96px",
} as const;

/** 意味的に使う余白の名前（コンポーネント側はここを選ぶ）。 */
export const spacing = {
  controlInner: "1", // 4px: コロール内（アイコンとラベルの間）
  controlInnerWide: "2", // 8px
  rowGap: "1", // 4px: 行間（リスト行の密な間隔）
  groupGap: "3", // 12px: 関連する要素の間
  cardPad: "5", // 20px: カード内側（§7.0「カード 20〜24」）
  panelPad: "6", // 24px: パネル・ページ端（§7.0「ページ端 24〜32」）
  navPad: "4", // 16px: コンパクトパネル・サイドバー（§7.0）
  sectionLabelTop: "6", // 24px: セクションラベル上
  sectionGap: "8", // 32px: セクション間
  sectionGapLarge: "10", // 40px
} as const;

/** レイサイズの規定値（§7.0・§7.1・§7.7）。 */
export const layout = {
  sidebarWidth: "256px", // 240〜280 の範囲内（4px スケール 256）
  sidebarWidthCollapsed: "64px",
  pagePadding: "24px",
  pagePaddingWide: "32px",
  contentMaxWidth: "1440px",
  headerHeight: "56px",
  rowHeightCompact: "36px",
  rowHeightDefault: "44px",
  mainChartMinHeight: "320px", // 280〜360 の中央値（§7.0「280〜360」）
  iconBox: "16px", // アイコンのボックス幅を固定してラベル位置を揃える
} as const;

/* ==========================================================================
 * 2. カラー（graphite ramp / アクセント青 1 色 / 意味色）
 * ========================================================================== */

/** graphite ramp（tokens.md の light 側。面・枠線・テキストは中立）。 */
export const graphite = {
  page: "#fafafa",
  card: "#ffffff",
  raised: "#f4f4f5", // アクティブ行・インプットの surface step
  hairline: "rgba(23, 23, 23, 0.08)", // primary text の 8%
  hairlineStrong: "rgba(23, 23, 23, 0.16)",
  textPrimary: "#171717",
  textSecondary: "#525252",
  textMuted: "#737373", // メタ・キャプションのみ（本文には使わない）
} as const;

/**
 * アクセント（署名インクの青 1 色）。
 * 選択・主動作・重要数字のみに使う。白文字とのコントラストは 6.7:1（WCAG AA 4.5:1 を満たす）。
 * hover は「濃くする」（§7.0）。
 */
export const accent = {
  base: "#1d4ed8",
  hover: "#1e40af",
  pressed: "#1e3a8a",
  /** 選択面の tint（面としてのみ使う。テキストには使わない） */
  tint: "#eef4ff",
  /** アクセントの hairline（選択行の縁・フォーカスリング） */
  ring: "#1d4ed8",
  onAccent: "#ffffff",
} as const;

/**
 * 意味を持つ色（§7.0 の表どおり。装飾に流用しない）。
 * 面（soft）/ 境界（border）/ 文字（text）/ ドット（dot）を役割で持つ。
 */
export const semantic = {
  /** Green = 自動承認済 */
  green: {
    dot: "#16a34a",
    border: "#bbf7d0",
    soft: "#f0fdf4",
    text: "#166534",
  },
  /** Amber = 要確認（§7.0 の注記: tokens.md に無い 3 段階トリアージ用の拡張） */
  amber: {
    dot: "#d97706",
    border: "#fde68a",
    soft: "#fffbeb",
    text: "#b45309",
  },
  /** Red = 要精査 */
  red: {
    dot: "#dc2626",
    border: "#fecaca",
    soft: "#fef2f2",
    text: "#b91c1c",
  },
  /** Neutral = 情報（注意書きに赤を流用しない。§7.0） */
  neutral: {
    dot: "#64748b",
    border: "#e2e8f0",
    soft: "#f8fafc",
    text: "#475569",
  },
} as const;

/** 中立の影のみ（グロー・colored shadow は禁止。§7.0）。 */
export const shadow = {
  none: "none",
  hairline: "inset 0 0 0 1px rgba(23,23,23,0.08)",
  small: "0 1px 2px rgba(0,0,0,0.05)",
  floating: "0 8px 24px rgba(0,0,0,0.06)",
} as const;

/* ==========================================================================
 * 3. 角丸（ネステッド radius: 内部 = 外側 − 間隔。最小 4）
 * ========================================================================== */

export const radius = {
  tag: "4px",
  control: "8px",
  card: "12px",
  panel: "16px",
} as const;

/** ネステッドの規定（カード 12 + padding 20 → 内部 8。§7.0「内部 = 外側 − 間隔」）。 */
export const nestedRadius = {
  card: "8px",
  panel: "12px",
} as const;

/* ==========================================================================
 * 4. タイポグラフィ
 * ========================================================================== */

/**
 * UI 1 種 + 数字・メタに mono 1 種（§7.0「at most 1 partner」）。
 * Web フォントは読みにいかない（ビルド決定性のため）のでシステム側を使う。
 */
export const fontFamily = {
  sans: [
    "system-ui",
    "-apple-system",
    "Segoe UI",
    "Noto Sans JP",
    "Hiragino Kaku Gothic ProN",
    "Meiryo",
    "sans-serif",
  ].join(", "),
  mono: [
    "ui-monospace",
    "SFM Mono",
    "JetBrains Mono",
    "Noto Sans Mono",
    "Meiryo",
    "monospace",
  ].join(", "),
} as const;

/** タイポスケール（§7.0 の表より少数のみ。11px 未満を作らない。§7.6）。 */
export const typeScale = {
  meta: { size: "12px", lineHeight: "16px", weight: 400 },
  caption: { size: "13px", lineHeight: "20px", weight: 400 },
  body: { size: "14px", lineHeight: "20px", weight: 400 },
  "body-strong": { size: "14px", lineHeight: "20px", weight: 500 },
  nav: { size: "15px", lineHeight: "22px", weight: 500 },
  wordmark: { size: "16px", lineHeight: "20px", weight: 500 },
  subhead: { size: "18px", lineHeight: "28px", weight: 500 },
  figure: { size: "28px", lineHeight: "32px", weight: 500 },
  "page-title": { size: "30px", lineHeight: "36px", weight: 500 },
} as const;

/** 太さは 400 / 500（稀な強調のみ 600）。§7.0 700〜900 は使わない。 */
export const fontWeight = { regular: 400, medium: 500, semibold: 600 } as const;

/* ==========================================================================
 * 5. モーション（§7.0「transition-all 禁止」・名指しで指定する）
 * ========================================================================== */

export const motion = {
  ease: "cubic-bezier(0.22, 1, 0.36, 1)",
  durationFast: "120ms",
  durationHover: "160ms",
  durationSkeleton: "150ms", // §7.6「アニメは opacity のみ 150ms」
} as const;

/** lucide 統一（§7.0「1 サイズ（16 or 18px・stroke 1.5）」）。 */
export const icon = {
  sizeSmall: 16,
  sizeDefault: 18,
  strokeWidth: 1.5,
} as const;

/* ==========================================================================
 * 6. 画面ロール用の合成トークン（Tailwind のクラス名に写す名前）
 * ========================================================================== */

export const uiColors = {
  page: graphite.page,
  surface: graphite.card,
  "surface-raised": graphite.raised,
  "surface-selected": accent.tint,
  hairline: graphite.hairline,
  "hairline-strong": graphite.hairlineStrong,
  ink: graphite.textPrimary,
  "ink-secondary": graphite.textSecondary,
  "ink-muted": graphite.textMuted,
  "accent": accent.base,
  "accent-hover": accent.hover,
  "accent-pressed": accent.pressed,
  "accent-tint": accent.tint,
  "on-accent": accent.onAccent,
  "success": semantic.green.text,
  "success-surface": semantic.green.soft,
  "success-border": semantic.green.border,
  "success-dot": semantic.green.dot,
  "warning": semantic.amber.text,
  "warning-surface": semantic.amber.soft,
  "warning-border": semantic.amber.border,
  "warning-dot": semantic.amber.dot,
  "danger": semantic.red.text,
  "danger-surface": semantic.red.soft,
  "danger-border": semantic.red.border,
  "danger-dot": semantic.red.dot,
  "info": semantic.neutral.text,
  "info-surface": semantic.neutral.soft,
  "info-border": semantic.neutral.border,
  "info-dot": semantic.neutral.dot,
} as const;

/** 状態を意味色に対応させる（§7.0「amber は意味色なのでアクセントにしない」）。 */
export const stateTone = {
  positive: "success",
  caution: "warning",
  negative: "danger",
  neutral: "info",
} as const;

/** 画面で触るトークン一式（他ファイルはここを読む）。 */
export const tokens = {
  spaceScale,
  spacing,
  layout,
  graphite,
  accent,
  semantic,
  shadow,
  radius,
  nestedRadius,
  fontFamily,
  typeScale,
  fontWeight,
  motion,
  icon,
  uiColors,
  stateTone,
} as const;

export default tokens;
