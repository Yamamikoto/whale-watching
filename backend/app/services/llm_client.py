"""Stage 3 の LLM 呼び出し（設計書 §5.5.2 / §3.4 / §4.12）。

- **REAL と MOCK の分岐は `app.config.resolve_llm_mode()` が正**（鍵の有無・接続先設定で決まる）。
  MOCK は決定的なフォールバックで、**自動承認の判断には使わない**（G5 で RED になる）。
- REAL は OpenAI 互換の Structured Outputs（`response_format=json_schema`）。応答は Pydantic で
  検証し、**検証を通ったものだけ**を採用する（§5.5.2）。検証失敗は `INVALID_SCHEMA`。
- タイムアウト・5xx は **2 回リトライ（2s / 5s）**（§3.4）。尽きたら `TIMEOUT` /
  `UPSTREAM_ERROR` を返し、呼び出し側が決定論のみで RED にする。
- **送るのはマスク済みの値だけ**（`request_masked`）。生 OCR・氏名・カード等は組み立てない
  （§5.5.2 / §4.12）。秘密値（API キー）と接続先ホストはログ・応答・例外文に出さない。
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import Settings, get_settings, resolve_llm_mode
from app.constants import (
    LLM_MAX_ATTEMPTS,
    LLM_MAX_HIGHLIGHT_POINTS,
    LLM_PROMPT_VERSION,
    LLM_PROVIDER,
    LLM_RETRY_BACKOFF_SECONDS,
    LLM_SCHEMA_VERSION,
    LLM_TIMEOUT_SECONDS,
    MOCK_LLM_CONFIDENCE,
    MOCK_LLM_MODEL,
    LlmCallStatus,
    LlmMode,
)

#: 秒 → ミリ秒（レイテンシの単位換算。業務の閾値ではない）
MILLISECONDS_PER_SECOND: Final[int] = 1000


class LlmSchemaError(ValueError):
    """LLM 応答がスキーマに合わない（`INVALID_SCHEMA` に落とす）。"""


class LlmReasoning(BaseModel):
    """§5.5.2 の構造化応答（**検証を通ったものだけ採用する**）。"""

    model_config = ConfigDict(extra="forbid")

    recommended_account_code: str = Field(min_length=1, max_length=20)
    recommended_account_name: str = Field(min_length=1, max_length=100)
    is_account_matched: bool
    confidence: float = Field(ge=0.0, le=1.0)
    auto_approve_allowed: bool
    veto_reason: str | None = Field(default=None, max_length=500)
    decision: Literal["APPROVE_CANDIDATE", "REVIEW", "UNKNOWN"]
    reasoning: str = Field(min_length=1, max_length=2000)
    highlight_points: list[str] = Field(default_factory=list, max_length=LLM_MAX_HIGHLIGHT_POINTS)
    rag_ref_codes: list[str] = Field(default_factory=list, max_length=50)
    schema_version: str = LLM_SCHEMA_VERSION


@dataclass(frozen=True)
class LlmItem:
    """LLM に渡す明細（マスク済みの値だけ。§5.5.2）。"""

    item_kind: str
    vendor_name_masked: str
    amount_incl_tax: int
    tax_rate: int


@dataclass(frozen=True)
class LlmRequest:
    """LLM へ渡す材料（すべてマスク済み。生 OCR は持たない）。"""

    purpose_masked_text: str
    selected_account_code: str
    selected_account_name: str
    department: str
    items: tuple[LlmItem, ...]
    internal_count: int | None
    external_count: int | None
    external_companies: tuple[str, ...]
    rag_ref_codes: tuple[str, ...]

    def to_masked_payload(self) -> dict[str, Any]:
        """`llm_calls.request_masked` に保存する形（§4.12。原文を含まない）。"""
        return {
            "purpose_masked_text": self.purpose_masked_text,
            "selected_account_code": self.selected_account_code,
            "selected_account_name": self.selected_account_name,
            "department": self.department,
            "attendees": {
                "internal": self.internal_count,
                "external": self.external_count,
                "external_companies": list(self.external_companies),
            },
            "items": [
                {
                    "item_kind": item.item_kind,
                    "vendor_name_masked": item.vendor_name_masked,
                    "amount_incl_tax": item.amount_incl_tax,
                    "tax_rate": item.tax_rate,
                }
                for item in self.items
            ],
            "rag_ref_codes": list(self.rag_ref_codes),
        }


@dataclass(frozen=True)
class LlmOutcome:
    """1 回の推論結果（呼び出し側が `llm_calls` に保存し、Stage 4 がゲートに使う）。"""

    mode: LlmMode
    status: LlmCallStatus
    parsed: LlmReasoning | None
    attempts: int
    max_attempts: int
    model: str
    prompt_version: str
    schema_version: str
    request_masked: dict[str, Any]
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    error_detail: str | None = None


#: 構造化出力の JSON Schema（`LlmReasoning` と一致させる。`strict=True` で送る）
_JSON_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "recommended_account_code",
        "recommended_account_name",
        "is_account_matched",
        "confidence",
        "auto_approve_allowed",
        "decision",
        "reasoning",
        "highlight_points",
        "rag_ref_codes",
        "schema_version",
    ],
    "properties": {
        "recommended_account_code": {"type": "string"},
        "recommended_account_name": {"type": "string"},
        "is_account_matched": {"type": "boolean"},
        "confidence": {"type": "number"},
        "auto_approve_allowed": {"type": "boolean"},
        "veto_reason": {"type": ["string", "null"]},
        "decision": {"type": "string", "enum": ["APPROVE_CANDIDATE", "REVIEW", "UNKNOWN"]},
        "reasoning": {"type": "string"},
        "highlight_points": {"type": "array", "items": {"type": "string"}},
        "rag_ref_codes": {"type": "array", "items": {"type": "string"}},
        "schema_version": {"type": "string"},
    },
}

_SYSTEM_PROMPT: Final[str] = (
    "あなたは経費精算の判定補助である。与えられたマスク済みの申請内容と RAG 根拠だけを見て、"
    "推奨勘定科目・確信度・拒否権（auto_approve_allowed）を判定する。\n"
    "出力は **JSON オブジェクト 1 個のみ**。前置き・説明・Markdown・コードフェンス（```）・"
    "JSON 以外の文字を一切含めない。余計なキーを追加しない。\n"
    "必須キー（型と値域を厳守）:\n"
    '- recommended_account_code: string\n'
    '- recommended_account_name: string\n'
    '- is_account_matched: boolean（選択科目と推奨科目が一致するか）\n'
    '- confidence: number（0.0〜1.0）\n'
    '- auto_approve_allowed: boolean（自動承認してよいか）\n'
    '- veto_reason: string | null（拒否理由。無ければ null）\n'
    '- decision: "APPROVE_CANDIDATE" | "REVIEW" | "UNKNOWN" のいずれか\n'
    '- reasoning: string（日本語の簡潔な根拠）\n'
    '- highlight_points: string[]（最大 3 件）\n'
    '- rag_ref_codes: string[]（参照した RAG の code）\n'
    '- schema_version: "v2" 固定\n'
    '根拠が無い場合は decision="UNKNOWN"、auto_approve_allowed=false とする。\n'
    "同席者数は入力の attendees（internal / external）を正とする。"
    "使途文に「客先」「打合せ」等の表現があっても、attendees の人数だけを理由に confidence を下げない。\n"
    "confidence の目安（当てはまる範囲の値を使う）:\n"
    "- **RAG の ref code が 2 件以上あり、科目が一致し、金額・期限・税区分・同席者に問題が無い場合は、"
    "confidence を 0.95〜0.99 とし、auto_approve_allowed=true、decision=\"APPROVE_CANDIDATE\" とする**\n"
    "- 根拠はあるが確認点が残る場合は 0.80〜0.94 とし、decision=\"REVIEW\"、auto_approve_allowed=false\n"
    "- 根拠不足・不整合は 0.00〜0.79 とし、decision=\"UNKNOWN\"、auto_approve_allowed=false\n"
    "出力例1（根拠が揃っている場合）:\n"
    '{"recommended_account_code":"5110","recommended_account_name":"旅費交通費",'
    '"is_account_matched":true,"confidence":0.96,"auto_approve_allowed":true,'
    '"veto_reason":null,"decision":"APPROVE_CANDIDATE",'
    '"reasoning":"出張旅費で科目も一致し、規程の範囲内である。","highlight_points":["出張旅費"],'
    '"rag_ref_codes":["POL-TRAVEL-01"],"schema_version":"v2"}\n'
    "出力例2（根拠が不足している場合）:\n"
    '{"recommended_account_code":"5190","recommended_account_name":"雑費",'
    '"is_account_matched":false,"confidence":0.2,"auto_approve_allowed":false,'
    '"veto_reason":"RAG 根拠が無い","decision":"UNKNOWN",'
    '"reasoning":"参照できる規程・過去仕訳が無い。","highlight_points":[],'
    '"rag_ref_codes":[],"schema_version":"v2"}'
)


def _mock_reasoning(request: LlmRequest) -> LlmReasoning:
    """MOCK 経路の決定的な応答（同じ入力なら常に同じ結果。§3.4）。"""
    highlights: list[str] = []
    if request.external_count:
        highlights.append(f"社外の同席者 {request.external_count} 名を含む")
    if len(request.items) > 1:
        highlights.append(f"明細 {len(request.items)} 件")
    if request.rag_ref_codes:
        highlights.append(f"参照した規程・過去仕訳 {len(request.rag_ref_codes)} 件")
    return LlmReasoning(
        recommended_account_code=request.selected_account_code,
        recommended_account_name=request.selected_account_name,
        is_account_matched=True,
        confidence=MOCK_LLM_CONFIDENCE,
        auto_approve_allowed=False,
        veto_reason="モック経路（実モデル未使用）のため自動承認しません",
        decision="REVIEW",
        reasoning="モック推論: 申請者の選択科目をそのまま返す決定的なデモ結果である。",
        highlight_points=highlights[:LLM_MAX_HIGHLIGHT_POINTS],
        rag_ref_codes=list(request.rag_ref_codes),
        schema_version=LLM_SCHEMA_VERSION,
    )


def _messages(request: LlmRequest) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps(request.to_masked_payload(), ensure_ascii=False),
        },
    ]


def _extract_content(body: Mapping[str, Any]) -> str:
    """Chat Completions の応答から本文を取り出す（形が違えば `LlmSchemaError`）。"""
    try:
        choices = body["choices"]
        message = choices[0]["message"]
        content = message["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LlmSchemaError("応答の形が想定と違う") from exc
    if not isinstance(content, str):
        raise LlmSchemaError("応答本文が文字列ではない")
    return content


def _json_object_text(content: str) -> str:
    """本文から JSON オブジェクト部分を取り出す（前置き・コードフェンスを許容）。

    ローカルモデルは指示に反して説明文や ``` を付けることがある。**抽出後に
    Pydantic で厳密に検証**するため、スキーマ違反は従来どおり `INVALID_SCHEMA` になる。
    """
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise LlmSchemaError("JSON オブジェクトが見つからない")
    return text[start : end + 1]


def _extract_usage(body: Mapping[str, Any]) -> tuple[int | None, int | None]:
    usage = body.get("usage")
    if not isinstance(usage, Mapping):
        return None, None
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    return (
        int(prompt_tokens) if isinstance(prompt_tokens, int) else None,
        int(completion_tokens) if isinstance(completion_tokens, int) else None,
    )


class LlmClient:
    """LLM 呼び出しの口（テストは transport と sleep を差し替える）。"""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._sleep = sleep

    def _current_settings(self) -> Settings:
        return self._settings if self._settings is not None else get_settings()

    def mode(self) -> LlmMode:
        """REAL / MOCK の判定（`config.resolve_llm_mode` が唯一の規則）。"""
        return LlmMode(resolve_llm_mode(self._current_settings()))

    async def infer(self, request: LlmRequest, *, mode: LlmMode | None = None) -> LlmOutcome:
        """マスク済みの材料から構造化推論を得る。例外は投げず、状態を結果に載せて返す。"""
        settings = self._current_settings()
        resolved = mode or self.mode()
        request_masked = request.to_masked_payload()
        started_at = time.perf_counter()

        if resolved is LlmMode.MOCK:
            parsed = _mock_reasoning(request)
            return LlmOutcome(
                mode=resolved,
                status=LlmCallStatus.SKIPPED,
                parsed=parsed,
                attempts=0,
                max_attempts=LLM_MAX_ATTEMPTS,
                model=MOCK_LLM_MODEL,
                prompt_version=LLM_PROMPT_VERSION,
                schema_version=LLM_SCHEMA_VERSION,
                request_masked=request_masked,
                input_tokens=None,
                output_tokens=None,
                latency_ms=int((time.perf_counter() - started_at) * MILLISECONDS_PER_SECOND),
                error_detail=None,
            )

        return await self._infer_real(settings, request, request_masked, started_at)

    async def _infer_real(
        self,
        settings: Settings,
        request: LlmRequest,
        request_masked: dict[str, Any],
        started_at: float,
    ) -> LlmOutcome:
        """REAL 経路（Structured Outputs + リトライ）。"""
        model = settings.llm_model
        status = LlmCallStatus.UPSTREAM_ERROR
        detail: str | None = None
        attempts = 0
        input_tokens: int | None = None
        output_tokens: int | None = None

        async with httpx.AsyncClient(
            transport=self._transport, timeout=LLM_TIMEOUT_SECONDS
        ) as client:
            for attempts in range(1, LLM_MAX_ATTEMPTS + 1):
                try:
                    response = await client.post(
                        f"{settings.llm_base_url.rstrip('/')}/chat/completions",
                        json={
                            "model": model,
                            "messages": _messages(request),
                            # 思考（reasoning）と本文の両方に予算を確保する。極小だと content が空になる。
                            "max_tokens": 2048,
                            "temperature": 0,
                            "response_format": {
                                "type": "json_schema",
                                "json_schema": {
                                    "name": "expense_reasoning",
                                    "strict": True,
                                    "schema": _JSON_SCHEMA,
                                },
                            },
                        },
                        headers={
                            "Authorization": f"Bearer {settings.openai_api_key}",
                            "Content-Type": "application/json",
                        },
                    )
                except httpx.TimeoutException:
                    status, detail = LlmCallStatus.TIMEOUT, "timeout"
                except httpx.HTTPError:
                    status, detail = LlmCallStatus.UPSTREAM_ERROR, "transport"
                else:
                    if response.status_code >= 500 or response.status_code == 429:
                        status = LlmCallStatus.UPSTREAM_ERROR
                        detail = f"http_{response.status_code}"
                    elif response.status_code >= 400:
                        # 4xx はリトライしない（設定・入力の問題。§3.4）
                        return self._outcome(
                            LlmCallStatus.UPSTREAM_ERROR,
                            None,
                            attempts,
                            model,
                            request_masked,
                            None,
                            None,
                            started_at,
                            f"http_{response.status_code}",
                        )
                    else:
                        try:
                            body = response.json()
                            content = _extract_content(body)
                            parsed = LlmReasoning.model_validate_json(
                                _json_object_text(content)
                            )
                        except (ValueError, LlmSchemaError, ValidationError):
                            return self._outcome(
                                LlmCallStatus.INVALID_SCHEMA,
                                None,
                                attempts,
                                model,
                                request_masked,
                                None,
                                None,
                                started_at,
                                "invalid_schema",
                            )
                        input_tokens, output_tokens = _extract_usage(body)
                        return self._outcome(
                            LlmCallStatus.SUCCESS,
                            parsed,
                            attempts,
                            model,
                            request_masked,
                            input_tokens,
                            output_tokens,
                            started_at,
                            None,
                        )

                if attempts < LLM_MAX_ATTEMPTS:
                    await self._backoff(attempts)

        return self._outcome(
            status,
            None,
            attempts,
            model,
            request_masked,
            input_tokens,
            output_tokens,
            started_at,
            detail,
        )

    async def _backoff(self, attempt: int) -> None:
        delay = LLM_RETRY_BACKOFF_SECONDS[attempt - 1]
        if self._sleep is not None:
            await self._sleep(delay)
        else:
            import asyncio

            await asyncio.sleep(delay)

    def _outcome(
        self,
        status: LlmCallStatus,
        parsed: LlmReasoning | None,
        attempts: int,
        model: str,
        request_masked: dict[str, Any],
        input_tokens: int | None,
        output_tokens: int | None,
        started_at: float,
        detail: str | None,
    ) -> LlmOutcome:
        return LlmOutcome(
            mode=LlmMode.REAL,
            status=status,
            parsed=parsed,
            attempts=attempts,
            max_attempts=LLM_MAX_ATTEMPTS,
            model=model,
            prompt_version=LLM_PROMPT_VERSION,
            schema_version=LLM_SCHEMA_VERSION,
            request_masked=request_masked,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=int((time.perf_counter() - started_at) * MILLISECONDS_PER_SECOND),
            error_detail=detail,
        )


def get_llm_client() -> LlmClient:
    """既定のクライアント（テストはこの関数を差し替える）。"""
    return LlmClient()


__all__ = [
    "LLM_PROVIDER",
    "LlmClient",
    "LlmItem",
    "LlmOutcome",
    "LlmReasoning",
    "LlmRequest",
    "LlmSchemaError",
    "get_llm_client",
]
