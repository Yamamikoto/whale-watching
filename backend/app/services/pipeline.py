"""非同期パイプライン（設計書 §3.1 / §3.4 / §6.0(f) / §5.7）。

- `submit_claim()` は **`pipeline_runs` を 1 行作り、202 で返した後に** Stage 1〜4 を走らせる
  （ADR-09）。受付は LLM を待たない（NFR-P2）。
- 伝票 1 件につき実行は 1 つ（`QUEUED` / `RUNNING` がある間は 409 `PIPELINE_BUSY`）。
- Stage ごとに 1 行以上の `audit_logs` を残す（§5.7）。ルール発動は `RULE_BLOCK` / `RULE_WARN`
  + `rule_code` で残す（D4-20）。
- 失敗は隠さない: `pipeline_runs.status = FAILED` + `error_code` とし、伝票は
  `NEEDS_REVIEW_RED`（`status_detail` に障害種別。§3.4）。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal, cast

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    AUDIT_EVENT_CLAIM_SUBMITTED,
    AUDIT_EVENT_GATE_EVALUATED,
    AUDIT_EVENT_LLM_CALLED,
    AUDIT_EVENT_LLM_FAILED,
    AUDIT_EVENT_PIPELINE_FAILED,
    AUDIT_EVENT_RAG_EMPTY,
    AUDIT_EVENT_RAG_RETRIEVED,
    AUDIT_EVENT_STAGE1_OCR,
    IDEMPOTENCY_TTL_MINUTES,
    PIPELINE_POLL_URL_PREFIX,
    PIPELINE_STAGE_PERCENT,
    STATUS_DETAIL_RULE_BLOCK,
    STATUS_DETAIL_SYSTEM_ERROR,
    ActorType,
    AuditStage,
    ClaimStatus,
    InvoiceStatusNote,
    ItemKind,
    LlmMode,
    PipelineRunKind,
    PipelineRunStatus,
    TriageTier,
)
from app.db.models import (
    AccountCode,
    ExpenseClaim,
    LlmCall,
    PipelineRun,
    RagRetrieval,
    ReceiptItem,
    User,
)
from app.db.session import session_scope
from app.errors import AppError
from app.schemas.precheck import PreCheckAttendees, PreCheckItem, PreCheckRequest
from app.services import (
    audit_chain,
    llm_client,
    stage2_feedback,
    stage2_rules,
    stage3_rag,
    stage4_decision,
)
from app.services.rules import RuleLevel, RuleResult

logger = structlog.get_logger(__name__)

#: 秒 → ミリ秒（レイテンシの単位換算。業務の閾値ではない）
MILLISECONDS_PER_SECOND: Final[int] = 1000

#: 実行中のバックグラウンドタスク（GC されないように保持し、テストは `wait_for_pending()` で待つ）
_RUNNING_TASKS: set[asyncio.Task[None]] = set()

_STAGE_ORDER: Final[tuple[str, ...]] = tuple(name for name, _percent in PIPELINE_STAGE_PERCENT)
_STAGE_PERCENT: Final[dict[str, int]] = dict(PIPELINE_STAGE_PERCENT)


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def build_stage_progress(stage: str) -> dict[str, Any]:
    """`stage_progress`（§4.11 の段階フラグ + §6.0(f) の `stage` / `percent`）。"""
    percent = _STAGE_PERCENT[stage]
    progress: dict[str, Any] = {"stage": stage, "percent": percent}
    for index, name in enumerate(_STAGE_ORDER):
        key = f"stage{index}"
        if index < _STAGE_ORDER.index(stage):
            progress[key] = "PASS"
        elif name == stage:
            progress[key] = "PASS" if stage == "DONE" else "RUNNING"
        else:
            progress[key] = "PENDING"
    return progress


def _progress_with_warn(stage: str, run: PipelineRun) -> dict[str, Any]:
    """WARN 件数（Stage 4 の G2 に必要）を段階フラグと一緒に保つ。"""
    progress = build_stage_progress(stage)
    if isinstance(run.stage_progress, dict) and "warn_count" in run.stage_progress:
        progress["warn_count"] = run.stage_progress["warn_count"]
    return progress


@dataclass(frozen=True)
class SubmitResult:
    """submit の結果（API 応答にそのまま使う）。"""

    claim_id: int
    pipeline_run_id: int
    trace_id: str
    replayed: bool


# ---------------------------------------------------------------------------
# submit（受付のみ。§6.0(f)）
# ---------------------------------------------------------------------------
async def submit_claim(
    *,
    claim_id: int,
    applicant_user_id: int,
    idempotency_key: str,
    trace_id: str,
    version: int | None = None,
) -> SubmitResult:
    """伝票を提出し、パイプラインを起動する（commit 後にバックグラウンド実行）。"""
    key = idempotency_key.strip()
    if not key:
        raise AppError(
            "VALIDATION_ERROR",
            "Idempotency-Key ヘッダが必要です。",
            status_code=400,
            details=[{"field": "Idempotency-Key", "message": "必須です", "type": "missing"}],
        )

    run_id: int | None = None
    async with session_scope() as db:
        claim = await db.get(ExpenseClaim, claim_id)
        if claim is None or int(claim.applicant_id) != applicant_user_id:
            # 所有者以外には存在自体を伏せる（§6.0(b) の 404 寄せ）
            raise AppError("NOT_FOUND", "伝票が見つかりません。", status_code=404)

        existing = await db.scalar(
            select(PipelineRun).where(PipelineRun.idempotency_key == key)
        )
        if existing is not None:
            if int(existing.claim_id) != claim_id:
                raise AppError(
                    "IDEMPOTENCY_KEY_CONFLICT",
                    "同じ Idempotency-Key が別の伝票で使われています。",
                    status_code=409,
                )
            return SubmitResult(
                claim_id=claim_id,
                pipeline_run_id=int(existing.id),
                trace_id=str(existing.trace_id),
                replayed=True,
            )

        if version is not None and int(claim.version) != version:
            raise AppError(
                "CONFLICT_VERSION",
                "他のユーザーがこの伝票を更新したため、提出できませんでした。",
                status_code=409,
                details=[{"field": "version", "message": "不一致", "type": "conflict"}],
            )

        busy = await db.scalar(
            select(PipelineRun.id).where(
                PipelineRun.claim_id == claim_id,
                PipelineRun.status.in_(
                    [PipelineRunStatus.QUEUED.value, PipelineRunStatus.RUNNING.value]
                ),
            )
        )
        if busy is not None:
            raise AppError(
                "PIPELINE_BUSY",
                "この伝票は判定中です。完了後にもう一度お試しください。",
                status_code=409,
                retryable=True,
            )

        if str(claim.status) != ClaimStatus.DRAFT.value:
            raise AppError(
                "INVALID_STATE_TRANSITION",
                "下書き状態の伝票だけが提出できます。",
                status_code=409,
            )

        now = utc_now()
        run = PipelineRun(
            claim_id=claim_id,
            trace_id=trace_id,
            idempotency_key=key,
            triggered_by=applicant_user_id,
            kind=PipelineRunKind.SUBMIT.value,
            status=PipelineRunStatus.QUEUED.value,
            stage_progress=build_stage_progress("STAGE0"),
        )
        db.add(run)
        try:
            await db.flush()
        except IntegrityError as exc:  # §4.11 の一意識に反する到着（M3-R2 の最終防衛線）
            # アプリ側の先行検査を潜り抜けて競ったときだけに通る。同じ 409 に収束させる。
            logger.warning(
                "pipeline run rejected by the unique index",
                claim_id=claim_id,
                error=str(exc.orig),
            )
            raise AppError(
                "PIPELINE_BUSY",
                "この伝票は判定中です。完了後にもう一度お試しください。",
                status_code=409,
                retryable=True,
            ) from exc

        claim.status = ClaimStatus.PROCESSING.value
        claim.submitted_at = now
        claim.version = int(claim.version) + 1
        claim.status_detail = None

        await audit_chain.append_audit_event(
            db,
            trace_id=trace_id,
            stage=AuditStage.STAGE0_AUTH.value,
            event_code=AUDIT_EVENT_CLAIM_SUBMITTED,
            actor_type=ActorType.HUMAN.value,
            actor_user_id=applicant_user_id,
            claim_id=claim_id,
            pipeline_run_id=int(run.id),
            input_snapshot={
                "claim_id": claim_id,
                "version": int(claim.version),
                "kinds": "SUBMIT",
                "idempotency_ttl_minutes": IDEMPOTENCY_TTL_MINUTES,
            },
            output_snapshot={"accepted": True},
            execution_time_ms=0,
        )
        run_id = int(run.id)

    if run_id is None:  # pragma: no cover - 上の分岐で必ず入る
        raise AppError("INTERNAL_ERROR", "提出を受け付けられませんでした。", status_code=500)
    schedule_run(run_id)
    return SubmitResult(
        claim_id=claim_id, pipeline_run_id=run_id, trace_id=trace_id, replayed=False
    )


def schedule_run(run_id: int) -> None:
    """バックグラウンド実行を予約する（テストは `wait_for_pending()` で完了を待つ）。"""
    task = asyncio.create_task(run_pipeline(run_id))
    _RUNNING_TASKS.add(task)
    task.add_done_callback(_RUNNING_TASKS.discard)


async def wait_for_pending() -> None:
    """予約済みの実行が終わるまで待つ（テスト・終了処理用）。"""
    pending = list(_RUNNING_TASKS)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


# ---------------------------------------------------------------------------
# 実行（Stage 1〜4）
# ---------------------------------------------------------------------------
async def run_pipeline(run_id: int) -> None:
    """パイプライン本体。**例外を外へ投げない**（失敗は run と伝票に記録する）。"""
    try:
        await _mark_running(run_id)
        returned = await _run_stage2(run_id)
        if returned:
            return
        await _run_stage3(run_id)
        await _run_stage4(run_id)
        await _finish(run_id, status=PipelineRunStatus.SUCCESS)
    except Exception as exc:  # noqa: BLE001 - 失敗は隠さず記録する（§3.4）
        logger.exception(
            "pipeline failed", pipeline_run_id=run_id, error_type=type(exc).__name__
        )
        await _fail(run_id, detail=type(exc).__name__)


async def _mark_running(run_id: int) -> None:
    async with session_scope() as db:
        run = await db.get(PipelineRun, run_id)
        if run is None:
            return
        run.status = PipelineRunStatus.RUNNING.value
        run.started_at = utc_now()
        run.stage_progress = build_stage_progress("STAGE1")


async def _load_claim_and_items(
    db: AsyncSession, run: PipelineRun
) -> tuple[ExpenseClaim, list[ReceiptItem]]:
    claim = await db.get(ExpenseClaim, int(run.claim_id))
    if claim is None:
        raise RuntimeError("claim missing")
    items = list(
        (
            await db.scalars(
                select(ReceiptItem)
                .where(ReceiptItem.claim_id == int(claim.id))
                .order_by(ReceiptItem.id)
            )
        ).all()
    )
    return claim, items


def _to_precheck_request(claim: ExpenseClaim, items: list[ReceiptItem]) -> PreCheckRequest:
    """DB の伝票から Stage 2 の入力（§6.3 の形）を組み立てる。"""
    attendees_json = claim.attendees_json if isinstance(claim.attendees_json, dict) else {}
    internal = attendees_json.get("internal_count")
    external = attendees_json.get("external_count")
    companies = attendees_json.get("external_companies")
    return PreCheckRequest(
        selected_account_code=str(claim.selected_account_code),
        claim_date=claim.created_at.date() if claim.created_at is not None else None,
        attendees=PreCheckAttendees(
            internal=int(internal) if isinstance(internal, int) else None,
            external=int(external) if isinstance(external, int) else None,
            external_companies=[str(name) for name in companies]
            if isinstance(companies, list)
            else [],
        ),
        purpose_text=str(claim.purpose_masked_text),
        receipt_items=[
            PreCheckItem(
                item_kind=ItemKind(str(item.item_kind)),
                vendor_name=str(item.vendor_name),
                receipt_date=item.receipt_date,
                amount_excl_tax=int(item.amount_excl_tax),
                tax_amount=int(item.tax_amount),
                amount_incl_tax=int(item.amount_incl_tax),
                tax_rate=cast(Literal[8, 10], int(item.tax_rate)),
                invoice_t_number=item.invoice_t_number,
                is_transitional_80=bool(item.is_transitional_80),
                stay_start_date=item.stay_start_date,
                nights=None if item.nights is None else int(item.nights),
                meal_breakfast_amount=(
                    None if item.meal_breakfast_amount is None else int(item.meal_breakfast_amount)
                ),
                is_invoice_valid=item.is_invoice_valid,
                invoice_status_note=cast(
                    InvoiceStatusNote | None, item.invoice_status_note
                ),
                receipt_file_id=None if item.receipt_file_id is None else int(item.receipt_file_id),
            )
            for item in items
        ],
    )


def _rule_audit_output(result: RuleResult) -> dict[str, Any]:
    return {
        "error_code": result.error_code.value,
        "level": result.level.value,
        "group": result.group.value,
        "field": result.field,
        "details": dict(result.details),
    }


async def _run_stage2(run_id: int) -> bool:
    """Stage 1 の確認と Stage 2 の評価。BLOCK があれば AI 差戻しで終了し True を返す。"""
    started = time.perf_counter()
    returned = False
    async with session_scope() as db:
        run = await db.get(PipelineRun, run_id)
        if run is None:
            return True
        claim, items = await _load_claim_and_items(db, run)
        now = utc_now()

        # Stage 1 は原本アップロード時に完了している。ここでは判定材料の確認だけを記録する。
        await audit_chain.append_audit_event(
            db,
            trace_id=str(run.trace_id),
            stage=AuditStage.STAGE1_OCR.value,
            event_code=AUDIT_EVENT_STAGE1_OCR,
            actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
            claim_id=int(claim.id),
            pipeline_run_id=run_id,
            input_snapshot={"item_count": len(items)},
            output_snapshot={
                "receipt_linked": sum(1 for item in items if item.receipt_file_id is not None),
                "ocr_source": "MOCK",
            },
            execution_time_ms=0,
            created_at=now,
        )

        applicant = await db.get(User, int(claim.applicant_id))
        role_code = str(applicant.role_code) if applicant is not None else ""
        request = _to_precheck_request(claim, items)
        outcome = await stage2_rules.evaluate_precheck(
            db,
            request=request,
            applicant_user_id=int(claim.applicant_id),
            applicant_role_code=role_code,
            submitted_at=claim.submitted_at,
            exclude_claim_id=int(claim.id),
        )

        # D4-20: 発動ルールを 1 行ずつ残す（rule_code は必須）。
        for result in outcome.results:
            await audit_chain.append_audit_event(
                db,
                trace_id=str(run.trace_id),
                stage=AuditStage.STAGE2_RULE.value,
                event_code=result.audit_event_code(),
                actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
                claim_id=int(claim.id),
                pipeline_run_id=run_id,
                rule_code=result.audit_rule_code(),
                input_snapshot={"item_count": len(items)},
                output_snapshot=_rule_audit_output(result),
                execution_time_ms=0,
                created_at=now,
            )

        warn_count = sum(1 for result in outcome.results if result.level is RuleLevel.WARN)
        # Stage 2 を評価した事実そのものも 1 行残す（発動ルール 0 件でも STAGE2_RULE を空にしない）
        await audit_chain.append_audit_event(
            db,
            trace_id=str(run.trace_id),
            stage=AuditStage.STAGE2_RULE.value,
            event_code="STAGE2_EVALUATED",
            actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
            claim_id=int(claim.id),
            pipeline_run_id=run_id,
            input_snapshot={"item_count": len(items)},
            output_snapshot={
                "blocking_count": len(outcome.blocking),
                "warn_count": warn_count,
                "is_valid": outcome.is_valid,
            },
            execution_time_ms=0,
            created_at=now,
        )

        run.deterministic_latency_ms = int(
            (time.perf_counter() - started) * MILLISECONDS_PER_SECOND
        )
        progress = build_stage_progress("STAGE2")
        progress["warn_count"] = warn_count
        run.stage_progress = progress

        if not outcome.is_valid:
            messages = [
                finding["message"]
                for finding in stage2_feedback.format_findings(outcome.blocking)
            ]
            claim.status = ClaimStatus.RETURNED_BY_AI.value
            claim.triage_tier = TriageTier.RETURNED.value
            claim.return_guidance_text = "\n".join(messages)[:2000]
            claim.confidence_score = 0.0
            claim.status_detail = STATUS_DETAIL_RULE_BLOCK
            claim.decided_at = now
            await audit_chain.append_audit_event(
                db,
                trace_id=str(run.trace_id),
                stage=AuditStage.STAGE2_FAIL.value,
                event_code="CLAIM_RETURNED_BY_AI",
                actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
                claim_id=int(claim.id),
                pipeline_run_id=run_id,
                input_snapshot={"blocking_count": len(outcome.blocking)},
                output_snapshot={
                    "status": claim.status,
                    "triage_tier": claim.triage_tier,
                    "blocking": [result.error_code.value for result in outcome.blocking],
                },
                execution_time_ms=0,
                created_at=now,
            )
            run.status = PipelineRunStatus.SUCCESS.value
            run.finished_at = now
            run.stage_progress = build_stage_progress("DONE")
            # G1 で止まった場合も「Stage 3/4 を実行しなかった」ことを残す（Stage ごとに 1 行。§5.7）
            await audit_chain.append_audit_event(
                db,
                trace_id=str(run.trace_id),
                stage=AuditStage.STAGE3_RAG.value,
                event_code="STAGE3_SKIPPED",
                actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
                claim_id=int(claim.id),
                pipeline_run_id=run_id,
                input_snapshot={"reason": "G1_BLOCK"},
                output_snapshot={"executed": False, "reason": "deterministic_block"},
                execution_time_ms=0,
                created_at=now,
            )
            await audit_chain.append_audit_event(
                db,
                trace_id=str(run.trace_id),
                stage=AuditStage.STAGE4_DECISION.value,
                event_code="STAGE4_SKIPPED",
                actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
                claim_id=int(claim.id),
                pipeline_run_id=run_id,
                input_snapshot={"reason": "G1_BLOCK"},
                output_snapshot={
                    "executed": False,
                    "status": ClaimStatus.RETURNED_BY_AI.value,
                    "triage_tier": TriageTier.RETURNED.value,
                },
                execution_time_ms=0,
                created_at=now,
            )
            returned = True
    return returned


async def _run_stage3(run_id: int) -> None:
    """Stage 3 は「検索 → LLM → 記録」に分ける。

    **LLM 呼び出しは DB トランザクションの外**で行う（モデル応答を待つ間、SQLite の書き込み
    ロックを保持しない。受付 200ms の NFR-P2 と他リクエストの進行を守る）。
    """
    # (1) 検索と根拠の記録（短いトランザクション）
    async with session_scope() as db:
        run = await db.get(PipelineRun, run_id)
        if run is None:
            return
        claim, items = await _load_claim_and_items(db, run)
        trace_id = str(run.trace_id)
        retrieval = await stage3_rag.search_knowledge(
            db, query_masked_text=stage3_rag.build_query_text(claim, items)
        )
        await stage3_rag.record_retrievals(
            db,
            trace_id=trace_id,
            claim_id=int(claim.id),
            pipeline_run_id=run_id,
            outcome=retrieval,
        )
        account = await db.scalar(
            select(AccountCode).where(AccountCode.code == str(claim.selected_account_code))
        )
        request = stage3_rag.build_llm_request(
            claim=claim,
            items=items,
            account_name=(
                str(account.name)
                if account is not None
                else str(claim.selected_account_code)
            ),
            retrieval=retrieval,
        )
        run.stage_progress = _progress_with_warn("STAGE3", run)

    # (2) LLM（DB セッションを持たない）
    llm = await llm_client.get_llm_client().infer(request)
    grounded = stage3_rag.refs_are_grounded(llm, retrieval)

    # (3) 結果の記録と監査（短いトランザクション）
    async with session_scope() as db:
        run = await db.get(PipelineRun, run_id)
        if run is None:
            return
        claim, _items = await _load_claim_and_items(db, run)
        llm_call_id = await stage3_rag.record_llm_call(
            db,
            trace_id=trace_id,
            claim_id=int(claim.id),
            pipeline_run_id=run_id,
            outcome=llm,
        )
        run.llm_latency_ms = llm.latency_ms
        if retrieval.hits:
            await audit_chain.append_audit_event(
                db,
                trace_id=trace_id,
                stage=AuditStage.STAGE3_RAG.value,
                event_code=AUDIT_EVENT_RAG_RETRIEVED,
                actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
                claim_id=int(claim.id),
                pipeline_run_id=run_id,
                input_snapshot={"query_masked_text": retrieval.query_masked_text},
                output_snapshot={
                    "hit_count": len(retrieval.hits),
                    "source_codes": list(retrieval.source_codes),
                    "backend": retrieval.backend.value,
                    "index_version": retrieval.index_version,
                },
                execution_time_ms=0,
            )
        else:
            await audit_chain.append_audit_event(
                db,
                trace_id=trace_id,
                stage=AuditStage.STAGE3_RAG.value,
                event_code=AUDIT_EVENT_RAG_EMPTY,
                actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
                claim_id=int(claim.id),
                pipeline_run_id=run_id,
                input_snapshot={"query_masked_text": retrieval.query_masked_text},
                output_snapshot={"hit_count": 0},
                execution_time_ms=0,
            )
        await audit_chain.append_audit_event(
            db,
            trace_id=trace_id,
            stage=AuditStage.STAGE3_RAG.value,
            event_code=(
                AUDIT_EVENT_LLM_CALLED
                if llm.status.value == "SUCCESS"
                else AUDIT_EVENT_LLM_FAILED
            ),
            actor_type=(
                ActorType.LLM_AGENT.value
                if llm.mode is LlmMode.REAL
                else ActorType.SYSTEM_MODEL_FALLBACK.value
            ),
            claim_id=int(claim.id),
            pipeline_run_id=run_id,
            model=llm.model,
            prompt_version=llm.prompt_version,
            llm_mode=llm.mode.value,
            input_snapshot={"rag_ref_codes": list(retrieval.source_codes)},
            output_snapshot={
                "status": llm.status.value,
                "attempts": llm.attempts,
                "refs_grounded": grounded,
                "llm_call_id": llm_call_id,
            },
            execution_time_ms=llm.latency_ms,
        )


def _claim_texts(claim: ExpenseClaim, items: list[ReceiptItem]) -> list[str]:
    """氏名候補の検出対象（すべてマスク済みの値。§5.1）。"""
    texts = [str(claim.purpose_masked_text)]
    for item in items:
        texts.append(str(item.vendor_name))
        texts.append(str(item.masked_ocr_text or ""))
    return texts


async def _run_stage4(run_id: int) -> None:
    async with session_scope() as db:
        run = await db.get(PipelineRun, run_id)
        if run is None:
            return
        claim, items = await _load_claim_and_items(db, run)
        run.stage_progress = _progress_with_warn("STAGE4", run)

        thresholds = await stage4_decision.load_thresholds(db)
        # Stage 3 の結果は行から読み戻す（監査可能性を優先し、状態を持ち回らない）
        retrievals = await _retrieval_snapshot(db, int(claim.id), run_id)
        llm_snapshot = await _llm_snapshot(db, run_id)
        person_candidates = stage4_decision.detect_unmasked_person_names(
            _claim_texts(claim, items)
        )

        inputs = stage4_decision.build_decision_input(
            blocking_count=0,
            warn_count=int(run.stage_progress.get("warn_count", 0)),
            thresholds=thresholds,
            retrieval_count=retrievals["count"],
            refs_grounded=bool(retrievals["refs_grounded"]),
            llm_mode=llm_snapshot["mode"],
            llm_status=llm_snapshot["status"],
            llm_confidence=llm_snapshot["confidence"],
            llm_decision=llm_snapshot["decision"],
            auto_approve_allowed=llm_snapshot["auto_approve_allowed"],
            selected_account_code=str(claim.selected_account_code),
            recommended_account_code=llm_snapshot["recommended_account_code"],
            attendees_json=claim.attendees_json,
            person_name_candidates=person_candidates,
        )
        decision = stage4_decision.decide(inputs)

        claim.triage_tier = decision.triage_tier.value
        claim.status = decision.status.value
        claim.confidence_score = decision.score
        claim.status_detail = decision.status_detail
        claim.account_matched = inputs.account_matched
        recommended = llm_snapshot["recommended_account_code"]
        if isinstance(recommended, str) and await db.get(AccountCode, recommended) is not None:
            # 未知の科目コードは FK 違反になるため保存しない（llm 出力を信用しない。§5.5.2）
            claim.recommended_account_code = recommended
        claim.ai_reasoning_summary = llm_snapshot["reasoning"]
        if decision.status is ClaimStatus.AUTO_APPROVED:
            claim.decided_at = utc_now()

        snapshot = decision.to_snapshot()
        snapshot["person_name_candidate_count"] = len(person_candidates)
        snapshot["person_name_gate"] = "M2-R1"
        await audit_chain.append_audit_event(
            db,
            trace_id=str(run.trace_id),
            stage=AuditStage.STAGE4_DECISION.value,
            event_code=AUDIT_EVENT_GATE_EVALUATED,
            actor_type=(
                ActorType.LLM_AGENT.value
                if llm_snapshot["mode"] == LlmMode.REAL.value
                else ActorType.SYSTEM_MODEL_FALLBACK.value
            ),
            claim_id=int(claim.id),
            pipeline_run_id=run_id,
            model=llm_snapshot["model"],
            prompt_version=llm_snapshot["prompt_version"],
            llm_mode=llm_snapshot["mode"],
            input_snapshot={
                "retrieval_count": retrievals["count"],
                "refs_grounded": bool(retrievals["refs_grounded"]),
                "warn_count": int(run.stage_progress.get("warn_count", 0)),
            },
            output_snapshot=snapshot,
            execution_time_ms=0,
        )
        run.stage_progress = {
            **build_stage_progress("DONE"),
            "warn_count": int(run.stage_progress.get("warn_count", 0)),
        }


async def _retrieval_snapshot(
    db: AsyncSession, claim_id: int, run_id: int
) -> dict[str, Any]:
    """`rag_retrievals` から根拠数と引用整合を読む（Stage 3 の記録が正）。"""
    count = len(
        (
            await db.scalars(
                select(RagRetrieval.id).where(
                    RagRetrieval.claim_id == claim_id,
                    RagRetrieval.pipeline_run_id == run_id,
                )
            )
        ).all()
    )
    llm_call = await db.scalar(
        select(LlmCall)
        .where(LlmCall.pipeline_run_id == run_id)
        .order_by(LlmCall.id.desc())
        .limit(1)
    )
    refs_grounded = False
    if llm_call is not None and isinstance(llm_call.response_parsed, dict):
        codes = llm_call.response_parsed.get("rag_ref_codes")
        actual = {
            str(code)
            for code in (
                await db.scalars(
                    select(RagRetrieval.source_code).where(
                        RagRetrieval.claim_id == claim_id,
                        RagRetrieval.pipeline_run_id == run_id,
                    )
                )
            ).all()
        }
        if isinstance(codes, list):
            refs_grounded = set(str(code) for code in codes).issubset(actual)
    return {"count": count, "refs_grounded": refs_grounded}


async def _llm_snapshot(db: AsyncSession, run_id: int) -> dict[str, Any]:
    """直近の `llm_calls` 行から Stage 4 の入力を読む（llm_calls が正）。"""
    row = await db.scalar(
        select(LlmCall)
        .where(LlmCall.pipeline_run_id == run_id)
        .order_by(LlmCall.id.desc())
        .limit(1)
    )
    if row is None:
        return {
            "mode": LlmMode.MOCK.value,
            "status": "SKIPPED",
            "confidence": None,
            "decision": None,
            "auto_approve_allowed": None,
            "recommended_account_code": None,
            "reasoning": None,
            "model": None,
            "prompt_version": None,
        }
    parsed = row.response_parsed if isinstance(row.response_parsed, dict) else {}
    confidence = parsed.get("confidence")
    return {
        "mode": str(row.llm_mode),
        "status": str(row.status),
        "confidence": float(confidence) if isinstance(confidence, (int, float)) else None,
        "decision": parsed.get("decision") if isinstance(parsed.get("decision"), str) else None,
        "auto_approve_allowed": parsed.get("auto_approve_allowed")
        if isinstance(parsed.get("auto_approve_allowed"), bool)
        else None,
        "recommended_account_code": parsed.get("recommended_account_code")
        if isinstance(parsed.get("recommended_account_code"), str)
        else None,
        "reasoning": parsed.get("reasoning") if isinstance(parsed.get("reasoning"), str) else None,
        "model": str(row.model),
        "prompt_version": str(row.prompt_version),
    }


async def _finish(run_id: int, *, status: PipelineRunStatus) -> None:
    async with session_scope() as db:
        run = await db.get(PipelineRun, run_id)
        if run is None:
            return
        now = utc_now()
        run.status = status.value
        run.finished_at = now
        run.stage_progress = build_stage_progress("DONE")
        if run.started_at is not None:
            elapsed = int((now - run.started_at).total_seconds() * MILLISECONDS_PER_SECOND)
            run.total_latency_ms = elapsed
    logger.info("pipeline finished", pipeline_run_id=run_id, status=status.value)


async def _fail(run_id: int, *, detail: str) -> None:
    """失敗を記録する（run=FAILED・伝票は NEEDS_REVIEW_RED。§3.4）。"""
    async with session_scope() as db:
        run = await db.get(PipelineRun, run_id)
        if run is None:
            return
        now = utc_now()
        run.status = PipelineRunStatus.FAILED.value
        run.finished_at = now
        run.error_code = STATUS_DETAIL_SYSTEM_ERROR
        run.error_detail = detail[:200]
        claim = await db.get(ExpenseClaim, int(run.claim_id))
        if claim is not None:
            claim.status = ClaimStatus.NEEDS_REVIEW_RED.value
            claim.triage_tier = TriageTier.RED.value
            claim.status_detail = STATUS_DETAIL_SYSTEM_ERROR
            claim.confidence_score = 0.0
        await audit_chain.append_audit_event(
            db,
            trace_id=str(run.trace_id),
            stage=AuditStage.STAGE4_DECISION.value,
            event_code=AUDIT_EVENT_PIPELINE_FAILED,
            actor_type=ActorType.SYSTEM_DETERMINISTIC.value,
            claim_id=int(run.claim_id),
            pipeline_run_id=run_id,
            input_snapshot={},
            output_snapshot={"error_code": STATUS_DETAIL_SYSTEM_ERROR, "detail": detail[:120]},
            execution_time_ms=0,
        )


def build_submit_response_body(result: SubmitResult) -> dict[str, Any]:
    """§6.0(f) の応答本文。"""
    return {
        "claim_id": result.claim_id,
        "status": ClaimStatus.PROCESSING.value,
        "pipeline_run_id": result.pipeline_run_id,
        "trace_id": result.trace_id,
        "poll_url": f"{PIPELINE_POLL_URL_PREFIX}{result.pipeline_run_id}",
    }
