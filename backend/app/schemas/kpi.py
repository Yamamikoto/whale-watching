"""KPI 集計 API の応答スキーマ（設計書 §6.8 / §8.3 / §7.4）。

§8.3 の「検算」と同じ形にするための語を、値だけでなく定義ごとに応答に载せる:

- 指標ごとの **分子・分母（denominator）と目標値（thresholds）** を必ず含める（§8.3 の注記）。
- `llm_mode = MOCK` の判定は母集団から除外する（§8.3「デモと実結果を混ぜない」。件数だけ出す）。
- 値が計算できない（分母 0）ときは `value: null` とする（0 で割って見せかけの数値を作らない）。
- 応答は `Cache-Control: no-store`（§6.1。API 側で付ける）。個人名・PII は载せない。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class KpiThresholdValue(BaseModel):
    """`system_configs` の現在値（§6.8「`thresholds` の値を伴って返す」。§4.14 の列そのもの）。"""

    model_config = ConfigDict(extra="forbid")

    key: str
    value: str
    value_type: str
    allowed_min: str | None = None
    allowed_max: str | None = None
    description: str | None = None


class KpiMetric(BaseModel):
    """§8.3 の 1 指標（定義・分子・分母・目標・成立可否を同じ応答に入れる）。"""

    model_config = ConfigDict(extra="forbid")

    code: str
    label: str
    #: §8.3 の定義文（UI は §8.3 へのリンクとしてこの文言を出す。§7.4）
    definition: str
    #: 分母 0 のときは `null`（見せかけの 0 を作らない）
    value: float | None
    numerator: int | None
    denominator: int
    target_operator: str
    target_value: float
    #: 目標を満たすか（値が計算できないときは `null`）
    met: bool | None


class KpiResponse(BaseModel):
    """`GET /api/v1/audit/kpi` の応答（§6.8 / §8.3）。"""

    model_config = ConfigDict(extra="forbid")

    #: §6.8 の `dataset`（`DEMO-30`）。比較対象を応答側に必ず書く
    dataset: str
    #: 期間（JST 境界）。未指定は「過去 31 日」で、実際に変換した UTC 境界を返す
    period_from: datetime
    period_to: datetime
    period_timezone: str
    #: 対象を絞った語（未指定なら None。応答側で「何を見たか」を必ず明らかにする）
    department: str | None = None
    applicant_scope: bool = False
    #: KPI の母集団に入れた伝票件数（§8.3 の「検算」に分母として使う）
    population_claims: int
    #: 除外した `llm_mode = MOCK` の判定件数（§8.3 の注記を応答でも見せる）
    excluded_mock_claims: int
    metrics: list[KpiMetric] = Field(min_length=1)
    thresholds: list[KpiThresholdValue] = Field(default_factory=list)
    generated_at: datetime
