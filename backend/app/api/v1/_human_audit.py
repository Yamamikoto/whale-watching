"""人間操作の監査イベントを追記する内部ヘルパ（設計書 §4.13 / §6.6 / §3.3 の共通作業）。

`HUMAN_ACTION` のイベントは、review・取消・編集・再提出・再判定のどれからも**同じ形**で残す
（§4.13 の `actor_user_id` / comment / 判定差分）。API モジュールごとに別の書き方をして
証跡の形がぶれるいちばん低いところを、この 1 箇所に寄せる。

- `audit_chain.append_audit_event` を使う（連鎖採番と `row_hash` は §5.7 の実装が正）。
- 呼び出し側が既に開いているセッションへ渡す（**単一トランザクション**の一部であることが条件。
  §6.0(d））。ここでは commit しない。
- `input_snapshot` に version を载せるのは「何回目の操作だったか」を再現するため（§8.3 の検算）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    AUDIT_REVIEW_DIFF_KEY,
    IDEMPOTENCY_TTL_MINUTES,
    ActorType,
    AuditStage,
)
from app.db.models import AuditLog, ExpenseClaim
from app.security.deps import CurrentUser
from app.services import audit_chain


async def append_human_action(
    db: AsyncSession,
    *,
    user: CurrentUser,
    claim: ExpenseClaim,
    trace_id: str,
    event_code: str,
    comment: str | None,
    diff: dict[str, Any],
    pipeline_run_id: int | None = None,
) -> AuditLog:
    """人間操作の監査を `audit_logs` に追記する（§6.6 の HUMAN_ACTION。更新・削除はしない）。"""
    return await audit_chain.append_audit_event(
        db,
        trace_id=trace_id,
        stage=AuditStage.HUMAN_ACTION.value,
        event_code=event_code,
        actor_type=ActorType.HUMAN.value,
        actor_user_id=user.user_id,
        claim_id=int(claim.id),
        pipeline_run_id=pipeline_run_id,
        input_snapshot={
            "claim_id": int(claim.id),
            "claim_no": str(claim.claim_no),
            "version": int(claim.version),
            "idempotency_ttl_minutes": IDEMPOTENCY_TTL_MINUTES,
        },
        output_snapshot={AUDIT_REVIEW_DIFF_KEY: diff, "comment": comment},
        execution_time_ms=0,
    )
