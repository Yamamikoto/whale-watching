/**
 * Tailwind CSS 設定。
 *
 * 値はすべて `src/lib/design-tokens.ts` だけから読む（§7.7「各コンポーネントは design-tokens の値だけを参照する」）。
 * ここに色・余白・サイズ・フォントサイズを書かないことで、design-tokens が唯一の源を保つ。
 */

import type { Config } from "tailwindcss";

import {
  fontFamily,
  layout,
  radius,
  shadow,
  spaceScale,
  typeScale,
  uiColors,
} from "./src/lib/design-tokens";

/** トークンのスケールをそのまま Tailwind のスケールに写す（値の二重定義をしない）。 */
const asEntries = <T extends Record<string, string>>(source: T) =>
  Object.fromEntries(Object.entries(source) as [string, string][]);

const fontScaleEntries = Object.entries(typeScale).map(
  ([key, value]) =>
    [key, [value.size, { lineHeight: value.lineHeight }]] as [
      string,
      [string, { lineHeight: string }],
    ],
);

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    // デフォルトスケールは使わない（トークンの値だけを公開してハードコードを防ぐ）
    spacing: asEntries(spaceScale),
    fontSize: Object.fromEntries(fontScaleEntries),
    colors: asEntries(uiColors),
    borderRadius: asEntries(radius),
    boxShadow: asEntries(shadow),
    fontFamily: {
      sans: [fontFamily.sans],
      mono: [fontFamily.mono],
    },
    extend: {
      width: {
        sidebar: layout.sidebarWidth,
        "sidebar-collapsed": layout.sidebarWidthCollapsed,
        "icon-box": layout.iconBox,
      },
      height: {
        header: layout.headerHeight,
        "row-compact": layout.rowHeightCompact,
        "row-default": layout.rowHeightDefault,
        "main-chart": layout.mainChartMinHeight,
      },
      minWidth: {
        sidebar: layout.sidebarWidth,
      },
      minHeight: {
        "row-compact": layout.rowHeightCompact,
        "row-default": layout.rowHeightDefault,
        "main-chart": layout.mainChartMinHeight,
      },
      maxWidth: {
        content: layout.contentMaxWidth,
      },
      transitionDuration: {
        fast: "120ms",
        hover: "160ms",
        skeleton: "150ms",
      },
      transitionTimingFunction: {
        quiet: "cubic-bezier(0.22, 1, 0.36, 1)",
      },
    },
  },
  plugins: [],
};

export default config;
