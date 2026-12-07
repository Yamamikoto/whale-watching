"""起動時のマイグレーション実行（設計書 §4.18 / ADR-15 / §8.2 J-M1〜M3）。

- **既存 DB を保護する**: head と一致していれば何もしない（冪等）。
- 適用が必要な場合のみ `alembic upgrade head` を実行し、適用予定リビジョンをログに出す。
- 失敗・head 不一致は `MigrationError` を送出して**アプリ起動を中断**する（fail-fast）。
- Alembic の `env.py` は内部で `asyncio.run` を使うため、イベントループのある
  FastAPI lifespan からは**スレッドに隔離して**呼ぶ（`asyncio.to_thread`）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Final

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from app.config import BACKEND_DIR, ensure_data_dirs, get_settings
from app.constants import FTS_TABLE_NAME

logger = logging.getLogger(__name__)

_ASYNC_SQLITE_PREFIX: Final[str] = "+aiosqlite"


class MigrationError(RuntimeError):
    """マイグレーションを完了できなかった（アプリは起動しない）。"""


def alembic_config(*, database_url: str | None = None) -> Config:
    """`alembic.ini` と接続先をまとめた Config を作る（テストは `database_url` を差し替える）。"""
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    configured_url = config.get_main_option("sqlalchemy.url")
    if database_url or not configured_url:
        config.set_main_option("sqlalchemy.url", database_url or get_settings().database_url)
    return config


def _sync_url(config: Config) -> str:
    url = config.get_main_option("sqlalchemy.url")
    if not url:  # pragma: no cover - alembic_config() が必ず設定する
        raise MigrationError("sqlalchemy.url が未設定です")
    return url.replace(_ASYNC_SQLITE_PREFIX, "")


def is_fts_internal_name(name: str | None) -> bool:
    """FTS5 の仮想表 `knowledge_chunks_fts` とその shadow 表か（Alembic の比較対象から外す）。"""
    if not name:
        return False
    return name == FTS_TABLE_NAME or name.startswith(f"{FTS_TABLE_NAME}_")


def head_revision(config: Config) -> str | None:
    """スクリプト上の head リビジョン。"""
    return ScriptDirectory.from_config(config).get_current_head()


def current_revision(config: Config) -> str | None:
    """DB に適用済みのリビジョン（未適用なら None）。"""
    execution = create_engine(_sync_url(config))
    try:
        with execution.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    finally:
        execution.dispose()


def pending_revisions(config: Config) -> list[str]:
    """適用予定リビジョン（新しい順）。ログ表示用。"""
    head = head_revision(config)
    if head is None:
        return []
    script = ScriptDirectory.from_config(config)
    lower = current_revision(config) or "base"
    return [revision.revision for revision in script.iterate_revisions(head, lower)]


def upgrade_to_head(config: Config) -> str:
    """head へ到達させる（冪等）。到達できない場合は `MigrationError`。"""
    try:
        return _apply_migrations(config)
    except MigrationError:
        raise
    except Exception as exc:  # noqa: BLE001 - どの失敗も「起動停止」に統一する（fail-fast）
        raise MigrationError(f"マイグレーションに失敗しました: {exc}") from exc


def _apply_migrations(config: Config) -> str:
    head = head_revision(config)
    if head is None:  # pragma: no cover - リビジョン未作成の異常状態
        raise MigrationError("Alembic の head リビジョンが見つかりません")
    current = current_revision(config)
    if current == head:
        logger.info("schema already at head", extra={"revision": head})
        return head
    pending = pending_revisions(config)
    logger.info("applying migrations", extra={"current": current, "head": head, "pending": pending})
    command.upgrade(config, "head")
    verified = current_revision(config)
    if verified != head:
        raise MigrationError(
            f"マイグレーション後に head へ到達できませんでした（current={verified} / head={head}）"
        )
    logger.info("migrations applied", extra={"revision": head})
    return head


async def run_startup_migrations(*, database_url: str | None = None) -> str:
    """アプリ起動時・シード前に head へ到達させる（失敗時は例外＝起動中断）。"""
    ensure_data_dirs()
    config = alembic_config(database_url=database_url)
    return await asyncio.to_thread(upgrade_to_head, config)


async def current_schema_revision(*, database_url: str | None = None) -> str | None:
    config = alembic_config(database_url=database_url)
    return await asyncio.to_thread(current_revision, config)
