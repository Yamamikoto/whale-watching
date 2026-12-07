"""非同期 DB セッションと SQLite の PRAGMA（設計書 §2.1 / §4.0）。

- 接続ごとに `foreign_keys=ON` / `busy_timeout` / `journal_mode=WAL` を適用する（§4.0）。
- 生 SQL は「FTS5・トリガ・PRAGMA」に限り `app/db/` と `alembic/` に置く（08 §1）。
- エンジンは遅延生成する（テストが `DATABASE_URL` を差し替えてから初回接続できるようにする）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import ensure_data_dirs, get_settings
from app.constants import DB_BUSY_TIMEOUT_MS, DB_JOURNAL_MODE, SQLITE_TRIGRAM_MIN_VERSION


class UnsupportedSqliteError(RuntimeError):
    """SQLite の版・FTS5（trigram）が要件を満たさない（設計書 §4.15 / 未決事項 U-3）。"""


def check_sqlite_capabilities() -> None:
    """`tokenize='trigram'` が使える SQLite かを起動時に確認する（fail-fast）。

    U-3 は `trigram` で決定済み。使えない環境では bigram 前処理に切り替える必要があるため、
    黙って起動せず明示的に失敗させる。
    """
    version = sqlite3.sqlite_version_info
    if version < SQLITE_TRIGRAM_MIN_VERSION:
        raise UnsupportedSqliteError(
            "SQLite "
            + ".".join(str(part) for part in SQLITE_TRIGRAM_MIN_VERSION)
            + " 以上が必要です"
            f"（検出: {sqlite3.sqlite_version}）"
        )
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE VIRTUAL TABLE _fts_probe USING fts5(x, tokenize='trigram')")
        connection.execute("DROP TABLE _fts_probe")
    except sqlite3.OperationalError as exc:  # pragma: no cover - 環境依存（FTS5 無効ビルド）
        raise UnsupportedSqliteError(
            f"FTS5(trigram) を利用できません。SQLite のビルドを確認してください: {exc}"
        ) from exc
    finally:
        connection.close()


def _register_sqlite_pragmas(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS}")
            cursor.execute(f"PRAGMA journal_mode={DB_JOURNAL_MODE}")
        finally:
            cursor.close()


@lru_cache(maxsize=1)
def get_engine() -> AsyncEngine:
    """アプリが使う async engine（プロセス内で 1 つ）。"""
    ensure_data_dirs()
    engine = create_async_engine(get_settings().database_url)
    _register_sqlite_pragmas(engine)
    return engine


@lru_cache(maxsize=1)
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI の依存（読み取り専用のサービスに使う）。書き込みは `session_scope` を使う。"""
    factory = get_session_factory()
    async with factory() as session:
        yield session


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """単一トランザクションの境界（§6.0(d)）。例外時はロールバックする。"""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def ping_database() -> None:
    """接続確認用の最小クエリ（ヘルスチェック）。"""
    async with get_engine().connect() as connection:
        await connection.execute(text("SELECT 1"))


async def dispose_engine() -> None:
    """プロセス終了時に接続プールを破棄する。"""
    await get_engine().dispose()
