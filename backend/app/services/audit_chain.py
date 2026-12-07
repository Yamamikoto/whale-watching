"""監査ログの追記専用ハッシュ連鎖（設計書 §5.7 / §4.13 / §6.8）。

- `row_hash = SHA-256(chain_seq ‖ prev_hash ‖ canonical_json(payload) ‖ created_at)`。
  先頭行の `prev_hash` は `GENESIS_HASH`。`chain_seq` は `audit_chain_state` の 1 行カウンタから
  採番し、**自動採番の `id` はハッシュに含めない**（UPDATE 禁止トリガ下でも挿入できるようにする）。
- `payload` は §5.7 の固定順 JSON（本モジュールの `_payload_of` が唯一の組み立て口）。
- **更新・削除の関数を提供しない**（追記専用。§4.13 のトリガと二重の防御）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import GENESIS_HASH
from app.db.models import AuditChainState, AuditLog

#: §5.7 の payload の固定順（この順で JSON 化する。順序を変えるとハッシュが変わる）
AUDIT_PAYLOAD_KEY_ORDER: Final[tuple[str, ...]] = (
    "stage",
    "event_code",
    "actor_type",
    "actor_user_id",
    "claim_id",
    "rule_code",
    "model",
    "prompt_version",
    "llm_mode",
    "input_snapshot",
    "output_snapshot",
    "execution_time_ms",
)

#: 監査スナップショットから必ず落とすキー（生 OCR の混入を構造で防ぐ。§5.7 / ADR-03）
FORBIDDEN_SNAPSHOT_KEYS: Final[tuple[str, ...]] = ("raw_ocr_text", "raw_text")


def utc_now() -> datetime:
    """UTC の naive datetime（SQLite の DATETIME に合わせる）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def sanitize_snapshot(value: Any) -> Any:
    """監査スナップショットから禁止キーを落とす（再帰）。"""
    if isinstance(value, Mapping):
        return {
            str(key): sanitize_snapshot(item)
            for key, item in value.items()
            if str(key) not in FORBIDDEN_SNAPSHOT_KEYS
        }
    if isinstance(value, list):
        return [sanitize_snapshot(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_snapshot(item) for item in value]
    return value


def build_payload(
    *,
    stage: str,
    event_code: str,
    actor_type: str,
    input_snapshot: Mapping[str, Any] | None = None,
    output_snapshot: Mapping[str, Any] | None = None,
    execution_time_ms: int = 0,
    actor_user_id: int | None = None,
    claim_id: int | None = None,
    rule_code: str | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
    llm_mode: str | None = None,
) -> dict[str, Any]:
    """§5.7 の payload（固定順・マスク済み）を組み立てる。"""
    return {
        "stage": stage,
        "event_code": event_code,
        "actor_type": actor_type,
        "actor_user_id": actor_user_id,
        "claim_id": claim_id,
        "rule_code": rule_code,
        "model": model,
        "prompt_version": prompt_version,
        "llm_mode": llm_mode,
        "input_snapshot": sanitize_snapshot(dict(input_snapshot or {})),
        "output_snapshot": sanitize_snapshot(dict(output_snapshot or {})),
        "execution_time_ms": int(execution_time_ms),
    }


def canonical_json(payload: Mapping[str, Any]) -> str:
    """payload の正規 JSON（区切り・順序を固定する。`ensure_ascii=False` で日本語を保持）。"""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def _created_at_token(value: datetime) -> str:
    """ハッシュに入れる `created_at` の表現（書き込み時と検証時で同じ形にする）。"""
    return value.isoformat(timespec="microseconds")


def compute_row_hash(
    *,
    chain_seq: int,
    prev_hash: str,
    payload: Mapping[str, Any],
    created_at: datetime,
) -> str:
    """`row_hash = SHA-256(chain_seq ‖ prev_hash ‖ canonical_json(payload) ‖ created_at)`。"""
    material = f"{chain_seq}{prev_hash}{canonical_json(payload)}{_created_at_token(created_at)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuditVerification:
    """`POST /audit/verify` の結果（§6.8）。"""

    valid: bool
    first_mismatch_id: int | None
    checked_rows: int
    chain_length: int


async def _next_chain_seq(db: AsyncSession, *, now: datetime) -> int:
    """`audit_chain_state` の 1 行カウンタから次の `chain_seq` を採番する（§4.13）。

    初期行は `next_seq = 1`（migration 0005）なので、**更新前の値**を採番結果として返す
    （`RETURNING next_seq - 1`）。行が無い場合は初期行を作ってから採番する。
    """
    state = await db.get(AuditChainState, 1)
    if state is None:
        db.add(AuditChainState(id=1, next_seq=1, updated_at=now))
        await db.flush()
    result = await db.execute(
        update(AuditChainState)
        .where(AuditChainState.id == 1)
        .values(next_seq=AuditChainState.next_seq + 1, updated_at=now)
        .returning(AuditChainState.next_seq - 1)
    )
    return int(result.scalar_one())


async def _prev_hash(db: AsyncSession) -> str:
    """直前（最大の `chain_seq`）の `row_hash`。まだ 1 行も無ければ `GENESIS_HASH`。"""
    last = await db.scalar(
        select(AuditLog.row_hash).order_by(AuditLog.chain_seq.desc()).limit(1)
    )
    return GENESIS_HASH if last is None else str(last)


async def append_audit_event(
    db: AsyncSession,
    *,
    trace_id: str,
    stage: str,
    event_code: str,
    actor_type: str,
    input_snapshot: Mapping[str, Any] | None = None,
    output_snapshot: Mapping[str, Any] | None = None,
    execution_time_ms: int = 0,
    claim_id: int | None = None,
    pipeline_run_id: int | None = None,
    actor_user_id: int | None = None,
    rule_code: str | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
    llm_mode: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    created_at: datetime | None = None,
) -> AuditLog:
    """監査ログを 1 行追記する（commit は呼び出し側。§6.0(d) の単一トランザクションに参加する）。"""
    payload = build_payload(
        stage=stage,
        event_code=event_code,
        actor_type=actor_type,
        input_snapshot=input_snapshot,
        output_snapshot=output_snapshot,
        execution_time_ms=execution_time_ms,
        actor_user_id=actor_user_id,
        claim_id=claim_id,
        rule_code=rule_code,
        model=model,
        prompt_version=prompt_version,
        llm_mode=llm_mode,
    )
    now = created_at or utc_now()
    chain_seq = await _next_chain_seq(db, now=now)
    prev_hash = await _prev_hash(db)
    row = AuditLog(
        trace_id=trace_id,
        pipeline_run_id=pipeline_run_id,
        claim_id=claim_id,
        entity_type=entity_type,
        entity_id=entity_id,
        stage=stage,
        event_code=event_code,
        actor_type=actor_type,
        actor_user_id=actor_user_id,
        model=model,
        prompt_version=prompt_version,
        llm_mode=llm_mode,
        rule_code=rule_code,
        input_snapshot=payload["input_snapshot"],
        output_snapshot=payload["output_snapshot"],
        execution_time_ms=int(execution_time_ms),
        prev_hash=prev_hash,
        chain_seq=chain_seq,
        row_hash=compute_row_hash(
            chain_seq=chain_seq, prev_hash=prev_hash, payload=payload, created_at=now
        ),
        created_at=now,
    )
    db.add(row)
    await db.flush()
    return row


def payload_of(row: AuditLog) -> dict[str, Any]:
    """保存済みの行から、書き込み時と同じ payload を復元する（検証の唯一の入口）。"""
    input_snapshot = row.input_snapshot if isinstance(row.input_snapshot, dict) else {}
    output_snapshot = row.output_snapshot if isinstance(row.output_snapshot, dict) else {}
    return build_payload(
        stage=str(row.stage),
        event_code=str(row.event_code),
        actor_type=str(row.actor_type),
        input_snapshot=input_snapshot,
        output_snapshot=output_snapshot,
        execution_time_ms=int(row.execution_time_ms),
        actor_user_id=None if row.actor_user_id is None else int(row.actor_user_id),
        claim_id=None if row.claim_id is None else int(row.claim_id),
        rule_code=row.rule_code,
        model=row.model,
        prompt_version=row.prompt_version,
        llm_mode=row.llm_mode,
    )


async def verify_audit_chain(
    db: AsyncSession, *, claim_id: int | None = None, from_id: int = 0
) -> AuditVerification:
    """全行（または指定範囲）を辿って整合を検証し、最初の不一致 `id` を返す（§5.7 / §6.8）。"""
    chain_length = int(await db.scalar(select(func.count()).select_from(AuditLog)) or 0)

    statement = select(AuditLog).order_by(AuditLog.chain_seq)
    if claim_id is not None:
        statement = statement.where(AuditLog.claim_id == claim_id)
    if from_id > 0:
        statement = statement.where(AuditLog.id >= from_id)
    rows = list((await db.scalars(statement)).all())

    first_mismatch_id: int | None = None
    checked_rows = 0
    for row in rows:
        checked_rows += 1
        expected = compute_row_hash(
            chain_seq=int(row.chain_seq),
            prev_hash=str(row.prev_hash),
            payload=payload_of(row),
            created_at=row.created_at,
        )
        if expected != str(row.row_hash):
            first_mismatch_id = int(row.id)
            break
        if int(row.chain_seq) == 1:
            if str(row.prev_hash) != GENESIS_HASH:
                first_mismatch_id = int(row.id)
                break
            continue
        predecessor = await db.scalar(
            select(AuditLog).where(AuditLog.chain_seq == int(row.chain_seq) - 1)
        )
        if predecessor is None or str(row.prev_hash) != str(predecessor.row_hash):
            first_mismatch_id = int(row.id)
            break

    return AuditVerification(
        valid=first_mismatch_id is None,
        first_mismatch_id=first_mismatch_id,
        checked_rows=checked_rows,
        chain_length=chain_length,
    )
