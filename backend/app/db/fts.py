"""FTS5（`knowledge_chunks_fts`）への問い合わせ口（設計書 §4.15 / §5.5.1）。

生 SQL は**このモジュールにだけ**置く（`.agents/08` §1: FTS5 は `app/db/` に集約する）。
サービス層は `search_knowledge_chunk_ids()` を呼び、業務上の絞り込み（有効期間・版数）は
ORM 側で行う（`app/services/stage3_rag.py`）。
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import FTS_TABLE_NAME

#: MATCH 式を渡して `(rowid, bm25)` を取る（bm25 は負値で、小さいほど良い）
_SEARCH_SQL: Final[str] = (
    f"SELECT rowid, bm25({FTS_TABLE_NAME}) AS score FROM {FTS_TABLE_NAME} "
    f"WHERE {FTS_TABLE_NAME} MATCH :match_query ORDER BY score LIMIT :limit"
)


async def search_knowledge_chunk_ids(
    db: AsyncSession, *, match_query: str, limit: int
) -> list[tuple[int, float]]:
    """FTS5 の上位候補を `(chunk_id, bm25)` で返す（候補 0 件なら空）。

    `match_query` は `stage3_rag.build_match_query()` が組み立てた語句式
    （外部入力の生値は渡さない）。不正な MATCH 式は 0 件として扱う
    （fail-closed。検索できない＝根拠なし）。
    """
    if not match_query.strip():
        return []
    try:
        result = await db.execute(text(_SEARCH_SQL), {"match_query": match_query, "limit": limit})
    except Exception:  # noqa: BLE001 - FTS5 の構文エラーは「根拠なし」に倒す（§3.2 G3）
        return []
    return [(int(rowid), float(score)) for rowid, score in result.all()]
