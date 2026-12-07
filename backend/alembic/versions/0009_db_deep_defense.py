"""0009_db_deep_defense

Revision ID: 0009
M3 レビュー findings の DB 深層防御（M3-R1 / M3-R2）を、追加リビジョンとして実装する。

- M3-R1: `llm_calls.status` に §4.12 の 5 値（決定 (b)）の CHECK を追加する。M0 では
  値を閉じていなかった列を閉じる。SQLite は `ALTER TABLE ... ADD CONSTRAINT` を持たないため、
  `batch_alter_table`（テーブル再作成＋データコピー）で対応する（`0005` の DFL と同じ名前規約）。
- M3-R2: `pipeline_runs` の「1 伝票につき 1 つのアクティブ実行（QUEUED / RUNNING）」を
  一場の一場で担保する。アプリ側の先行検査（409 `PIPELINE_BUSY`）は同時実行で競いうるため、
  最終防衛線を DB に置く。部分一意なので、終端した実行（SUCCESS / FAILED）は何本でも残る。

`alembic check` が差分ゼロで終わることを models 側（`app/db/models.py`）と合わせる。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# §4.12 の列挙（決定 (b)）。`app.constants.LlmCallStatus` と一致させる。
# 不一致は `tests/unit/test_db_constraints.py::test_check_constraints_accept_every_enum_value` が検出す。
LLM_CALL_STATUS_VALUES: str = "'SUCCESS', 'TIMEOUT', 'UPSTREAM_ERROR', 'INVALID_SCHEMA', 'SKIPPED'"

# §4.11 のアクティブ状態（`app.constants.PipelineRunStatus` の QUEUED / RUNNING と一致させる）
ACTIVE_RUN_STATUS_VALUES: str = "'QUEUED', 'RUNNING'"


def upgrade() -> None:
    # --- M3-R1: llm_calls.status を閉じる（既存行はそのまま保持する） ---------------------
    with op.batch_alter_table("llm_calls", recreate="always") as batch_op:
        # 名前は `ck_<table>_<column>` の規約（`app/db/models.py` の NAMING_CONVENTION）に従う。
        # ここでは規約側の接頭辞を足さない値を渡す（渡すと二重になってしまった）。
        batch_op.create_check_constraint(
            "llm_calls_status",
            f"status IN ({LLM_CALL_STATUS_VALUES})",
        )

    # --- M3-R2: アクティブ実行は 1 伝票 1 本だけ ------------------------------------------
    op.create_index(
        "uq_pipeline_runs_active_per_claim",
        "pipeline_runs",
        ["claim_id"],
        unique=True,
        sqlite_where=sa.text(f"status IN ({ACTIVE_RUN_STATUS_VALUES})"),
    )


def downgrade() -> None:
    op.drop_index("uq_pipeline_runs_active_per_claim", table_name="pipeline_runs")
    with op.batch_alter_table("llm_calls", recreate="always") as batch_op:
        # 名前を渡すときも規約の接頭辞（ck_）を足した形になる。上の `upgrade` と対称にする。
        batch_op.drop_constraint("llm_calls_status", type_="check")
