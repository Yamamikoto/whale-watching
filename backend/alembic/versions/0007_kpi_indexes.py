"""0007_kpi_indexes

Revision ID: 0007
Table/DDL definition for the milestone M0 schema (implementation_plan.md section 4.15).
Each revision must be independently reachable with `alembic upgrade head`.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # implementation_plan.md section 4.15: search indexes.
    op.create_index(
        "idx_claims_status_tier",
        "expense_claims",
        ["status", "triage_tier", "created_at"],
        unique=False,
    )
    op.create_index(
        "idx_claims_applicant", "expense_claims", ["applicant_id", "status"], unique=False
    )
    op.create_index("idx_claims_parent", "expense_claims", ["parent_claim_id"], unique=False)
    op.create_index("idx_items_claim", "receipt_items", ["claim_id", "receipt_date"], unique=False)
    op.create_index(
        "idx_items_vendor_amt",
        "receipt_items",
        ["vendor_name", "amount_incl_tax"],
        unique=False,
    )
    op.create_index("idx_files_sha", "receipt_files", ["sha256"], unique=False)
    op.create_index("idx_audit_trace", "audit_logs", ["trace_id"], unique=False)
    op.create_index("idx_runs_claim", "pipeline_runs", ["claim_id", "status"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_runs_claim", table_name="pipeline_runs")
    op.drop_index("idx_audit_trace", table_name="audit_logs")
    op.drop_index("idx_files_sha", table_name="receipt_files")
    op.drop_index("idx_items_vendor_amt", table_name="receipt_items")
    op.drop_index("idx_items_claim", table_name="receipt_items")
    op.drop_index("idx_claims_parent", table_name="expense_claims")
    op.drop_index("idx_claims_applicant", table_name="expense_claims")
    op.drop_index("idx_claims_status_tier", table_name="expense_claims")
