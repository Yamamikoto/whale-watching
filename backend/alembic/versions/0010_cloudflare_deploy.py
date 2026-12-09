"""0010_cloudflare_deploy

デプロイ計画書 §7.4（Cloudflare + Neon 構成への移行差分）。両方言（SQLite / PostgreSQL）で
`upgrade head` まで独立に通ること・`alembic check` 差分ゼロが正（§4.18 / design doc の規則）。

- `users.email`（NULL 可・lowercase 正規化前提）+ 部分一意（WHERE email IS NOT NULL）。
- `sessions.expires_at` / `rag_retrievals(claim_id, pipeline_run_id)` / `audit_logs(claim_id, chain_seq)` の index。
- `rag_retrievals.backend` / `vector_indexes.backend`（共有 enum）の CHECK に `POSTGRES_TRGM` を追加
  （SQLite は batch 再作成、PG は直接 ALTER。列挙を共有する両テーブルを `test_db_constraints`
  の「全値が DDL に現れる」規則へ追従させる）。
- `pipeline_runs` の部分一意 index に **PostgreSQL 側の述語を追加**（0009 は SQLite のみだった）。
- PostgreSQL のときだけ `pg_trgm` 拡張を作る（§5.3。Neon では既定作成済みのため IF NOT EXISTS）。

downgrade は対称（追加したものだけ消す。既存データは触らない。ただし `pg_trgm` 拡張は
IF NOT EXISTS で作る側が既存運用なので downgrade では残す。`users.email` の列削除は
SQLite のみ batch 複製、PG は素の ALTER で行う）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# `app.constants.RagBackend` と一致させる（閉じた列挙。test_db_constraints が全値を検証する）
# 使用時は `... IN ({RAG_BACKEND_VALUES})` をそのまま SQL に埋め込む形（クォータはここで持つ）
RAG_BACKEND_VALUES: str = "'SQLITE_FTS5', 'SQLITE_JSON_VECTOR', 'PGVECTOR', 'POSTGRES_TRGM'"

# 0009 の ACTIVE_RUN_STATUS_VALUES と同じ（`app.constants.PipelineRunStatus` の QUEUED / RUNNING）
ACTIVE_RUN_STATUS_VALUES: str = "'QUEUED', 'RUNNING'"


def _is_postgres() -> bool:
    return op.get_context().dialect.name == "postgresql"


def upgrade() -> None:
    # --- users.email（NULL 可。値はアプリ側で lowercase に正規化して入れる） ----------------
    op.add_column("users", sa.Column("email", sa.String(254), nullable=True))
    op.create_index(
        "uq_users_email",
        "users",
        ["email"],
        unique=True,
        sqlite_where=sa.text("email IS NOT NULL"),
        postgresql_where=sa.text("email IS NOT NULL"),
    )

    # --- 運用系 index（§7.4。両方言） -------------------------------------------------------
    op.create_index("idx_sessions_expires_at", "sessions", ["expires_at"])
    op.create_index("idx_rag_claim_run", "rag_retrievals", ["claim_id", "pipeline_run_id"])
    op.create_index("idx_audit_claim_seq", "audit_logs", ["claim_id", "chain_seq"])

    # --- pipeline_runs: PG 側にも部分一意の述語を追加（0009 で SQLite のみ作っていた） ------
    if _is_postgres():
        op.drop_index("uq_pipeline_runs_active_per_claim", table_name="pipeline_runs")
        op.create_index(
            "uq_pipeline_runs_active_per_claim",
            "pipeline_runs",
            ["claim_id"],
            unique=True,
            postgresql_where=sa.text(f"status IN ({ACTIVE_RUN_STATUS_VALUES})"),
        )

    # --- rag_retrievals.backend / vector_indexes.backend CHECK に POSTGRES_TRGM を追加 ------
    # 両者は RagBackend の共有 enum（models.py の _enum_check）。test_db_constraints の
    # 「全値を DDL に含む」規則どおり、同じ列挙を持つ 2 テーン分を同時に更新する。
    if _is_postgres():
        for table in ("rag_retrievals", "vector_indexes"):
            op.drop_constraint(f"ck_{table}_backend", table, type_="check")
            op.create_check_constraint(
                f"{table}_backend",
                table,
                f"backend IN ({RAG_BACKEND_VALUES})",
            )
    else:
        # SQLite は ADD CONSTRAINT がないので batch 再作成（0009 の llm_calls と同じ方法）
        for table in ("rag_retrievals", "vector_indexes"):
            with op.batch_alter_table(table, recreate="always") as batch_op:
                batch_op.drop_constraint(f"{table}_backend", type_="check")
                batch_op.create_check_constraint(
                    f"{table}_backend",
                    f"backend IN ({RAG_BACKEND_VALUES})",
                )

    # --- pg_trgm（PostgreSQL のときだけ。§5.3: Neon は既定作成済みだが既存 DB でも通す） ----
    if _is_postgres():
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")


def downgrade() -> None:
    if _is_postgres():
        # pg_trgm は落とさない: upgrade の CREATE は IF NOT EXISTS（Neon は既定作成済み）で、
        # 元から在った物を削除するのは対称性の原則に反する。拡張は存在させておいても害がない
        # （trgm 依存 index は C5 で追加される側。この downgrade で 0 にはしない）。
        for table in ("rag_retrievals", "vector_indexes"):
            op.drop_constraint(f"ck_{table}_backend", table, type_="check")
            op.create_check_constraint(
                f"{table}_backend",
                table,
                "backend IN ('SQLITE_FTS5', 'SQLITE_JSON_VECTOR', 'PGVECTOR')",
            )
        op.drop_index("uq_pipeline_runs_active_per_claim", table_name="pipeline_runs")
        op.create_index(
            "uq_pipeline_runs_active_per_claim",
            "pipeline_runs",
            ["claim_id"],
            unique=True,
            sqlite_where=sa.text(f"status IN ({ACTIVE_RUN_STATUS_VALUES})"),
        )
    else:
        for table in ("rag_retrievals", "vector_indexes"):
            with op.batch_alter_table(table, recreate="always") as batch_op:
                batch_op.drop_constraint(f"{table}_backend", type_="check")
                batch_op.create_check_constraint(
                    f"{table}_backend",
                    "backend IN ('SQLITE_FTS5', 'SQLITE_JSON_VECTOR', 'PGVECTOR')",
                )
    op.drop_index("idx_audit_claim_seq", table_name="audit_logs")
    op.drop_index("idx_rag_claim_run", table_name="rag_retrievals")
    op.drop_index("idx_sessions_expires_at", table_name="sessions")
    op.drop_index("uq_users_email", table_name="users")
    # `email` の列削除は両方言ネイティブの ALTER TABLE DROP COLUMN で行う
    # （PG の ALTER、SQLite は 3.35 以降の native drop。batch 複製 recreate="always" は、
    # 元 table の DROP TABLE 時に implicit DELETE が走り、foreign_keys=ON（alembic env.py:89）の
    # 下で 13 表から参照される users が FK 制約違反になる。空 DB の roundtrip テストは
    # 0 行で発動しないため検せず、dev DB で初めて再現した――レビュー F1 の本態）。
    op.drop_column("users", "email")
