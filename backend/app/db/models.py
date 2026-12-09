"""SQLAlchemy 2（非同期 ORM）のモデル定義。

テーブル定義の正は `implementation_plan.md` §4（v2.1）。本ファイルはその写しであり、
DDL の正は Alembic（`alembic/versions/0001`〜`0008`）である（§4.18 / ADR-15）。
`Base.metadata.create_all()` は使わない。

規約（§4.0）:
- 金額は Integer（円）。日時は UTC で保存する（SQLite では UTC の naive 表現として保存・復元される。
  JST 変換と日付境界の計算はサービス層で行う＝NFR-T1）。
- 変更可能テーブルは `created_at` / `updated_at` を持ち、`updated_at` はアプリ側で更新する。
- 閉じた列挙の列には `app.constants` の StrEnum から CHECK 制約を生成する（NFR-C1）。
- 削除は論理削除（`is_active` / `revoked_at` 等）で行い、監査対象データを物理削除しない。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.constants import (
    AccountCategory,
    ActorType,
    AuditStage,
    ClaimStatus,
    ConfigValueType,
    DecisionLabel,
    ItemKind,
    KnowledgeSourceType,
    LimitKind,
    LlmCallStatus,
    LlmMode,
    OcrSource,
    PipelineRunKind,
    PipelineRunStatus,
    PreApprovalKind,
    PreApprovalStatus,
    QualityStatus,
    RagBackend,
    RoleCode,
    SettlementStatus,
    TriageTier,
    enum_values,
)

# 制約名は DB メタデータでも安定させる。SQLite の batch_alter_table（再作成）で名前が必要なため、
# モデルとマイグレーションで同じ名前に揃える（§4.18 / database-migration スキル）。
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utc_now() -> datetime:
    """現在時刻（UTC・aware）。DB 保存時に SQLite では UTC の naive 表現になる。"""
    return datetime.now(UTC)


def _in_clause(column: str, values: list[str]) -> str:
    """CHECK 用の IN 句を組み立てる。

    値は `app.constants` の StrEnum（コード側の固定値）であり外部入力ではないため、
    文字列連結で安全に生成できる（値の出所を限定するためのコメント。§4.0 / NFR-C1）。
    """
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({joined})"


def _enum_check(table: str, column: str, enum_cls: type[StrEnum]) -> CheckConstraint:
    """閉じた列挙の CHECK 制約。名前は `ck_<table>_<column>` になる（NAMING_CONVENTION）。"""
    return CheckConstraint(_in_clause(column, enum_values(enum_cls)), name=f"{table}_{column}")


# §4.11 の不変条件「1 伝票に 1 つのアクティブ実行」を DB で担保する述語（M3-R2）。
# アプリ側の先行検査（409 PIPELINE_BUSY）は同時実行では競いうる。DB の一意識を最終防衛線にする。
ACTIVE_RUN_STATUS_PREDICATE: str = _in_clause(
    "status", [PipelineRunStatus.QUEUED.value, PipelineRunStatus.RUNNING.value]
)


class Base(DeclarativeBase):
    """宣言的 Base。`create_all()` は禁止（Alembic が DDL の正）。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """`created_at` / `updated_at`（§4.0）。`updated_at` はアプリ側で更新する。"""

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )


# ---------------------------------------------------------------------------
# 認証・アカウント（§4.1 / §4.19）
# ---------------------------------------------------------------------------


