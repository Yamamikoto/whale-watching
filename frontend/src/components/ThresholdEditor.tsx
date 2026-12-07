"use client";

/**
 * 閾値チューニング（設計書 §7.4「スライダーでなく**数値入力 + 現在値 + 変更後の影響レンジ**
 * （「この 2 件の伝票が Green に変わります」）で提示。変更は ADMIN のみ（§6.10）、
 * 変更履歴（`thresholds_audit`）を同じ画面に時系列で出す」。§7.7 の `ThresholdEditor`）。
 *
 - 値の正は `system_configs`（§4.14）。範囲外は 400 で黙って丸めない（§4.14）ので、
 *   範囲は画面側でも示し、送信はサーバに任せる（画面で黙って直さない）。
 */

import { useState } from "react";

import { formatDateTime } from "@/lib/format";
import { roleLabel } from "./SideNav";

export type ThresholdItem = {
  key: string;
  value: string;
  valueType: string;
  allowedMin: string | null;
  allowedMax: string | null;
  description: string | null;
  updatedAt: string | null;
  updatedBy: string | null;
};

export type ThresholdHistoryItem = {
  id: number;
  configKey: string;
  oldValue: string | null;
  newValue: string;
  effectiveFrom: string;
  updatedBy: string | null;
  comment: string | null;
  createdAt: string;
};

export type ThresholdEditorProps = {
  items: readonly ThresholdItem[];
  history: readonly ThresholdHistoryItem[];
  /** 変更できるのは ADMIN のみ（§6.10「経理が自分で閾値を上げる運用を認めない」） */
  canEdit: boolean;
  actorRoleCode: string | null;
  /** 送信（`PUT /configs/thresholds` の本文を作る） */
  onSubmit: (
    changes: Record<string, string>,
    comment: string,
  ) => Promise<{ ok: boolean; message: string }>;
  /** 変更後の影響レンジ（ページ側が伝票スコアから計算する。取れないときは null を返す） */
  impactFor?: (key: string, candidate: string) => string | null;
};

