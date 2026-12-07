"""Alembic 実行環境（設計書 §4.18 / ADR-15）。

- `target_metadata` は `app.db.models.Base.metadata`。DDL の正はマイグレーション側。
- `sqlalchemy.url` が未指定なら `app.config` の設定から補う（CLI 実行を単純化する）。
- SQLite の FTS5 仮想表 `knowledge_chunks_fts` とその shadow 表は metadata に無いため
  `include_object` で除外する（除外しないと `alembic check` が存在しない表の DROP を提案する）。
- SQLite は DDL を非トランザクションとして扱うため、マイグレーション後に**明示的に commit**
  しないと `alembic_version` の更新が失われる（aiosqlite での既知の挙動）。
- `-x table_filter=a,b,c` は**リビジョン分割の生成補助**（M0 の 0001〜0008 生成時のみ使用）。
  通常運用では指定しない。
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig
from typing import Any

from alembic import context
from app.config import ensure_data_dirs, get_settings
from app.constants import DB_BUSY_TIMEOUT_MS
from app.db.migrate import is_fts_internal_name
from app.db.models import Base
from sqlalchemy import event, pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, async_engine_from_config

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

if not config.get_main_option("sqlalchemy.url"):
    config.set_main_option("sqlalchemy.url", get_settings().database_url)

target_metadata = Base.metadata


def include_object(
    obj: object,  # noqa: ARG001 - Alembic のフック署名（使わない引数がある）
    name: str | None,
    type_: str,
    reflected: bool,  # noqa: ARG001
    compare_to: object | None,  # noqa: ARG001
) -> bool:
    """metadata に存在しない SQLite 専用オブジェクトを比較対象から外す。"""
    if is_fts_internal_name(name):
        return False
    table_filter = (context.get_x_argument(as_dictionary=True) or {}).get("table_filter")
    if table_filter and type_ == "table" and name is not None:
        allowed = {item.strip() for item in table_filter.split(",") if item.strip()}
        return name in allowed
    return True


def run_migrations_offline() -> None:
    """`--sql` モード（オフライン DDL 出力）。"""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """同期接続上でマイグレーションを実行する（async engine から `run_sync` で呼ぶ）。"""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def _register_pragmas(engine: AsyncEngine) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS}")
        finally:
            cursor.close()


async def run_async_migrations() -> None:
    ensure_data_dirs()
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    _register_pragmas(connectable)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
        # SQLite は DDL を非トランザクションとして扱うため、バージョン行を確実に永続化する
        await connection.commit()
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