class User(Base, TimestampMixin):
    """従業員・アカウントマスタ（§4.1）。役職別の金額上限は `role_limits` が正（§4.19）。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    department: Mapped[str] = mapped_column(String(100), nullable=False)
    role_code: Mapped[str] = mapped_column(String(20), nullable=False)
    job_title: Mapped[str | None] = mapped_column(String(50))
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # Cloudflare Access のメール対応付け（§7.4。local のみの運用では NULL のまま）。
    # 値は seed 側で必ず lowercase に正規化し、部分一意は WHERE 句つき（両方言）
    email: Mapped[str | None] = mapped_column(String(254))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)

    __table_args__ = (
        _enum_check("users", "role_code", RoleCode),
        Index(
            "uq_users_email",
            "email",
            unique=True,
            sqlite_where=text("email IS NOT NULL"),
            postgresql_where=text("email IS NOT NULL"),
        ),
    )


class Session(Base):
    """サーバー側セッション（§4.19 / §5.8）。`session_id` は平文保存せず SHA-256 のみ持つ。"""

    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    ip: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(String(400))
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    __table_args__ = (
        # セッションの掃除（期限切れ行の削除）を `expires_at` 走査にさせるための index（§7.4）
        Index("idx_sessions_expires_at", "expires_at"),
    )


class CsrfToken(Base):
    """CSRF 二重送信トークン（§4.19 / §5.8）。値はハッシュのみを保存する。"""

    __tablename__ = "csrf_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)


class RateLimitWindow(Base):
    """ログイン試行・API レート制限の永続化（§4.19 / §5.8）。"""

    __tablename__ = "rate_limit_windows"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


# ---------------------------------------------------------------------------
# 参照マスタ（§4.6 / §4.19）
# ---------------------------------------------------------------------------


class AccountCode(Base, TimestampMixin):
    """勘定科目マスタ（§4.6）。`person_limit_amount` が 1 人あたり基準額の正。"""

    __tablename__ = "account_codes"

    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    requires_pre_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    default_tax_rate: Mapped[int | None] = mapped_column(Integer)
    person_limit_amount: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (_enum_check("account_codes", "category", AccountCategory),)


class RoleLimit(Base):
    """役職別上限の正（§4.19）。数値は設定データで投入する（コード・文書に書かない）。"""

    __tablename__ = "role_limits"

    role_code: Mapped[str] = mapped_column(String(20), primary_key=True)
    limit_kind: Mapped[str] = mapped_column(String(30), primary_key=True)
    limit_amount: Mapped[int | None] = mapped_column(Integer)
    requires_pre_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    description: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    __table_args__ = (
        _enum_check("role_limits", "role_code", RoleCode),
        _enum_check("role_limits", "limit_kind", LimitKind),
    )


class UserLimitOverride(Base):
    """個別上限の上書き（§4.19）。特例の付与は監査対象（`granted_by` / `comment`）。"""

    __tablename__ = "user_limits_override"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    limit_kind: Mapped[str] = mapped_column(String(30), primary_key=True)
    limit_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_to: Mapped[date] = mapped_column(Date, nullable=False)
    granted_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (_enum_check("user_limits_override", "limit_kind", LimitKind),)


# ---------------------------------------------------------------------------
# 設定・変更履歴（§4.14）
# ---------------------------------------------------------------------------


class SystemConfig(Base):
    """動的閾値などの設定（§4.14）。値の型検査は読取時に行う。"""

    __tablename__ = "system_configs"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(String(100), nullable=False)
    value_type: Mapped[str] = mapped_column(String(20), nullable=False)
    allowed_min: Mapped[str | None] = mapped_column(String(20))
    allowed_max: Mapped[str | None] = mapped_column(String(20))
    description: Mapped[str | None] = mapped_column(Text)
    # シードは users より先に走るため NULL 可（M0 の決定 D-4）
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    __table_args__ = (_enum_check("system_configs", "value_type", ConfigValueType),)


class ThresholdAudit(Base):
    """閾値・期限の変更履歴（§4.14）。変更は `audit_logs`（CONFIG_CHANGE）と両方に残す。"""

    __tablename__ = "thresholds_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    config_key: Mapped[str] = mapped_column(ForeignKey("system_configs.key"), nullable=False)
    old_value: Mapped[str | None] = mapped_column(String(100))
    new_value: Mapped[str] = mapped_column(String(100), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)


# ---------------------------------------------------------------------------
# 監査（§4.13 / §5.7）
# ---------------------------------------------------------------------------


class AuditChainState(Base):
    """監査連鎖の採番（1 行のみ・§4.13）。`next_seq` を単調増加させる。"""

    __tablename__ = "audit_chain_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    next_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    __table_args__ = (CheckConstraint("id = 1", name="audit_chain_state_single_row"),)


class AuditLog(Base):
    """追記専用の監査ログ（§4.13）。

    更新・削除は DB トリガで拒否する（`app/db/triggers.sql` / `0005_audit_chain`）。
    ORM・API 層にも update/delete を持たせない（二重の防御）。
    """

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id"))
    claim_id: Mapped[int | None] = mapped_column(ForeignKey("expense_claims.id"))
    entity_type: Mapped[str | None] = mapped_column(String(30))
    entity_id: Mapped[str | None] = mapped_column(String(36))
    stage: Mapped[str] = mapped_column(String(30), nullable=False)
    event_code: Mapped[str] = mapped_column(String(50), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    model: Mapped[str | None] = mapped_column(String(80))
    prompt_version: Mapped[str | None] = mapped_column(String(20))
    llm_mode: Mapped[str | None] = mapped_column(String(10))
    rule_code: Mapped[str | None] = mapped_column(String(30))
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    output_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    execution_time_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    chain_seq: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    __table_args__ = (
        _enum_check("audit_logs", "stage", AuditStage),
        _enum_check("audit_logs", "actor_type", ActorType),
        Index("idx_audit_trace", "trace_id"),
        # 伝票ごとの連鎖確認（§7.4 の追加 index）
        Index("idx_audit_claim_seq", "claim_id", "chain_seq"),
    )


# ---------------------------------------------------------------------------
# 伝票・明細・原本（§4.2 / §4.3 / §4.4）
# ---------------------------------------------------------------------------


class ExpenseClaim(Base, TimestampMixin):
    """経費精算伝票（§4.2）。`status` の遷移は §3.3 の表のみ許可する。"""

    __tablename__ = "expense_claims"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    applicant_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    department: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    purpose_text: Mapped[str] = mapped_column(Text, nullable=False)
    purpose_masked_text: Mapped[str] = mapped_column(Text, nullable=False)
    attendees_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    selected_account_code: Mapped[str] = mapped_column(
        ForeignKey("account_codes.code"), nullable=False
    )
    recommended_account_code: Mapped[str | None] = mapped_column(ForeignKey("account_codes.code"))
    account_matched: Mapped[bool | None] = mapped_column(Boolean)
    total_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    status_detail: Mapped[str | None] = mapped_column(String(50))
    triage_tier: Mapped[str | None] = mapped_column(String(10))
    confidence_score: Mapped[float | None] = mapped_column(Float)
    ai_reasoning_summary: Mapped[str | None] = mapped_column(Text)
    return_guidance_text: Mapped[str | None] = mapped_column(Text)
    parent_claim_id: Mapped[int | None] = mapped_column(ForeignKey("expense_claims.id"))
    resubmit_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    period_key: Mapped[str | None] = mapped_column(String(7))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)

    __table_args__ = (
        _enum_check("expense_claims", "status", ClaimStatus),
        _enum_check("expense_claims", "triage_tier", TriageTier),
        # §4.15 の検索用インデックス（DDL は 0007_kpi_indexes が作る）
        Index("idx_claims_status_tier", "status", "triage_tier", "created_at"),
        Index("idx_claims_applicant", "applicant_id", "status"),
        Index("idx_claims_parent", "parent_claim_id"),
    )


class ReceiptItem(Base):
    """領収書 OCR・構造化明細（§4.3）。`raw_ocr_text` は持たない（ADR-03）。"""

    __tablename__ = "receipt_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("expense_claims.id"), nullable=False)
    receipt_file_id: Mapped[int | None] = mapped_column(ForeignKey("receipt_files.id"))
    item_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    vendor_name: Mapped[str] = mapped_column(String(200), nullable=False)
    vendor_code: Mapped[str | None] = mapped_column(String(32))
    receipt_date: Mapped[date] = mapped_column(Date, nullable=False)
    stay_start_date: Mapped[date | None] = mapped_column(Date)
    nights: Mapped[int | None] = mapped_column(Integer)
    meal_breakfast_amount: Mapped[int | None] = mapped_column(Integer)
    amount_excl_tax: Mapped[int] = mapped_column(Integer, nullable=False)
    tax_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_incl_tax: Mapped[int] = mapped_column(Integer, nullable=False)
    tax_rate: Mapped[int] = mapped_column(Integer, nullable=False)
    invoice_t_number: Mapped[str | None] = mapped_column(String(14))
    is_invoice_valid: Mapped[bool | None] = mapped_column(Boolean)
    is_transitional_80: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    invoice_status_note: Mapped[str | None] = mapped_column(String(50))
    masked_ocr_text: Mapped[str] = mapped_column(Text, nullable=False)
    ocr_confidence: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        _enum_check("receipt_items", "item_kind", ItemKind),
        CheckConstraint("tax_rate IN (8, 10)", name="receipt_items_tax_rate"),
        Index("idx_items_claim", "claim_id", "receipt_date"),
        Index("idx_items_vendor_amt", "vendor_name", "amount_incl_tax"),
    )


class ReceiptFile(Base):
    """原本画像（§4.4）。`sha256` が二重アップロード検知の正。所有者以外は参照できない。"""

    __tablename__ = "receipt_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(50), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    image_width: Mapped[int | None] = mapped_column(Integer)
    image_height: Mapped[int | None] = mapped_column(Integer)
    blur_score: Mapped[float | None] = mapped_column(Float)
    crop_edge_flag: Mapped[bool | None] = mapped_column(Boolean)
    quality_status: Mapped[str] = mapped_column(String(20), nullable=False)
    quality_detail: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    ocr_source: Mapped[str] = mapped_column(String(20), nullable=False)
    used_by_claim_ids: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    __table_args__ = (
        _enum_check("receipt_files", "quality_status", QualityStatus),
        _enum_check("receipt_files", "ocr_source", OcrSource),
        Index("idx_files_sha", "sha256"),
    )


class PreApproval(Base, TimestampMixin):
    """事前申請（§4.5）。R-5 は有効期間・金額・取引先の 3 点で突合する。"""

    __tablename__ = "pre_approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pre_approval_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    applicant_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    approver_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_to: Mapped[date] = mapped_column(Date, nullable=False)
    allowed_amount: Mapped[int | None] = mapped_column(Integer)
    expected_vendor: Mapped[str | None] = mapped_column(String(200))
    purpose_text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)

    __table_args__ = (
        _enum_check("pre_approvals", "kind", PreApprovalKind),
        _enum_check("pre_approvals", "status", PreApprovalStatus),
    )


# ---------------------------------------------------------------------------
# RAG（§4.7 / §4.8 / §4.9 / §4.10）
# ---------------------------------------------------------------------------


class PolicyDocument(Base, TimestampMixin):
    """規程ドキュメント（§4.7）。本文に個人情報を含めない。"""

    __tablename__ = "policy_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    doc_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class PastJournal(Base):
    """過去仕訳（§4.8）。`decision_label` が人間の判断（few-shot の根拠）。"""

    __tablename__ = "past_journals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    journal_code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    journal_date: Mapped[date] = mapped_column(Date, nullable=False)
    vendor_name: Mapped[str] = mapped_column(String(200), nullable=False)
    narration: Mapped[str] = mapped_column(Text, nullable=False)
    account_code: Mapped[str | None] = mapped_column(ForeignKey("account_codes.code"))
    amount_incl_tax: Mapped[int] = mapped_column(Integer, nullable=False)
    department: Mapped[str | None] = mapped_column(String(100))
    decision_label: Mapped[str] = mapped_column(String(30), nullable=False)
    decision_note: Mapped[str | None] = mapped_column(Text)
    related_claim_id: Mapped[int | None] = mapped_column(ForeignKey("expense_claims.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    __table_args__ = (_enum_check("past_journals", "decision_label", DecisionLabel),)


class KnowledgeChunk(Base, TimestampMixin):
    """RAG チャンク（§4.9）。FTS5 の外部内容表 `knowledge_chunks_fts` と同期する。"""

    __tablename__ = "knowledge_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    source_id: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_json: Mapped[dict[str, Any] | list[float] | None] = mapped_column(JSON)
    meta_model: Mapped[str | None] = mapped_column(String(60))
    meta_vector_version: Mapped[str | None] = mapped_column(String(20))
    token_count: Mapped[int | None] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    __table_args__ = (
        _enum_check("knowledge_chunks", "source_type", KnowledgeSourceType),
        UniqueConstraint(
            "source_type", "source_id", "chunk_index", name="uq_knowledge_chunks_source"
        ),
    )


class RagRetrieval(Base):
    """検索根拠のスナップショット（§4.10）。G3（根拠ゲート）はこの表の件数で判定する。"""

    __tablename__ = "rag_retrievals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[int] = mapped_column(ForeignKey("expense_claims.id"), nullable=False)
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id"))
    query_masked_text: Mapped[str] = mapped_column(Text, nullable=False)
    backend: Mapped[str] = mapped_column(String(20), nullable=False)
    index_version: Mapped[str] = mapped_column(String(20), nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    source_id: Mapped[int] = mapped_column(Integer, nullable=False)
    source_code: Mapped[str] = mapped_column(String(40), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    snippet_masked: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    __table_args__ = (
        _enum_check("rag_retrievals", "backend", RagBackend),
        # 孤立行の掃除と実行単位の検索に使う複合 index（§7.4 / §5.8 の orphan recovery 補助）
        Index("idx_rag_claim_run", "claim_id", "pipeline_run_id"),
    )


# ---------------------------------------------------------------------------
# 実行台帳・LLM 呼出（§4.11 / §4.12）
# ---------------------------------------------------------------------------


class PipelineRun(Base):
    """パイプライン実行台帳（§4.11）。`stage_progress` がポーリング応答の正。"""

    __tablename__ = "pipeline_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("expense_claims.id"), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    triggered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    stage_progress: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(50))
    error_detail: Mapped[str | None] = mapped_column(Text)
    deterministic_latency_ms: Mapped[int | None] = mapped_column(Integer)
    llm_latency_ms: Mapped[int | None] = mapped_column(Integer)
    total_latency_ms: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)

    __table_args__ = (
        _enum_check("pipeline_runs", "kind", PipelineRunKind),
        _enum_check("pipeline_runs", "status", PipelineRunStatus),
        Index("idx_runs_claim", "claim_id", "status"),
        # §4.11 の「1 伝票につき 1 つのアクティブ実行」を DB で担保する（M3-R2 の deep defense）
        Index(
            "uq_pipeline_runs_active_per_claim",
            "claim_id",
            unique=True,
            sqlite_where=text(ACTIVE_RUN_STATUS_PREDICATE),
            # 0010 で PostgreSQL 側にも同じ述語を追加（両方言で同じ防御にする）
            postgresql_where=text(ACTIVE_RUN_STATUS_PREDICATE),
        ),
    )


class LlmCall(Base):
    """LLM 呼出詳細（§4.12）。`audit_logs` と分離し、生応答の二重保存を避ける。"""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[int] = mapped_column(ForeignKey("expense_claims.id"), nullable=False)
    pipeline_run_id: Mapped[int] = mapped_column(ForeignKey("pipeline_runs.id"), nullable=False)
    purpose: Mapped[str] = mapped_column(String(30), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(20), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(20), nullable=False)
    llm_mode: Mapped[str] = mapped_column(String(10), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    request_masked: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    response_parsed: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    __table_args__ = (
        _enum_check("llm_calls", "llm_mode", LlmMode),
        _enum_check("llm_calls", "status", LlmCallStatus),
    )


# ---------------------------------------------------------------------------
# 拡張点（§4.16 / §0.2。v2 は器のみで、どの API・画面からも編集しない）
# ---------------------------------------------------------------------------


class JournalExport(Base, TimestampMixin):
    """仕訳 CSV 生成リクエストの器（§4.16）。v2 は REQUESTED のみ作り、生成しない。"""

    __tablename__ = "journal_exports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int | None] = mapped_column(ForeignKey("expense_claims.id"))
    account_code: Mapped[str | None] = mapped_column(ForeignKey("account_codes.code"))
    amount_incl_tax: Mapped[int | None] = mapped_column(Integer)
    export_status: Mapped[str | None] = mapped_column(String(20))


class PaymentFile(Base, TimestampMixin):
    """全銀 FB の器（§4.16）。v2 は受領・支払行の格納を実装しない。"""

    __tablename__ = "payment_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_kind: Mapped[str | None] = mapped_column(String(20))
    record_count: Mapped[int | None] = mapped_column(Integer)
    total_amount: Mapped[int | None] = mapped_column(Integer)
    file_status: Mapped[str | None] = mapped_column(String(20))


class SettlementPeriod(Base, TimestampMixin):
    """締め期間の器（§4.16）。伝票の `period_key` と対応する。"""

    __tablename__ = "settlement_periods"

    period_key: Mapped[str] = mapped_column(String(7), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime)

    __table_args__ = (_enum_check("settlement_periods", "status", SettlementStatus),)


class LlmProvider(Base, TimestampMixin):
    """OpenAI 互換プロバイダの差替口（§4.16）。API キーの**値**は持たず環境変数名のみ。"""

    __tablename__ = "llm_providers"

    provider: Mapped[str] = mapped_column(String(40), primary_key=True)
    base_url: Mapped[str | None] = mapped_column(String(500))
    model: Mapped[str | None] = mapped_column(String(80))
    api_key_env: Mapped[str | None] = mapped_column(String(80))


class VectorIndex(Base, TimestampMixin):
    """pgvector への置換口（§4.16 / §5.5.1）。開発は FTS5 を使う。"""

    __tablename__ = "vector_indexes"

    index_name: Mapped[str] = mapped_column(String(60), primary_key=True)
    backend: Mapped[str] = mapped_column(String(20), nullable=False)
    meta_vector_version: Mapped[str | None] = mapped_column(String(20))
    item_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (_enum_check("vector_indexes", "backend", RagBackend),)
