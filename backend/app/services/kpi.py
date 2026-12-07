"""KPI 集計（設計書 §8.3 / §6.8。§8.3 の表をそのまま算術に落としたもの）。

読み取り専用（DB を書かない）。§8.3 の各指標は「分母を明記する」ことが要求なので、
分子・分母・定義文・目標値を結果に含めて返す（応答から消えない形で §8.3 に写せる）。

母集団の決め方（§8.3 の注記に対応させる）:

1. 期間（JST 境界 → UTC。§6.9 と同じ変換）と部署で伝票を絞る。判定基準の時刻は
   `decided_at` を正とし、無い伝票は `submitted_at` / `created_at` で辿る（§4.2 の注記）。
2. **`llm_mode = MOCK` の判定は除外する**（§8.3「デモと実結果を混ぜない」。除外件数も返す）。
   各伝票の `llm_mode` は §4.12 の run のものだけを使う。
3. 「Stage 3 到達」は Stage 3（LLM 推論）を呼んだ伝票（= `llm_calls` の行がある）で数える。
   AI 差戻し（`RETURNED_BY_AI`）は Stage 3 に進まないため、自動承認率の分母に入らない
   （§8.3 の検算で 26/28 = 92.9% となる内訳そのもの）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    KPI_METRIC_ACCOUNT_MATCH,
    KPI_METRIC_AUTO_APPROVAL,
    KPI_METRIC_AVG_ROUNDS,
    KPI_METRIC_FIRST_PASS,
    KPI_METRIC_HUMAN_REVIEW,
    KPI_TARGETS,
    ClaimStatus,
    LlmMode,
)
from app.db.models import ExpenseClaim, LlmCall

#: §8.3 の指標ラベル（UI の統計カードに載る文言。定義文は §8.3 の表から写す）
_METRIC_LABELS: dict[str, str] = {
    KPI_METRIC_AUTO_APPROVAL: "自動承認率",
    KPI_METRIC_HUMAN_REVIEW: "人間詳細確認率",
    KPI_METRIC_ACCOUNT_MATCH: "科目一致率",
    KPI_METRIC_FIRST_PASS: "一発パス率",
    KPI_METRIC_AVG_ROUNDS: "平均往復回数",
}
_METRIC_DEFINITIONS: dict[str, str] = {
    KPI_METRIC_AUTO_APPROVAL: "AUTO_APPROVED / Stage 3 到達（§8.3）",
    KPI_METRIC_HUMAN_REVIEW: "NEEDS_REVIEW_YELLOW + NEEDS_REVIEW_RED + RETURNED_BY_HUMAN / 対象",
    KPI_METRIC_ACCOUNT_MATCH: "is_account_matched=true / Stage 3 到達",
    KPI_METRIC_FIRST_PASS: "差戻しなしで終端 / 対象",
    KPI_METRIC_AVG_ROUNDS: "Σ(resubmit_seq-1) / 対象",
}
#: 指標の並び順（§7.4 の統計カードと同じ順で返すための列挙）
_METRIC_ORDER: tuple[str, ...] = (
    KPI_METRIC_AUTO_APPROVAL,
    KPI_METRIC_HUMAN_REVIEW,
    KPI_METRIC_ACCOUNT_MATCH,
    KPI_METRIC_FIRST_PASS,
    KPI_METRIC_AVG_ROUNDS,
)
#: 人間に回る判定（§6.0(c の `needs_human` と同じ集合。§8.3 の人間詳細確認率の分子）
_HUMAN_REVIEW_STATUSES: tuple[str, ...] = (
    ClaimStatus.NEEDS_REVIEW_YELLOW.value,
    ClaimStatus.NEEDS_REVIEW_RED.value,
    ClaimStatus.RETURNED_BY_HUMAN.value,
)
#: AI が差戻した状態（§8.3 の「Stage 3 到達」に入れないもの。§3.3 #5）
_AI_RETURNED_STATUSES: tuple[str, ...] = (ClaimStatus.RETURNED_BY_AI.value,)
#: 人間が终端まで処理した状態（「一発パス率」の分子に入れる終端。§3.3 #9〜11）
_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        ClaimStatus.AUTO_APPROVED.value,
        ClaimStatus.APPROVED.value,
        ClaimStatus.NEEDS_REVIEW_YELLOW.value,
        ClaimStatus.NEEDS_REVIEW_RED.value,
    }
)


@dataclass(frozen=True)
class KpiMetric:
    """§8.3 の 1 指標の計算結果（分子・分母・目標を必ず持つ）。"""

    code: str
    label: str
    definition: str
    value: float | None
    numerator: int | None
    denominator: int
    target_operator: str
    target_value: float
    met: bool | None


@dataclass(frozen=True)
class KpiOutcome:
    """KPI 集計の結果（応答には §6.8 の `dataset` と期間だけを別途添える）。"""

    population_claims: int
    excluded_mock_claims: int
    metrics: tuple[KpiMetric, ...]


def _ratio(numerator: int, denominator: int) -> float | None:
    """割り算（§8.3 は「数値を低い で放置しない」ため、計算できないときは `None` を返す）。"""
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def _met(value: float | None, operator: str, target: float) -> bool | None:
    if value is None:
        return None
    if operator == "<=":
        return value <= target
    return value >= target


async def _candidate_claims(
    db: AsyncSession,
    *,
    period_from: datetime,
    period_to: datetime,
    department: str | None,
    applicant_user_id: int | None,
) -> list[ExpenseClaim]:
    """期間・部署・自分スコープで伝票を絞る（§6.9 / §6.7 の絞り方と同じ境界を使う）。"""
    basis = func.coalesce(
        ExpenseClaim.decided_at, ExpenseClaim.submitted_at, ExpenseClaim.created_at
    )
    query = (
        select(ExpenseClaim.id)
        .where(basis >= period_from, basis < period_to)
        .order_by(ExpenseClaim.id)
    )
    if applicant_user_id is not None:
        query = query.where(ExpenseClaim.applicant_id == applicant_user_id)
    if department is not None:
        query = query.where(ExpenseClaim.department == department)
    ids = [int(row) for row in (await db.scalars(query)).all()]
    if not ids:
        return []
    return list((await db.scalars(select(ExpenseClaim).where(ExpenseClaim.id.in_(ids)))).all())


async def _latest_llm_modes(db: AsyncSession, claim_ids: list[int]) -> dict[int, str]:
    """伝票ごとの最新の `llm_mode` を返す（§4.12 の run の語だけを使う。§4.12 の注記）。"""
    modes: dict[int, str] = {}
    if not claim_ids:
        return modes
    chunk = 400
    for start in range(0, len(claim_ids), chunk):
        part = claim_ids[start : start + chunk]
        rows = (
            await db.execute(
                select(LlmCall.claim_id, LlmCall.llm_mode).where(
                    LlmCall.claim_id.in_(part)
                ).order_by(LlmCall.id)
            )
        ).all()
        for claim_id, llm_mode in rows:
            modes[int(claim_id)] = str(llm_mode)
    return modes


def _stage3_reached_ids(llm_modes: dict[int, str]) -> set[int]:
    """Stage 3（LLM 推論）を呼んだ伝票 ID（= 自動承認率・科目一致率の分母。§8.3）。"""
    return set(llm_modes)


def build_kpi_metrics(
    *,
    claims: list[ExpenseClaim],
    llm_modes: dict[int, str],
) -> KpiOutcome:
    """§8.3 の 5 指標を計算する（母集団は MOCK 判定を除いた伝票。純粋関数として单元検査できる）。

    ここでは `llm_calls` の有無だけを Stage 3 到達の判定に使う。§8.3 の検算「Stage 3 到達 =
    28 件」は Stage 2 を BLOCK なしで抜けて Stage 3 へ進んだ件数そのもので、AI 差戻しは入らない。
    """
    reached = _stage3_reached_ids(llm_modes)
    excluded_mock = {
        claim_id for claim_id, mode in llm_modes.items() if mode == LlmMode.MOCK.value
    }
    population = [claim for claim in claims if int(claim.id) not in excluded_mock]
    population_reached = [claim for claim in population if int(claim.id) in reached]

    population_count = len(population)
    reached_count = len(population_reached)

    auto_approved = sum(
        1 for claim in population if str(claim.status) == ClaimStatus.AUTO_APPROVED.value
    )
    human_review = sum(
        1 for claim in population if str(claim.status) in _HUMAN_REVIEW_STATUSES
    )
    account_matched = sum(
        1
        for claim in population_reached
        if claim.account_matched is True  # `NULL`（Stage 3 未到達）は数えない。§4.2 の列の意味
    )
    first_pass = sum(1 for claim in population if _is_first_pass(claim))
    rounds_total = sum(max(int(claim.resubmit_seq or 1) - 1, 0) for claim in population)

    ratios: dict[str, tuple[int, int, float | None]] = {
        KPI_METRIC_AUTO_APPROVAL: (
            auto_approved,
            reached_count,
            _ratio(auto_approved, reached_count),
        ),
        KPI_METRIC_HUMAN_REVIEW: (
            human_review,
            population_count,
            _ratio(human_review, population_count),
        ),
        KPI_METRIC_ACCOUNT_MATCH: (
            account_matched,
            reached_count,
            _ratio(account_matched, reached_count),
        ),
        KPI_METRIC_FIRST_PASS: (
            first_pass,
            population_count,
            _ratio(first_pass, population_count),
        ),
        # 「平均往復回数」は Σ(resubmit_seq-1) / 件数（§8.3）。割合ではなく平均そのもの
        KPI_METRIC_AVG_ROUNDS: (
            rounds_total,
            population_count,
            _ratio(rounds_total, population_count),
        ),
    }
    metrics: list[KpiMetric] = []
    for code in _METRIC_ORDER:
        numerator, denominator, value = ratios[code]
        operator, target = KPI_TARGETS[code]
        metrics.append(
            KpiMetric(
                code=code,
                label=_METRIC_LABELS[code],
                definition=_METRIC_DEFINITIONS[code],
                value=value,
                numerator=numerator,
                denominator=denominator,
                target_operator=operator,
                target_value=target,
                met=_met(value, operator, target),
            )
        )
    return KpiOutcome(
        population_claims=population_count,
        excluded_mock_claims=len(excluded_mock),
        metrics=tuple(metrics),
    )


def _is_first_pass(claim: ExpenseClaim) -> bool:
    """差戻しなしで終端まで来たか（§8.3 の「一発パス率」の分子。§3.3 の状態の意味に寄せる）。"""
    if int(claim.resubmit_seq or 1) != 1:
        return False
    status = str(claim.status)
    if status in _AI_RETURNED_STATUSES or status == ClaimStatus.RETURNED_BY_HUMAN.value:
        return False
    return status in _TERMINAL_STATUSES


async def compute_kpi(
    db: AsyncSession,
    *,
    period_from: datetime,
    period_to: datetime,
    department: str | None = None,
    applicant_user_id: int | None = None,
) -> KpiOutcome:
    """`GET /audit/kpi` の裏側（読み取り専用。§6.8 / §8.3）。"""
    claims = await _candidate_claims(
        db,
        period_from=period_from,
        period_to=period_to,
        department=department,
        applicant_user_id=applicant_user_id,
    )
    llm_modes = await _latest_llm_modes(db, [int(claim.id) for claim in claims])
    return build_kpi_metrics(claims=claims, llm_modes=llm_modes)
