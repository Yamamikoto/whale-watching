"""Stage 4: スコア合成・ゲート・トリアージ（設計書 §5.6 / §3.2 G1〜G8 / §3.3）。

**決定論が支配し、LLM は上乗せと拒否権だけを持つ**（§3.2）。例外・UNKNOWN・MOCK・veto・
WARN 上限超過・根拠なしは **fail-closed で RED** にする（自動承認しない）。

- スコアの合成は `decide()` の 1 箇所だけ。キャップを使った理由とゲート結果を
  `audit_logs.output_snapshot` に残せる形（`DecisionOutcome.to_snapshot()`）で返す。
- 閾値・WARN 上限は `system_configs`（`green_threshold` / `yellow_threshold` /
  `allow_warn_count`）から読む（§4.14）。無ければ明示的に失敗する（既定値を作らない）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    SCORE_ACCOUNT_MISMATCH_CAP,
    SCORE_MAX,
    SCORE_MIN,
    SCORE_VETO_CAP,
    SCORE_WARN_ONE_CAP,
    STATUS_DETAIL_INVALID_SCHEMA,
    STATUS_DETAIL_MOCK_LLM,
    STATUS_DETAIL_MODEL_TIMEOUT,
    STATUS_DETAIL_SYSTEM_ERROR,
    STATUS_DETAIL_UNKNOWN_RAG,
    STATUS_DETAIL_UNVERIFIED_PERSON_NAME,
    STATUS_DETAIL_UPSTREAM_ERROR,
    STATUS_DETAIL_WARN_OVER_LIMIT,
    ClaimStatus,
    ConfigValueType,
    LlmCallStatus,
    LlmMode,
    TriageTier,
)
from app.db.models import SystemConfig
from app.services.masking import MASKED_PERSON

CONFIG_GREEN_THRESHOLD: Final[str] = "green_threshold"
CONFIG_YELLOW_THRESHOLD: Final[str] = "yellow_threshold"
CONFIG_ALLOW_WARN_COUNT: Final[str] = "allow_warn_count"

#: ゲート ID（§3.2 の表と同じ順序。監査スナップショットのキーにも使う）
GATE_IDS: Final[tuple[str, ...]] = ("G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8")

#: LLM の失敗状態 → `status_detail`（§3.4 の障害種別）
_STATUS_DETAIL_BY_LLM_STATUS: Final[Mapping[str, str]] = {
    LlmCallStatus.TIMEOUT.value: STATUS_DETAIL_MODEL_TIMEOUT,
    LlmCallStatus.UPSTREAM_ERROR.value: STATUS_DETAIL_UPSTREAM_ERROR,
    LlmCallStatus.INVALID_SCHEMA.value: STATUS_DETAIL_INVALID_SCHEMA,
}


class Stage4ConfigurationError(RuntimeError):
    """`system_configs` の閾値が無い / 型が不正（既定値で進めない）。"""


@dataclass(frozen=True)
class Thresholds:
    """判定に使う運用値（§4.14）。"""

    green: float
    yellow: float
    allow_warn_count: int


@dataclass(frozen=True)
class GateResult:
    """ゲート 1 つの結果（`output_snapshot` に残す）。"""

    gate: str
    passed: bool
    reason: str


@dataclass(frozen=True)
class DecisionInput:
    """Stage 4 の入力（Stage 2・3 の結果と設定値をここへ集める）。"""

    blocking_count: int
    warn_count: int
    thresholds: Thresholds
    retrieval_count: int
    refs_grounded: bool
    llm_mode: str
    llm_status: str
    llm_confidence: float | None
    llm_decision: str | None
    auto_approve_allowed: bool | None
    account_matched: bool
    unverified_person_names: bool = False
    person_name_candidate_count: int = 0
    unexpected_exception: bool = False


@dataclass(frozen=True)
class DecisionOutcome:
    """Stage 4 の結論（`expense_claims` へ書き戻す値と、根拠のスナップショット）。"""

    triage_tier: TriageTier
    status: ClaimStatus
    score: float | None
    status_detail: str | None
    gates: tuple[GateResult, ...]
    caps: tuple[str, ...] = ()

    @property
    def is_auto_approved(self) -> bool:
        return self.status is ClaimStatus.AUTO_APPROVED

    def to_snapshot(self) -> dict[str, Any]:
        """`audit_logs.output_snapshot` に載せる形（PII を含めない）。"""
        return {
            "triage_tier": self.triage_tier.value,
            "status": self.status.value,
            "score": self.score,
            "status_detail": self.status_detail,
            "caps": list(self.caps),
            "gates": [
                {"gate": gate.gate, "passed": gate.passed, "reason": gate.reason}
                for gate in self.gates
            ],
        }


def _gate(gate: str, passed: bool, reason: str) -> GateResult:
    return GateResult(gate=gate, passed=passed, reason=reason)


def _red(
    *,
    gates: list[GateResult],
    status_detail: str,
    score: float | None = None,
    caps: tuple[str, ...] = (),
) -> DecisionOutcome:
    return DecisionOutcome(
        triage_tier=TriageTier.RED,
        status=ClaimStatus.NEEDS_REVIEW_RED,
        score=score,
        status_detail=status_detail,
        gates=tuple(gates),
        caps=caps,
    )


def _clamp(value: float) -> float:
    return max(SCORE_MIN, min(SCORE_MAX, value))


def decide(inputs: DecisionInput) -> DecisionOutcome:
    """§5.6 のスコア合成とトリアージ（**唯一の判定実装**）。"""
    thresholds = inputs.thresholds
    gates: list[GateResult] = []

    # G1 決定論: BLOCK があれば Stage 3 に進まない（§3.2 / §3.3）
    g1 = inputs.blocking_count == 0
    gates.append(_gate("G1", g1, "blocking=0" if g1 else "blocking>0"))
    if not g1:
        return DecisionOutcome(
            triage_tier=TriageTier.RETURNED,
            status=ClaimStatus.RETURNED_BY_AI,
            score=0.0,
            status_detail=None,
            gates=tuple(gates),
        )

    # M2-R1: 辞書に無い個人名（マスクされなかった同席者名）は fail-closed で RED（§5.1）
    gates.append(
        _gate(
            "G8",
            not inputs.unverified_person_names and not inputs.unexpected_exception,
            "no_exception"
            if not inputs.unexpected_exception
            else "unexpected_exception",
        )
    )
    if inputs.unverified_person_names:
        return _red(
            gates=gates,
            status_detail=STATUS_DETAIL_UNVERIFIED_PERSON_NAME,
            score=0.0,
        )
    if inputs.unexpected_exception:
        return _red(gates=gates, status_detail=STATUS_DETAIL_SYSTEM_ERROR, score=0.0)

    # G3 根拠: 0 件 or LLM の引用が実際の検索結果と不一致なら根拠なし（§5.5.2）
    g3 = inputs.retrieval_count > 0 and inputs.refs_grounded
    gates.append(
        _gate(
            "G3",
            g3,
            "evidence_present"
            if inputs.retrieval_count > 0 and inputs.refs_grounded
            else ("no_rag_hit" if inputs.retrieval_count == 0 else "ref_codes_mismatch"),
        )
    )
    if not g3:
        return _red(gates=gates, status_detail=STATUS_DETAIL_UNKNOWN_RAG, score=0.0)

    # G5 実経路: MOCK / FALLBACK / 失敗は自動承認しない（§3.2 G5）
    g5 = inputs.llm_mode == LlmMode.REAL.value and inputs.llm_status == LlmCallStatus.SUCCESS.value
    gates.append(
        _gate(
            "G5",
            g5,
            "real_success"
            if g5
            else f"mode={inputs.llm_mode}/status={inputs.llm_status}",
        )
    )
    if inputs.llm_mode != LlmMode.REAL.value:
        return _red(gates=gates, status_detail=STATUS_DETAIL_MOCK_LLM, score=0.0)
    if inputs.llm_status != LlmCallStatus.SUCCESS.value:
        return _red(
            gates=gates,
            status_detail=_STATUS_DETAIL_BY_LLM_STATUS.get(
                inputs.llm_status, STATUS_DETAIL_UPSTREAM_ERROR
            ),
            score=0.0,
        )

    # decision=UNKNOWN は fail-closed（§5.5.2）
    if inputs.llm_decision == "UNKNOWN":
        gates.append(_gate("G4", False, "decision_unknown"))
        return _red(gates=gates, status_detail=STATUS_DETAIL_UNKNOWN_RAG, score=0.0)

    # G2 警告量: 2 件以上（allow_warn_count 既定 2）は RED。1 件は 0.92 キャップ
    g2_passed = not (
        inputs.warn_count > 0 and inputs.warn_count >= thresholds.allow_warn_count
    )
    gates.append(
        _gate(
            "G2",
            g2_passed,
            f"warn={inputs.warn_count}/allow={thresholds.allow_warn_count}",
        )
    )
    if not g2_passed:
        return _red(gates=gates, status_detail=STATUS_DETAIL_WARN_OVER_LIMIT, score=0.0)

    # 総合スコア（決定論が支配・LLM は上乗せ）
    score = _clamp(float(inputs.llm_confidence if inputs.llm_confidence is not None else 0.0))
    caps: list[str] = []

    # G6 科目一致: 不一致は 0.86 キャップ（最高で YELLOW）
    gates.append(_gate("G6", inputs.account_matched, "account_matched"))
    if not inputs.account_matched:
        score = min(score, SCORE_ACCOUNT_MISMATCH_CAP)
        caps.append("G6_ACCOUNT_MISMATCH")

    # G4 LLM 拒否権: 0.90 キャップ（Green 不可）
    veto_allowed = inputs.auto_approve_allowed is True
    gates.append(
        _gate("G4", veto_allowed, "auto_approve_allowed" if veto_allowed else "veto")
    )
    if not veto_allowed:
        score = min(score, SCORE_VETO_CAP)
        caps.append("G4_VETO")

    # G2 の 1 件キャップ（Yellow 上限）
    if inputs.warn_count == 1:
        score = min(score, SCORE_WARN_ONE_CAP)
        caps.append("G2_WARN_ONE")

    score = _clamp(score)

    # G7 閾値
    if score >= thresholds.green:
        gates.append(_gate("G7", True, f"score={score:.4f}>=green={thresholds.green:.4f}"))
        return DecisionOutcome(
            triage_tier=TriageTier.GREEN,
            status=ClaimStatus.AUTO_APPROVED,
            score=score,
            status_detail=None,
            gates=tuple(gates),
            caps=tuple(caps),
        )

    gates.append(_gate("G7", False, f"score={score:.4f}<green={thresholds.green:.4f}"))
    if score >= thresholds.yellow:
        return DecisionOutcome(
            triage_tier=TriageTier.YELLOW,
            status=ClaimStatus.NEEDS_REVIEW_YELLOW,
            score=score,
            status_detail=None,
            gates=tuple(gates),
            caps=tuple(caps),
        )
    return DecisionOutcome(
        triage_tier=TriageTier.RED,
        status=ClaimStatus.NEEDS_REVIEW_RED,
        score=score,
        status_detail=None,
        gates=tuple(gates),
        caps=tuple(caps),
    )


def has_unverified_person_names(attendees_json: Any) -> bool:
    """マスクされなかった同席者名（辞書外の個人名）を検出する（M2-R1 / §5.1 の fail-closed）。

    `attendees_json.attendee_names_masked` は**マスク後の値**しか持たない。値が入っているのに
    `[MASKED_PERSON]` を含まないなら、辞書に無い名前がそのまま残った＝検出できなかった、と扱う。
    """
    if not isinstance(attendees_json, Mapping):
        return False
    names = attendees_json.get("attendee_names_masked")
    if not isinstance(names, list):
        return False
    for name in names:
        text = str(name).strip()
        if text and MASKED_PERSON not in text:
            return True
    return False


#: 氏名のラベル（OCR 本文・摘要に現れる形。§5.1 の辞書で拾えなかった名前を候補化する）
PERSON_NAME_LABELS: Final[tuple[str, ...]] = ("担当者", "氏名", "宛名", "お名前")
#: 候補から除く法人・組織の語尾（会社名を個人名として数えない。M2-R1）
CORPORATE_WORDS: Final[tuple[str, ...]] = (
    "株式会社",
    "有限会社",
    "合同会社",
    "商事",
    "銀行",
    "会社",
    "法人",
    "組合",
    "事務所",
    "支店",
    "本店",
    "ホテル",
    "サービス",
    "システム",
    "センター",
    "財団",
    "協会",
    "研究所",
    "店",
)
#: 敬称（付いている 2〜4 字の漢字列を氏名候補として拾う）
PERSON_HONORIFICS: Final[tuple[str, ...]] = ("様", "さん", "氏", "君", "くん")
#: 漢字の氏名候補（姓 + 名の 2 連結まで。長すぎる語は会社名として扱う）
_KANJI_NAME: Final[str] = r"[\u4e00-\u9fff]{2,4}"
_LABELED_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(
    rf"(?:{'|'.join(PERSON_NAME_LABELS)})\s*[:：]?\s*({_KANJI_NAME}(?:[\s　]+{_KANJI_NAME})?)"
)
_HONORIFIC_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(
    rf"({_KANJI_NAME}(?:[\s　]+{_KANJI_NAME})?)\s*(?:{'|'.join(PERSON_HONORIFICS)})"
)


def find_person_name_candidates(text: str) -> tuple[str, ...]:
    """本文から「辞書で拾えなかった氏名の候補」を抽出する（M2-R1 の検出器）。

    ラベル付き（`担当者:` / `氏名:` / `宛名:`）と敬称付き（`様` / `さん` / `氏` …）の
    2〜4 字漢字列を候補にし、**法人格・組織の語尾を含む語は除外**する（会社名を個人名と
    誤検出して RED にしないため）。
    """
    candidates: list[str] = []
    for pattern in (_LABELED_NAME_PATTERN, _HONORIFIC_NAME_PATTERN):
        for matched in pattern.finditer(text):
            name = matched.group(1).strip()
            if not name or any(word in name for word in CORPORATE_WORDS):
                continue
            if name not in candidates:
                candidates.append(name)
    return tuple(candidates)


def detect_unmasked_person_names(texts: Iterable[str]) -> tuple[str, ...]:
    """複数のマスク済み本文から、残ってしまった氏名候補を集める（決定的な順序）。"""
    found: list[str] = []
    for text in texts:
        for candidate in find_person_name_candidates(text):
            if candidate not in found:
                found.append(candidate)
    return tuple(found)


async def _read_float(db: AsyncSession, key: str) -> float:
    row = await db.get(SystemConfig, key)
    if row is None:
        raise Stage4ConfigurationError(f"system_configs に {key} が無い")
    if row.value_type not in (ConfigValueType.FLOAT.value, ConfigValueType.INT.value):
        raise Stage4ConfigurationError(f"system_configs {key} は数値でなければならない")
    try:
        return float(str(row.value))
    except ValueError as exc:
        raise Stage4ConfigurationError(f"system_configs {key} の値が数値でない") from exc


async def _read_int(db: AsyncSession, key: str) -> int:
    row = await db.get(SystemConfig, key)
    if row is None:
        raise Stage4ConfigurationError(f"system_configs に {key} が無い")
    if row.value_type != ConfigValueType.INT.value:
        raise Stage4ConfigurationError(f"system_configs {key} は int でなければならない")
    try:
        return int(str(row.value))
    except ValueError as exc:
        raise Stage4ConfigurationError(f"system_configs {key} の値が int でない") from exc


async def load_thresholds(db: AsyncSession) -> Thresholds:
    """`system_configs` から閾値と WARN 上限を読む（§4.14。値は設定データが正）。"""
    green = await _read_float(db, CONFIG_GREEN_THRESHOLD)
    yellow = await _read_float(db, CONFIG_YELLOW_THRESHOLD)
    allow_warn = await _read_int(db, CONFIG_ALLOW_WARN_COUNT)
    if not (SCORE_MIN <= yellow < green <= SCORE_MAX):
        raise Stage4ConfigurationError("yellow_threshold < green_threshold を満たさない")
    return Thresholds(green=green, yellow=yellow, allow_warn_count=allow_warn)


def build_decision_input(
    *,
    blocking_count: int,
    warn_count: int,
    thresholds: Thresholds,
    retrieval_count: int,
    refs_grounded: bool,
    llm_mode: str,
    llm_status: str,
    llm_confidence: float | None,
    llm_decision: str | None,
    auto_approve_allowed: bool | None,
    selected_account_code: str,
    recommended_account_code: str | None,
    attendees_json: Any,
    person_name_candidates: tuple[str, ...] = (),
    today: date | None = None,
) -> DecisionInput:
    """Stage 2/3 の結果から Stage 4 の入力を組み立てる（`today` は将来の拡張用に受ける）。"""
    del today
    return DecisionInput(
        blocking_count=blocking_count,
        warn_count=warn_count,
        thresholds=thresholds,
        retrieval_count=retrieval_count,
        refs_grounded=refs_grounded,
        llm_mode=llm_mode,
        llm_status=llm_status,
        llm_confidence=llm_confidence,
        llm_decision=llm_decision,
        auto_approve_allowed=auto_approve_allowed,
        account_matched=(
            recommended_account_code is not None
            and recommended_account_code == selected_account_code
        ),
        unverified_person_names=(
            bool(person_name_candidates) or has_unverified_person_names(attendees_json)
        ),
        person_name_candidate_count=len(person_name_candidates),
    )
