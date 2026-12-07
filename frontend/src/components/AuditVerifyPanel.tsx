"use client";

/**
 * 改ざん検証パネル（設計書 §7.4「`POST /audit/verify` の結果を『連鎖 OK / 不一致の最初の ID』で表示。
 * 不一致時はその行を強調し、**検知した理由**をテキストで示す」。§7.7 の `AuditVerifyPanel`）。
 *
 * 実行できるのは ACCOUNTING / ADMIN / AUDitor のみ（§6.10「改ざん検証の実行」。`require_audit_verifier`）。
 */

import { useState } from "react";

import { formatCount } from "@/lib/format";
import { TraceIdCopy } from "./StateError";

export type VerifyResult = {
  valid: boolean;
  firstMismatchId: number | null;
  checkedRows: number;
  chainLength: number;
  traceId?: string | null;
};

export type AuditVerifyPanelProps = {
  /** 実行（`POST /audit/verify`。本文は `{ claim_id }` または `{ from_id }`） */
  onVerify: (input: { claimId: number | null; fromId: number }) => Promise<
    VerifyResult | { errorMessage: string; traceId: string | null }
  >;
  /** 実行できるロールかどうか（§6.10）。false のときは理由を添えてボタンを出さない */
  allowed: boolean;
  /** 実行できない理由（§7.6 の空状態と同じ形。対象・理由・次動作を書く） */
  disallowedReason?: string;
};

export function AuditVerifyPanel({
  onVerify,
  allowed,
  disallowedReason = "このロールは改ざん検証を実行できません（§6.10）。",
}: AuditVerifyPanelProps) {
  const [claimId, setClaimId] = useState("");
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [error, setError] = useState<{ message: string; traceId: string | null } | null>(
    null,
  );
  const [running, setRunning] = useState(false);

  const parsedClaimId = claimId.trim() === "" ? null : Number(claimId);
  const invalidClaimId =
    parsedClaimId !== null && (!Number.isInteger(parsedClaimId) || parsedClaimId <= 0);

  return (
    <section className="panel-raised" aria-labelledby="verify-title">
      <h2 id="verify-title" className="text-subhead font-medium text-ink">
        改ざん検証
      </h2>
      <p className="mt-1 text-caption text-ink-secondary">
        追記専用の監査ログ（`row_hash` の連鎖）を辿り、最初の不一致行を検知します。
      </p>

      {allowed ? (
        <form
          className="mt-3 flex flex-wrap items-end gap-1"
          onSubmit={async (event) => {
            event.preventDefault();
            setRunning(true);
            setError(null);
            const outcome = await onVerify({
              claimId: parsedClaimId,
              fromId: 0,
            });
            setRunning(false);
            if ("valid" in outcome) {
              setResult(outcome);
            } else {
              setResult(null);
              setError({ message: outcome.errorMessage, traceId: outcome.traceId });
            }
          }}
        >
          <div className="flex flex-col gap-1">
            <label className="field-label" htmlFor="verify-claim-id">
              伝票 ID を絞る（任意。未入力は全行）
            </label>
            <input
              id="verify-claim-id"
              className="field-input w-full tabular-nums md:w-24"
              inputMode="numeric"
              value={claimId}
              placeholder="例: 128"
              onChange={(event) => setClaimId(event.target.value)}
            />
            {invalidClaimId ? (
              <p className="text-meta text-danger">正の整数で入力してください。</p>
            ) : null}
          </div>
          <button type="submit" className="btn-primary" disabled={running || invalidClaimId}>
            {running ? "検証しています" : "検証する"}
          </button>
        </form>
      ) : (
        <p className="mt-3 text-caption text-ink-muted">{disallowedReason}</p>
      )}

      {error ? (
        <p role="alert" className="mt-3 text-caption text-danger">
          {error.message}
          {error.traceId ? (
            <>
              <span className="mono"> {error.traceId}</span>
              <TraceIdCopy traceId={error.traceId} />
            </>
          ) : null}
        </p>
      ) : null}

      {result ? (
        <div
          role="status"
          className={
            result.valid
              ? "mt-3 rounded-control border border-success-border bg-success-surface p-3 text-caption text-success"
              : "mt-3 rounded-control border border-danger-border bg-danger-surface p-3 text-caption text-danger"
          }
        >
          <p className="text-body font-medium">
            {result.valid ? "連鎖 OK" : "不一致を検知"}
          </p>
          <p className="mt-1 tabular-nums">
            検証した行 {formatCount(result.checkedRows)} 行 / 連鎖 {formatCount(result.chainLength)} 行
          </p>
          {result.valid ? (
            <p className="mt-1">
              途切れていないことを確認しました。不一致の行はありません。
            </p>
          ) : (
            <p className="mt-1">
              最初の不一致は ID {result.firstMismatchId ?? "—"} の行です。
              前の行のハッシュと、その行に格納された `row_hash` が一致していません。
              過去行を書き換えた操作が追記後にあったことを示します。
            </p>
          )}
          <p className="mt-1 text-meta">
            対象 {formatCount(result.checkedRows)} 行のうち、変更された可能性があるのは{" "}
            {result.valid ? "0 行" : "上記の 1 行目以降"} です。
          </p>
        </div>
      ) : null}
    </section>
  );
}
