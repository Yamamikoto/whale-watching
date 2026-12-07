"""Stage 3: RAG 検索と LLM 推論の接続（設計書 §5.5 / §4.10 / §4.12）。

- 検索は **FTS5（trigram）**。上位候補 20 件 → 業務フィルタ（有効・版数一致）→ 上位 3 件を
  `rag_retrievals` に **rank / score / backend / index_version / snippet_masked** で記録する。
  0 件なら根拠なし（呼び出し側＝Stage 4 が UNKNOWN として RED にする。§3.2 G3）。
- 検索クエリは **マスク済み本文のみ**（`purpose_masked_text` とマスク済み `vendor_name`）。
- LLM 呼び出しは `llm_client` に閉じる。送信ペイロードは `request_masked` として
  `llm_calls` に保存する（生 OCR は持たない）。
- **`rag_ref_codes` は本文の引用にすぎない**。実際の `rag_retrievals` と一致しない場合は
  根拠なし扱いにする（§5.5.2 / E5-04）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import (
    RAG_CANDIDATE_LIMIT,
    RAG_INDEX_VERSION,
    RAG_QUERY_MAX_TERMS,
    RAG_QUERY_TERM_MIN_LENGTH,
    RAG_SNIPPET_MAX_CHARS,
    RAG_TOP_K,
    KnowledgeSourceType,
    LlmCallPurpose,
    LlmMode,
    RagBackend,
)
from app.db.fts import search_knowledge_chunk_ids
from app.db.models import (
    ExpenseClaim,
    KnowledgeChunk,
    LlmCall,
    PastJournal,
    PolicyDocument,
    RagRetrieval,
    ReceiptItem,
)
from app.services import llm_client
from app.services.llm_client import LlmItem, LlmOutcome, LlmRequest
from app.services.stage2_rules import jst_calendar_date

logger = structlog.get_logger(__name__)

#: 検索語の切り出し（日本語の文字種は残し、記号・空白で区切る）
_TERM_SEPARATOR: Final[str] = r"[^\w\u3040-\u30ff\u4e00-\u9fff]+"
#: これより長い語は 3 文字窓に割る（trigram の索引に合わせる）
_LONG_TERM_THRESHOLD: Final[int] = 4


@dataclass(frozen=True)
class RagHit:
    """`rag_retrievals` に残す 1 件（§4.10 の列に対応する）。"""

    chunk_id: int
    source_type: str
    source_id: int
    source_code: str
    score: float
    snippet_masked: str
    rank: int


@dataclass(frozen=True)
class RetrievalOutcome:
    """Stage 3 の検索結果（G3 の根拠数は `len(hits)`）。"""

    query_masked_text: str
    hits: tuple[RagHit, ...]
    backend: RagBackend
    index_version: str

    @property
    def is_unknown(self) -> bool:
        """根拠 0 件（UNKNOWN として RED に倒す。§3.2 G3 / §3.4）。"""
        return not self.hits

    @property
    def source_codes(self) -> tuple[str, ...]:
        return tuple(hit.source_code for hit in self.hits)


@dataclass(frozen=True)
class Stage3Outcome:
    """Stage 3 全体（検索 + LLM + 根拠整合）。Stage 4 の入力になる。"""

    retrieval: RetrievalOutcome
    llm: LlmOutcome
    refs_grounded: bool
    llm_call_id: int | None


def build_match_query(text: str) -> str:
    """マスク済み本文から FTS5 の MATCH 式を作る（trigram の索引に合わせて語を割る）。

    trigram トークナイザは 3 文字単位で索引するため、長い日本語の語をそのまま 1 語の
    フレーズにすると一致しない。**3 文字以上の語はそのまま、長い語は 3 文字窓に割って**
    OR で並べる（語数は `RAG_QUERY_MAX_TERMS` で抑える）。
    """
    import re

    terms: list[str] = []

    def add(term: str) -> None:
        if len(term) >= RAG_QUERY_TERM_MIN_LENGTH and term not in terms:
            terms.append(term)

    for raw in re.split(_TERM_SEPARATOR, text):
        token = raw.strip()
        if len(token) < RAG_QUERY_TERM_MIN_LENGTH:
            continue
        if len(token) <= _LONG_TERM_THRESHOLD:
            add(token)
            continue
        for start in range(0, len(token) - RAG_QUERY_TERM_MIN_LENGTH + 1):
            add(token[start : start + RAG_QUERY_TERM_MIN_LENGTH])
            if len(terms) >= RAG_QUERY_MAX_TERMS:
                break
        if len(terms) >= RAG_QUERY_MAX_TERMS:
            break
    # 語は必ず引用符で囲む（FTS5 の演算子・記号を語として扱わせない）
    return " OR ".join(f'"{term}"' for term in terms[:RAG_QUERY_MAX_TERMS])


def _today(today: date | None) -> date:
    return today if today is not None else jst_calendar_date(datetime.now(UTC))


async def _source_codes(
    db: AsyncSession,
    chunks: list[KnowledgeChunk],
    *,
    today: date,
) -> dict[tuple[str, int], str]:
    """`(source_type, source_id)` → `source_code`。無効・期間外の規程は**除外**する（§5.5.1）。"""
    policy_ids = [
        int(chunk.source_id)
        for chunk in chunks
        if str(chunk.source_type) == KnowledgeSourceType.POLICY_DOC.value
    ]
    journal_ids = [
        int(chunk.source_id)
        for chunk in chunks
        if str(chunk.source_type) == KnowledgeSourceType.PAST_JOURNAL.value
    ]

    resolved: dict[tuple[str, int], str] = {}
    if policy_ids:
        for document in (
            await db.scalars(
                select(PolicyDocument).where(
                    PolicyDocument.id.in_(policy_ids),
                    PolicyDocument.is_active.is_(True),
                    (PolicyDocument.effective_from.is_(None))
                    | (PolicyDocument.effective_from <= today),
                    (PolicyDocument.effective_to.is_(None))
                    | (PolicyDocument.effective_to >= today),
                )
            )
        ).all():
            resolved[(KnowledgeSourceType.POLICY_DOC.value, int(document.id))] = str(
                document.doc_code
            )
    if journal_ids:
        for journal in (
            await db.scalars(select(PastJournal).where(PastJournal.id.in_(journal_ids)))
        ).all():
            resolved[(KnowledgeSourceType.PAST_JOURNAL.value, int(journal.id))] = str(
                journal.journal_code
            )
    return resolved


async def search_knowledge(
    db: AsyncSession,
    *,
    query_masked_text: str,
    candidate_limit: int = RAG_CANDIDATE_LIMIT,
    top_k: int = RAG_TOP_K,
    today: date | None = None,
) -> RetrievalOutcome:
    """FTS5 で候補を取り、有効・版数一致の上位 `top_k` 件を返す（決定的）。"""
    match_query = build_match_query(query_masked_text)
    candidates = await search_knowledge_chunk_ids(
        db, match_query=match_query, limit=candidate_limit
    )
    if not candidates:
        return RetrievalOutcome(
            query_masked_text=query_masked_text,
            hits=(),
            backend=RagBackend.SQLITE_FTS5,
            index_version=RAG_INDEX_VERSION,
        )

    raw_scores = {chunk_id: -score for chunk_id, score in candidates}
    chunk_ids = list(raw_scores)
    chunks = list(
        (
            await db.scalars(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.id.in_(chunk_ids),
                    KnowledgeChunk.is_active.is_(True),
                )
            )
        ).all()
    )
    # §5.5.3: 版数が一致しないチャンクは検索対象から除外する（埋め込み無し = NULL は許す）
    chunks = [
        chunk
        for chunk in chunks
        if chunk.meta_vector_version is None or str(chunk.meta_vector_version) == RAG_INDEX_VERSION
    ]
    resolved = await _source_codes(db, chunks, today=_today(today))
    ranked = sorted(
        (chunk for chunk in chunks if int(chunk.source_id) > 0),
        key=lambda chunk: (-raw_scores.get(int(chunk.id), 0.0), int(chunk.id)),
    )
    kept: list[tuple[KnowledgeChunk, str]] = []
    seen_codes: set[str] = set()
    for chunk in ranked:
        source_code = resolved.get((str(chunk.source_type), int(chunk.source_id)))
        if source_code is None:
            # 規程が無効・期間外などは根拠にしない（§5.5.1 の「現在有効なチャンクのみ」）
            continue
        if source_code in seen_codes:
            # 同じ根拠から複数チャンクを並べない（3 件は「3 つの根拠」にする）
            continue
        seen_codes.add(source_code)
        kept.append((chunk, source_code))
        if len(kept) >= top_k:
            break

    if not kept:
        return RetrievalOutcome(
            query_masked_text=query_masked_text,
            hits=(),
            backend=RagBackend.SQLITE_FTS5,
            index_version=RAG_INDEX_VERSION,
        )

    best = max(raw_scores.get(int(chunk.id), 0.0) for chunk, _code in kept)
    hits = tuple(
        RagHit(
            chunk_id=int(chunk.id),
            source_type=str(chunk.source_type),
            source_id=int(chunk.source_id),
            source_code=code,
            score=round(raw_scores.get(int(chunk.id), 0.0) / best, 6) if best > 0 else 0.0,
            snippet_masked=str(chunk.chunk_text)[:RAG_SNIPPET_MAX_CHARS],
            rank=index + 1,
        )
        for index, (chunk, code) in enumerate(kept)
    )
    return RetrievalOutcome(
        query_masked_text=query_masked_text,
        hits=hits,
        backend=RagBackend.SQLITE_FTS5,
        index_version=RAG_INDEX_VERSION,
    )


async def record_retrievals(
    db: AsyncSession,
    *,
    trace_id: str,
    claim_id: int,
    pipeline_run_id: int | None,
    outcome: RetrievalOutcome,
) -> int:
    """検索根拠を `rag_retrievals` に追記する（§4.10。0 件なら何も書かない）。"""
    for hit in outcome.hits:
        db.add(
            RagRetrieval(
                trace_id=trace_id,
                claim_id=claim_id,
                pipeline_run_id=pipeline_run_id,
                query_masked_text=outcome.query_masked_text,
                backend=outcome.backend.value,
                index_version=outcome.index_version,
                rank=hit.rank,
                source_type=hit.source_type,
                source_id=hit.source_id,
                source_code=hit.source_code,
                score=hit.score,
                snippet_masked=hit.snippet_masked,
            )
        )
    await db.flush()
    return len(outcome.hits)


async def record_llm_call(
    db: AsyncSession,
    *,
    trace_id: str,
    claim_id: int,
    pipeline_run_id: int,
    outcome: LlmOutcome,
    purpose: LlmCallPurpose = LlmCallPurpose.RAG_REASONING,
) -> int:
    """`llm_calls` に 1 行残す（§4.12。生応答は保存せず、検証済みの構造化結果だけを持つ）。"""
    row = LlmCall(
        trace_id=trace_id,
        claim_id=claim_id,
        pipeline_run_id=pipeline_run_id,
        purpose=purpose.value,
        provider=llm_client.LLM_PROVIDER,
        model=outcome.model,
        prompt_version=outcome.prompt_version,
        schema_version=outcome.schema_version,
        llm_mode=outcome.mode.value,
        attempt=outcome.attempts,
        max_attempts=outcome.max_attempts,
        status=outcome.status.value,
        request_masked=outcome.request_masked,
        response_parsed=(
            outcome.parsed.model_dump(mode="json") if outcome.parsed is not None else None
        ),
        input_tokens=outcome.input_tokens,
        output_tokens=outcome.output_tokens,
        cost_usd=None,
        latency_ms=outcome.latency_ms,
    )
    db.add(row)
    await db.flush()
    return int(row.id)


def build_query_text(claim: ExpenseClaim, items: list[ReceiptItem]) -> str:
    """検索クエリ（マスク済みの値だけ。§5.5.1 手順 1）。"""
    parts = [str(claim.purpose_masked_text)]
    for item in items:
        parts.append(str(item.vendor_name))
        parts.append(str(item.item_kind))
    return " ".join(part for part in parts if part)


def build_llm_request(
    *, claim: ExpenseClaim, items: list[ReceiptItem], account_name: str, retrieval: RetrievalOutcome
) -> LlmRequest:
    """LLM へ渡す（マスク済みの）材料を組み立てる（§5.5.2）。"""
    attendees = claim.attendees_json if isinstance(claim.attendees_json, dict) else {}
    internal = attendees.get("internal_count")
    external = attendees.get("external_count")
    companies = attendees.get("external_companies")
    return LlmRequest(
        purpose_masked_text=str(claim.purpose_masked_text),
        selected_account_code=str(claim.selected_account_code),
        selected_account_name=account_name,
        department=str(claim.department),
        items=tuple(
            LlmItem(
                item_kind=str(item.item_kind),
                vendor_name_masked=str(item.vendor_name),
                amount_incl_tax=int(item.amount_incl_tax),
                tax_rate=int(item.tax_rate),
            )
            for item in items
        ),
        internal_count=int(internal) if isinstance(internal, int) else None,
        external_count=int(external) if isinstance(external, int) else None,
        external_companies=tuple(str(name) for name in companies)
        if isinstance(companies, list)
        else (),
        rag_ref_codes=retrieval.source_codes,
    )


def refs_are_grounded(llm: LlmOutcome, retrieval: RetrievalOutcome) -> bool:
    """LLM の `rag_ref_codes` が実際の検索結果に含まれるか（§5.5.2 / E5-04）。"""
    if llm.parsed is None:
        return False
    actual = set(retrieval.source_codes)
    return set(llm.parsed.rag_ref_codes).issubset(actual)


async def run_stage3(
    db: AsyncSession,
    *,
    claim: ExpenseClaim,
    items: list[ReceiptItem],
    account_name: str,
    trace_id: str,
    pipeline_run_id: int,
    client: llm_client.LlmClient | None = None,
    mode: LlmMode | None = None,
) -> Stage3Outcome:
    """Stage 3 を実行する（検索 → 記録 → LLM → 記録）。"""
    query_text = build_query_text(claim, items)
    retrieval = await search_knowledge(db, query_masked_text=query_text)
    await record_retrievals(
        db,
        trace_id=trace_id,
        claim_id=int(claim.id),
        pipeline_run_id=pipeline_run_id,
        outcome=retrieval,
    )
    request = build_llm_request(
        claim=claim, items=items, account_name=account_name, retrieval=retrieval
    )
    llm = await (client or llm_client.get_llm_client()).infer(request, mode=mode)
    grounded = refs_are_grounded(llm, retrieval)
    llm_call_id = await record_llm_call(
        db,
        trace_id=trace_id,
        claim_id=int(claim.id),
        pipeline_run_id=pipeline_run_id,
        outcome=llm,
    )
    logger.info(
        "stage3 completed",
        trace_id=trace_id,
        rag_hits=len(retrieval.hits),
        llm_mode=llm.mode.value,
        llm_status=llm.status.value,
        refs_grounded=grounded,
    )
    return Stage3Outcome(
        retrieval=retrieval, llm=llm, refs_grounded=grounded, llm_call_id=llm_call_id
    )
