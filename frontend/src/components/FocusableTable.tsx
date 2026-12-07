"use client";

/**
 * キーボードで行を移動できる表（設計書 §7.6「全画面で Tab 順・フォーカリング（2px リング）」、
 * §7.0「表の行はヘッダ・値使用中・選択・キーボードフォーカスがそれぞれ判別できる」）。
 *
 * - ↑/↓/Home/End で行を移動し、Enter / Space で開く（`onActivate`）。
 * - 選択は `aria-selected` で示し、フォーカスリングは `globals.css` の `:focus-visible`（2px）に従う。
 * - 行の中にコピーなどの操作要素を置ける（クリックが行選択に吸われないようにする）。
 * - 展開行（`renderExpanded`）は選択行の直下に 1 行だけ描く。
 */

import { useRef, type ReactNode } from "react";

export type FocusableColumn<T> = {
  key: string;
  header: string;
  align?: "left" | "right";
  /** セルの描画。金額・件数は呼び出し側で `tabular-nums` を付ける（§7.0） */
  render: (row: T) => ReactNode;
};

export type FocusableTableProps<T> = {
  ariaLabel: string;
  columns: readonly FocusableColumn<T>[];
  rows: readonly T[];
  rowKey: (row: T) => string;
  selectedKey?: string | null;
  onSelect?: (row: T) => void;
  onActivate?: (row: T) => void;
  expandedKey?: string | null;
  renderExpanded?: (row: T) => ReactNode;
  emptyMessage?: string;
};

export function FocusableTable<T>({
  ariaLabel,
  columns,
  rows,
  rowKey,
  selectedKey = null,
  onSelect,
  onActivate,
  expandedKey = null,
  renderExpanded,
  emptyMessage = "表示できる行はありません。",
}: FocusableTableProps<T>) {
  const rowRefs = useRef<Array<HTMLTableRowElement | null>>([]);

  const focusAt = (index: number): void => {
    const row = rows[index];
    if (!row) return;
    onSelect?.(row);
    // 選択の再描画後にフォーカスを移す（同じタイミングで focus すると行がまだ古い）
    requestAnimationFrame(() => {
      rowRefs.current[index]?.focus();
    });
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTableRowElement>, index: number): void => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusAt(Math.min(rows.length - 1, index + 1));
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      focusAt(Math.max(0, index - 1));
      return;
    }
    if (event.key === "Home") {
      event.preventDefault();
      focusAt(0);
      return;
    }
    if (event.key === "End") {
      event.preventDefault();
      focusAt(rows.length - 1);
      return;
    }
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      const row = rows[index];
      if (row) onActivate?.(row);
    }
  };

  return (
    <div className="overflow-x-auto">
      <table aria-label={ariaLabel}>
        <thead>
          <tr>
            {columns.map((column) => (
              <th
                key={column.key}
                scope="col"
                className={column.align === "right" ? "text-right" : undefined}
              >
                {column.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={columns.length} className="text-caption text-ink-muted">
                {emptyMessage}
              </td>
            </tr>
          ) : null}
          {rows.map((row, index) => {
            const key = rowKey(row);
            const selected = key === selectedKey;
            const expanded = key === expandedKey && renderExpanded !== undefined;
            return (
              <FragmentRow key={key}>
                <tr
                  ref={(element) => {
                    rowRefs.current[index] = element;
                  }}
                  aria-selected={selected}
                  tabIndex={selected || (selectedKey === null && index === 0) ? 0 : -1}
                  className={
                    selected
                      ? "bg-surface-selected"
                      : "hover:bg-surface-raised"
                  }
                  onClick={(event) => {
                    if (
                      event.target instanceof Element &&
                      event.target.closest("button, a, input, textarea, select, label")
                    ) {
                      return;
                    }
                    onSelect?.(row);
                  }}
                  onKeyDown={(event) => handleKeyDown(event, index)}
                >
                  {columns.map((column) => (
                    <td
                      key={column.key}
                      className={column.align === "right" ? "text-right" : undefined}
                    >
                      {column.render(row)}
                    </td>
                  ))}
                </tr>
                {expanded ? (
                  <tr>
                    <td colSpan={columns.length} className="bg-surface-raised">
                      {renderExpanded(row)}
                    </td>
                  </tr>
                ) : null}
              </FragmentRow>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** `<tbody>` の中で「行 + 展開行」を 1 つの key でまとめるための断片。 */
function FragmentRow({ children }: { children: ReactNode }) {
  return <>{children}</>;
}

/** 選択行のインデックス（親が「次はどれか」を決めるときに使う）。 */
export function nextRowKey<T>(
  rows: readonly T[],
  rowKey: (row: T) => string,
  selectedKey: string | null,
  delta: number,
): string | null {
  if (rows.length === 0) return null;
  const index = rows.findIndex((row) => rowKey(row) === selectedKey);
  const base = index < 0 ? 0 : index;
  const next = Math.min(rows.length - 1, Math.max(0, base + delta));
  const row = rows[next];
  return row ? rowKey(row) : null;
}

/** 現在位置の補助（表の外に置くキーボード操作の説明に使う）。 */
export const FOCUSABLE_TABLE_KEYS_HELP =
  "↑/↓ で行を移動、Enter で詳細を開きます。フォーカスは 2px のリングで表示します。";