export function ThresholdEditor({
  items,
  history,
  canEdit,
  actorRoleCode,
  onSubmit,
  impactFor,
}: ThresholdEditorProps) {
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [comment, setComment] = useState("");
  const [notice, setNotice] = useState<{ ok: boolean; message: string } | null>(
    null,
  );
  const [sending, setSending] = useState(false);

  const changes = Object.fromEntries(
    Object.entries(draft).filter(
      ([key, value]) => value !== "" && value !== originalFor(items, key),
    ),
  );
  const hasChanges = Object.keys(changes).length > 0;

  return (
    <section className="panel-raised" aria-labelledby="threshold-title">
      <h2 id="threshold-title" className="text-subhead font-medium text-ink">
        閾値チューニング
      </h2>
      <p className="mt-1 text-caption text-ink-secondary">
        変更は管理者のみです。経理が自分の閾値を上げる運用は認めません（§6.10）。
        変更は `thresholds_audit` と監査ログの両方に残ります。
      </p>

      {!canEdit ? (
        <p className="mt-2 text-caption text-warning">
          ロール {roleLabel(actorRoleCode ?? "")} は変更できません（現在値の閲覧のみ）。
        </p>
      ) : null}

      <form
        className="mt-4 flex flex-col gap-3"
        onSubmit={async (event) => {
          event.preventDefault();
          setSending(true);
          const result = await onSubmit(changes, comment);
          setSending(false);
          setNotice(result);
          if (result.ok) {
            setDraft({});
            setComment("");
          }
        }}
      >
        <div className="overflow-x-auto">
          <table>
            <caption className="sr-only">運用値の変更</caption>
          <thead>
            <tr>
              <th scope="col">設定キー</th>
              <th scope="col">現在値</th>
              <th scope="col">新しい値</th>
              <th scope="col">変更後の影響レンジ</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const candidate = draft[item.key] ?? "";
              const impact = impactFor?.(item.key, candidate) ?? null;
              return (
                <tr key={item.key}>
                  <th scope="row" className="font-medium text-ink">
                    <span className="mono">{item.key}</span>
                    {item.description ? (
                      <p className="mt-1 font-normal text-ink-muted">
                        {item.description}
                      </p>
                    ) : null}
                  </th>
                  <td className="tabular-nums">
                    {item.value}
                    <p className="text-meta text-ink-muted">
                      {item.allowedMin || item.allowedMax
                        ? `変更可能な範囲 ${item.allowedMin ?? "下限なし"} 〜 ${
                            item.allowedMax ?? "上限なし"
                          }`
                        : "範囲の指定なし"}
                    </p>
                    {item.updatedAt ? (
                      <p className="text-meta text-ink-muted">
                        最終更新 {formatDateTime(item.updatedAt)}
                        {item.updatedBy ? ` / ${item.updatedBy}` : ""}
                      </p>
                    ) : null}
                  </td>
                  <td>
                    <label className="sr-only" htmlFor={`threshold-${item.key}`}>
                      {`${item.key} の新しい値`}
                    </label>
                    <input
                      id={`threshold-${item.key}`}
                      className="field-input tabular-nums"
                      inputMode={item.valueType === "float" ? "decimal" : "numeric"}
                      value={candidate}
                      disabled={!canEdit}
                      placeholder={item.value}
                      onChange={(event) =>
                        setDraft((current) => ({
                          ...current,
                          [item.key]: event.target.value,
                        }))
                      }
                    />
                  </td>
                  <td className="text-caption text-ink-secondary">
                    {impact ?? "まだ変更されていません"}
                  </td>
                </tr>
              );
            })}
          </tbody>
          </table>
        </div>

        <div className="flex flex-col gap-1">
          <label className="field-label" htmlFor="threshold-comment">
            変更理由（監査の comment に残ります。任意）
          </label>
          <textarea
            id="threshold-comment"
            className="field-input min-h-row-default py-2"
            value={comment}
            disabled={!canEdit}
            maxLength={500}
            onChange={(event) => setComment(event.target.value)}
          />
        </div>

        <div className="flex items-center gap-1">
          <button
            type="submit"
            className="btn-primary"
            disabled={!canEdit || !hasChanges || sending}
          >
            {sending ? "送信しています" : "変更する"}
          </button>
          {notice ? (
            <p
              role="status"
              className={
                notice.ok
                  ? "text-caption text-success"
                  : "text-caption text-danger"
              }
            >
              {notice.message}
            </p>
          ) : null}
        </div>
      </form>

      <div className="mt-6">
        <h3 className="text-body font-medium text-ink">変更履歴</h3>
        {history.length === 0 ? (
          <p className="mt-1 text-caption text-ink-muted">
            変更履歴はまだありません（対象 0 件）。
          </p>
        ) : (
          <ol className="mt-2 flex flex-col gap-1">
            {history.map((row) => (
              <li
                key={row.id}
                className="rounded-control border border-hairline p-3"
              >
                <p className="text-caption text-ink">
                  <span className="mono">{row.configKey}</span>{" "}
                  <span className="tabular-nums">
                    {row.oldValue ?? "—"} → {row.newValue}
                  </span>
                </p>
                <p className="text-meta text-ink-muted">
                  {formatDateTime(row.createdAt)} 実行
                  {row.updatedBy ? ` / ${row.updatedBy}` : ""}・適用{" "}
                  {formatDateTime(row.effectiveFrom)}
                </p>
                {row.comment ? (
                  <p className="mt-1 text-caption text-ink-secondary">
                    {row.comment}
                  </p>
                ) : null}
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}

function originalFor(
  items: readonly ThresholdItem[],
  key: string,
): string | undefined {
  return items.find((item) => item.key === key)?.value;
}
