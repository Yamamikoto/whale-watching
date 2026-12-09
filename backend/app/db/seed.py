"""冪等シード（設計書 §4.18 / §2.4）。

M0 で投入するのは **`system_configs` の初期値のみ**（§4.14 の 6 キー）。
M1 で **`users`（4 ロール + SoD 検証用の 2 人目）** を追加する。値は `seed_data/*.json`
（参照ファイル）から読み、コードに数値を書かない（§4.19）。
M2 では **`account_codes`（§4.6）と `role_limits`（§4.19）** を追加した。U-5 の期限・金額上限は
ここで設定データとして投入し、アプリ本文にも設計書にも数値を書かない（§4.19 の「値の置き方」）。

`users` の初期パスワードは **`DEMO_USER_PASSWORD`（`backend/.env`）** から取り、Argon2id で
ハッシュ化して保存する。**平文はコード・シードファイル・ログに置かない**。未設定のときは
`users` を投入しない（M0 の参照シードは従来どおり動く）。

M6 では **`--seed-dataset demo30`**（設計書 §8.3 / ADR-12 の KPI 検証用 30 件）を実装した。
値はすべて `seed_data/demo30_claims.json`（決定的・個人情報なし）から読み、コードには書かない。
投入内容は `seed_kpi_demo30()` が返す件数どおりに数えられ、検算は
`tests/unit/test_kpi_bucket_arithmetic.py`（§8.2 I の `test_kpi_bucket_arithmetic`）で固定する。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import secrets
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.constants import (
    LLM_PROMPT_VERSION,
    LLM_SCHEMA_VERSION,
    PIPELINE_STAGE_PERCENT,
    RAG_INDEX_VERSION,
    RAG_SEED_CHUNK_MAX_CHARS,
    KnowledgeSourceType,
    LlmCallPurpose,
    LlmCallStatus,
    LlmMode,
    PipelineRunKind,
    PipelineRunStatus,
    RoleCode,
)
from app.db.migrate import run_startup_migrations
from app.db.models import (
    AccountCode,
    ExpenseClaim,
    KnowledgeChunk,
    LlmCall,
    PastJournal,
    PipelineRun,
    PolicyDocument,
    PreApproval,
    ReceiptItem,
    RoleLimit,
    SystemConfig,
    User,
)
from app.db.session import dispose_engine, session_scope
from app.security.password import hash_password
from app.services.stage2_rules import jst_calendar_date

logger = structlog.get_logger(__name__)

SEED_DATA_DIR: Path = Path(__file__).resolve().parent / "seed_data"
REFERENCE_DATASET: str = "reference"
DEMO_DATASET: str = "demo30"

# ---------------------------------------------------------------------------
# M6: DEMO-30（設計書 §8.3 / ADR-12 の KPI 検証用 30 件）
# ---------------------------------------------------------------------------
DEMO30_DATA_FILE: str = "demo30_claims.json"
#: 合成由来であることを明示する語（`llm_calls.provider` / `model` に載せる。§8.3 は
#: `llm_mode = MOCK` を除外するので、DEMO-30 は REAL として置く代わりにこう言って区別する）
DEMO_SEED_PROVIDER: str = "demo-seed"
DEMO_SEED_MODEL: str = "demo30-synthetic"
#: 実行台帳に入れる想定レイテンシ（§4.11 の桁。KPI はこれらの値を読まない）
DEMO_SEED_LATENCY_MS: int = 450


async def seed_system_configs() -> int:
    """`system_configs` をキー突合で冪等投入する。戻り値は新規挿入件数。"""
    rows = json.loads((SEED_DATA_DIR / "system_configs.json").read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("system_configs.json は配列でなければなりません")
    inserted = 0
    async with session_scope() as session:
        existing = set((await session.scalars(select(SystemConfig.key))).all())
        for row in rows:
            key = str(row["key"])
            if key in existing:
                continue
            session.add(SystemConfig(**row))
            inserted += 1
    return inserted


async def seed_account_codes() -> int:
    """`account_codes` を `code` 突合で冪等投入する。戻り値は新規挿入件数（§4.6 / U-5）。"""
    rows = _load_reference_rows("account_codes.json")
    inserted = 0
    async with session_scope() as session:
        existing = set((await session.scalars(select(AccountCode.code))).all())
        for row in rows:
            code = str(row["code"])
            if code in existing:
                continue
            session.add(AccountCode(**row))
            inserted += 1
    return inserted


async def seed_role_limits() -> int:
    """`role_limits` を `(role_code, limit_kind)` 突合で冪等投入する（§4.19 / U-5）。"""
    rows = _load_reference_rows("role_limits.json")
    inserted = 0
    async with session_scope() as session:
        existing = {
            (str(row.role_code), str(row.limit_kind))
            for row in (await session.scalars(select(RoleLimit))).all()
        }
        for row in rows:
            key = (str(row["role_code"]), str(row["limit_kind"]))
            if key in existing:
                continue
            session.add(RoleLimit(**row))
            inserted += 1
    return inserted


def _load_reference_rows(file_name: str) -> list[dict[str, object]]:
    """参照ファイル（`seed_data/*.json`）を読む。配列でなければ失敗する（§4.19）。"""
    rows = json.loads((SEED_DATA_DIR / file_name).read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError(f"{file_name} は配列でなければなりません")
    return [dict(row) for row in rows]


async def seed_users(password: str | None = None) -> int:
    """`users` を `user_code` 突合で冪等投入する。戻り値は新規挿入件数。

    `password` を省略した場合は `DEMO_USER_PASSWORD`（`backend/.env`）を使う。未設定なら
    何も投入せず 0 を返す（M0 のシードを壊さない）。**平文は戻り値にもログにも出さない**。
    """
    rows = json.loads((SEED_DATA_DIR / "users.json").read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("users.json は配列でなければなりません")

    plain = password if password is not None else get_settings().demo_user_password
    if not plain:
        logger.warning("DEMO_USER_PASSWORD is not set; users seed skipped")
        return 0

    async with session_scope() as session:
        existing = set((await session.scalars(select(User.user_code))).all())
    missing = [row for row in rows if str(row["user_code"]) not in existing]
    if not missing:
        return 0

    # ハッシュ化は DB トランザクションの外で行う（Argon2id は意図的に遅い）。
    # メールを持つ行は lowercase に正規化して入れる（デプロイ計画書 §7.4。
    # users.json のデモユーザーはメールを持たないため挙動は不変）
    prepared = []
    for row in missing:
        item = dict(row)
        email_raw = item.get("email")
        if isinstance(email_raw, str):
            item["email"] = _normalize_email(email_raw)
        item["password_hash"] = hash_password(plain)
        prepared.append(item)

    async with session_scope() as session:
        for row in prepared:
            session.add(User(**row))
    return len(prepared)


def _normalize_email(value: str) -> str:
    """メールを lowercase に正規化する（§7.4 / §8.2 の対応付け規則。値自体は引かない）。"""
    return value.strip().lower()


async def seed_access_users() -> int:
    """`ACCESS_USERS_FILE` のユーザーを `users` に冪投入れする（§9 C2 / 計画書 §8.2）。

    ファイルは Git 管理外（既定は `backend/access_users.local.json`。`settings.access_users_file`
    に配置）。書式は JSON の配列で必須が `email` / `role_code`、任意が `user_code` /
    `display_name` / `department` / `job_title` / `is_active`。パスワードハッシュは
    **どの入力とも結び付かないランな平文**から作り access 側では認証に使わない
    （= §9 C2 の「未使用ハッシュで作成」）。

    突合は正規化（lowercase）メールで行い 2 回目は 0 件。**ファイル不在は何も入れず 0 を返す**
    （local 開発では access ユーザーを作らない）。メールは PII なのでログ・エラーに値を
    載せず、行番号だけを伝える。
    `display_name` 未指定時の既定はメールのローカル部（`user@` の左側）だが、これは /auth/me
    で本人に返る自分の情報であり、§ の「公開ファイルに載せない（＝メールアドレスの値）」の
    対象ではないため許容する（レビュー F6 への注記）。
    """
    settings = get_settings()
    path = Path(settings.access_users_file)
    if not path.is_file():
        # 正常な no-op（local 開発では配置されない）。CLI の stdout は JSON のみの契約のため
        # ここでは何も出さない（docstring に契約を書いておく。§2.4 の手順どおりの配置で有効化）
        return 0
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("ACCESS_USERS_FILE のファイルは配列でなければなりません")

    allowed_roles = {item.value for item in RoleCode}
    inserted = 0
    async with session_scope() as session:
        existing = {
            _normalize_email(str(email))
            for email in (
                await session.scalars(select(User.email).where(User.email.is_not(None)))
            ).all()
        }
        for index, raw in enumerate(rows, start=1):
            if not isinstance(raw, dict):
                raise ValueError(f"ACCESS_USERS_FILE の行 {index} はオブジェクトではありません")
            email_raw = raw.get("email")
            role_code = str(raw.get("role_code") or "")
            if not isinstance(email_raw, str) or "@" not in email_raw:
                raise ValueError(f"ACCESS_USERS_FILE の行 {index} に有効な email がありません")
            if role_code not in allowed_roles:
                raise ValueError(f"ACCESS_USERS_FILE の行 {index} は role_code が不正です")
            email = _normalize_email(email_raw)
            if email in existing:
                continue
            user_code = str(
                raw.get("user_code")
                or f"ACC-{hashlib.sha256(email.encode('utf-8')).hexdigest()[:12]}"
            )
            session.add(
                User(
                    user_code=user_code,
                    display_name=str(raw.get("display_name") or email.split("@", 1)[0]),
                    department=str(raw.get("department") or "n/a"),
                    role_code=role_code,
                    job_title=(None if raw.get("job_title") is None else str(raw["job_title"])),
                    email=email,
                    password_hash=hash_password(secrets.token_urlsafe(16)),
                    is_active=bool(raw.get("is_active", True)),
                )
            )
            existing.add(email)
            inserted += 1
    return inserted


def chunk_document_text(text: str, *, max_chars: int = RAG_SEED_CHUNK_MAX_CHARS) -> list[str]:
    """参照ドキュメントを決定的にチャンクへ割る（§4.9 の `chunk_index` の並び）。"""
    chunks: list[str] = []
    for paragraph in (part.strip() for part in text.split("\n\n")):
        if not paragraph:
            continue
        if len(paragraph) <= max_chars:
            chunks.append(paragraph)
            continue
        for start in range(0, len(paragraph), max_chars):
            piece = paragraph[start : start + max_chars].strip()
            if piece:
                chunks.append(piece)
    return chunks


def _prepare_row(row: dict[str, object], *, date_keys: tuple[str, ...]) -> dict[str, object]:
    """JSON の ISO 日付文字列を `date` に直す（SQLite の Date は date 型しか受けない）。"""
    prepared = dict(row)
    for key in date_keys:
        value = prepared.get(key)
        if isinstance(value, str):
            prepared[key] = date.fromisoformat(value) if value else None
        elif value is None:
            prepared[key] = None
    return prepared


async def seed_knowledge() -> tuple[int, int, int]:
    """`policy_documents` / `past_journals` → `knowledge_chunks` を冪等投入する（§4.7〜4.9）。

    戻り値は `(規程, 過去仕訳, チャンク)` の新規挿入件数。本文は**マスク済みの想定**で、
    個人情報を含めない（§5.1）。数値は `account_codes` / `role_limits` / `system_configs` が正で
    あり、本文には書かない（§5.5.1）。
    """
    documents = _load_reference_rows("policy_documents.json")
    journals = _load_reference_rows("past_journals.json")
    inserted_documents = 0
    inserted_journals = 0
    inserted_chunks = 0

    async with session_scope() as session:
        document_ids: dict[str, int] = {
            str(code): int(identifier)
            for code, identifier in (
                await session.execute(select(PolicyDocument.doc_code, PolicyDocument.id))
            ).all()
        }
        document_bodies: dict[str, str] = {
            str(row["doc_code"]): str(row["body"]) for row in documents
        }
        for row in documents:
            code = str(row["doc_code"])
            if code in document_ids:
                continue
            document = PolicyDocument(
                **_prepare_row(row, date_keys=("effective_from", "effective_to"))
            )
            session.add(document)
            await session.flush()
            document_ids[code] = int(document.id)
            inserted_documents += 1

        journal_ids: dict[str, int] = {
            str(code): int(identifier)
            for code, identifier in (
                await session.execute(select(PastJournal.journal_code, PastJournal.id))
            ).all()
        }
        journal_texts: dict[str, str] = {}
        for row in journals:
            code = str(row["journal_code"])
            journal_texts[code] = " ".join(
                part
                for part in (
                    str(row["vendor_name"]),
                    str(row["narration"]),
                    str(row.get("decision_note") or ""),
                )
                if part
            )
            if code in journal_ids:
                continue
            journal = PastJournal(**_prepare_row(row, date_keys=("journal_date",)))
            session.add(journal)
            await session.flush()
            journal_ids[code] = int(journal.id)
            inserted_journals += 1

        existing: set[tuple[str, int, int]] = {
            (str(source_type), int(source_id), int(chunk_index))
            for source_type, source_id, chunk_index in (
                await session.execute(
                    select(
                        KnowledgeChunk.source_type,
                        KnowledgeChunk.source_id,
                        KnowledgeChunk.chunk_index,
                    )
                )
            ).all()
        }

        def add_chunks(source_type: str, source_id: int, text: str) -> None:
            nonlocal inserted_chunks
            for index, piece in enumerate(chunk_document_text(text)):
                key = (source_type, source_id, index)
                if key in existing:
                    continue
                session.add(
                    KnowledgeChunk(
                        source_type=source_type,
                        source_id=source_id,
                        chunk_index=index,
                        chunk_text=piece,
                        meta_vector_version=RAG_INDEX_VERSION,
                        is_active=True,
                    )
                )
                existing.add(key)
                inserted_chunks += 1

        for code, identifier in document_ids.items():
            add_chunks(
                KnowledgeSourceType.POLICY_DOC.value, identifier, document_bodies.get(code, "")
            )
        for code, identifier in journal_ids.items():
            add_chunks(
                KnowledgeSourceType.PAST_JOURNAL.value, identifier, journal_texts.get(code, "")
            )

    return inserted_documents, inserted_journals, inserted_chunks


# ---------------------------------------------------------------------------
# M6: DEMO-30 の投入（設計書 §8.3 / ADR-12）
# ---------------------------------------------------------------------------


def _demo_payload() -> dict[str, Any]:
    """`demo30_claims.json` を読む（決定的なデータのみ。実行のたびに内容が変わらない）。"""
    payload = json.loads((SEED_DATA_DIR / DEMO30_DATA_FILE).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{DEMO30_DATA_FILE} は object でなければなりません")
    claims = payload.get("claims")
    if not isinstance(claims, list) or not claims:
        raise ValueError(f"{DEMO30_DATA_FILE} に claims（配列）がありません")
    return payload


def _as_naive_utc(value: str) -> datetime:
    """JST 表記の ISO 時刻を **DB 保存形の naive UTC** に直す（§4.0 の時系列規則と同じ）。"""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"時刻はタイムゾーン付きで書いてください: {value}")
    return parsed.astimezone(UTC).replace(tzinfo=None)


def _demo_trace_id(claim_no: str) -> str:
    """決定的な trace_id（同じ `claim_no` からは同じ UUID が返る。§4.11 の 36 桁）。"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"demo30:{claim_no}"))


def _demo_stage_progress() -> dict[str, Any]:
    """`stage_progress`（§4.11 / §6.0(f）。DEMO-30 は投入済みの判定なので DONE 形だけ作る）。"""
    progress: dict[str, Any] = {"stage": "DONE", "percent": 100}
    for index in range(len(PIPELINE_STAGE_PERCENT)):
        progress[f"stage{index}"] = "PASS"
    progress["warn_count"] = 0
    return progress


def _attendees_json(raw: dict[str, Any]) -> dict[str, Any]:
    """`attendees` を `attendees_json`（§4.2 の形）へ寄せる。名前はマスク済みしか持たない。"""
    return {
        "internal_count": int(raw.get("internal", 0)),
        "external_count": int(raw.get("external", 0)),
        "attendee_names_masked": [str(name) for name in raw.get("names_masked", [])],
    }


async def _seed_demo_pre_approvals(
    session: AsyncSession, rows: list[dict[str, Any]], user_ids: dict[str, int]
) -> int:
    """`pre_approvals` を `pre_approval_no` 突合で冪投入れする（§4.5 / E2E-4 の足場）。"""
    existing = set((await session.scalars(select(PreApproval.pre_approval_no))).all())
    inserted = 0
    for row in rows:
        pre_approval_no = str(row["pre_approval_no"])
        if pre_approval_no in existing:
            continue
        for key in ("applicant_user_code", "approver_user_code"):
            code = str(row[key])
            if code not in user_ids:
                raise ValueError(f"{pre_approval_no} の {key} が users にありません: {code}")
        session.add(
            PreApproval(
                pre_approval_no=pre_approval_no,
                applicant_id=user_ids[str(row["applicant_user_code"])],
                approver_id=user_ids[str(row["approver_user_code"])],
                kind=str(row["kind"]),
                approved_at=_as_naive_utc(str(row["approved_at"])),
                valid_from=date.fromisoformat(str(row["valid_from"])),
                valid_to=date.fromisoformat(str(row["valid_to"])),
                allowed_amount=(
                    None
                    if row.get("allowed_amount") is None
                    else int(str(row["allowed_amount"]))
                ),
                expected_vendor=(
                    None
                    if row.get("expected_vendor") is None
                    else str(row["expected_vendor"])
                ),
                purpose_text=str(row["purpose_text"]),
                status=str(row["status"]),
            )
        )
        existing.add(pre_approval_no)
        inserted += 1
    return inserted


async def _demo_user_index(
    session: AsyncSession, needed_codes: set[str]
) -> dict[str, tuple[int, str]]:
    """DEMO-30 が参照する `users` を user_code で引く（未投入では失敗させる。§4.2 の FK）。

    値は `(id, department)`。伝票の `department` は申請者の部署に揃える（§6.7 の見える範囲と
    同じにするためで、JSON 側に書かせて重複持たせない）。
    """
    rows = (
        await session.execute(select(User.user_code, User.id, User.department))
    ).all()
    index = {
        str(code): (int(identifier), str(department))
        for code, identifier, department in rows
    }
    missing = sorted(needed_codes - index.keys())
    if missing:
        raise ValueError(
            "DEMO-30 の投入には users が必要です。DEMO_USER_PASSWORD を設定してから"
            f" --seed-dataset {REFERENCE_DATASET} を実行してください"
            f"（未投入: {'/'.join(missing)}）"
        )
    return index


async def seed_kpi_demo30() -> dict[str, int]:
    """DEMO-30（KPI 検証用 30 件）を冪等に投入する（設計書 §8.3 / ADR-12）。

    戻り値はテーブルごとの新規挿入件数（`claims` / `receipt_items` / `pre_approvals` /
    `pipeline_runs` / `llm_calls`）。**2 回目はすべて 0** になる（`claim_no` と
    `pre_approval_no`、伝票の子行の有存在で突合するため）。件数の内訳
    （26/1/1/2・Stage 3 到達 28）の検算は `tests/unit/test_kpi_bucket_arithmetic.py` で行う。

    `llm_calls` は §8.3 の「`llm_mode = MOCK` は除外」を潜り抜けるため REAL に置くが、
    合成行であることは `provider` / `model` に語で残す（§9 R-1 の「実結果と見せない」方針は、
    画面が `dataset` を常に表示することで保つ。§7.4）。
    """
    payload = _demo_payload()
    claim_rows = [dict(row) for row in payload["claims"]]
    pre_rows = [dict(row) for row in payload.get("pre_approvals", [])]
    counts = {
        "claims": 0,
        "receipt_items": 0,
        "pre_approvals": 0,
        "pipeline_runs": 0,
        "llm_calls": 0,
    }

    async with session_scope() as session:
        applicants = await _demo_user_index(
            session, {str(row["applicant_user_code"]) for row in claim_rows}
        )
        user_ids = {code: identifier for code, (identifier, _) in applicants.items()}
        counts["pre_approvals"] = await _seed_demo_pre_approvals(session, pre_rows, user_ids)

        claim_ids: dict[str, int] = {
            str(claim_no): int(identifier)
            for claim_no, identifier in (
                await session.execute(select(ExpenseClaim.claim_no, ExpenseClaim.id))
            ).all()
        }
        for row in claim_rows:
            claim_no = str(row["claim_no"])
            if claim_no in claim_ids:
                continue
            applicant_id, department = applicants[str(row["applicant_user_code"])]
            submitted = _as_naive_utc(str(row["submitted_at"]))
            claim = ExpenseClaim(
                claim_no=claim_no,
                idempotency_key=str(row["idempotency_key"]),
                applicant_id=applicant_id,
                department=department,
                title=str(row["title"]),
                purpose_text=str(row["purpose_text"]),
                purpose_masked_text=str(row["purpose_masked_text"]),
                attendees_json=_attendees_json(dict(row.get("attendees", {}))),
                selected_account_code=str(row["selected_account_code"]),
                recommended_account_code=(
                    None
                    if row.get("recommended_account_code") is None
                    else str(row["recommended_account_code"])
                ),
                account_matched=(
                    None if row.get("account_matched") is None else bool(row["account_matched"])
                ),
                total_amount=_demo_items_total([dict(item) for item in row["receipt_items"]]),
                status=str(row["status"]),
                status_detail=_text_or_none(row.get("status_detail")),
                triage_tier=_text_or_none(row.get("triage_tier")),
                confidence_score=(
                    None
                    if row.get("confidence_score") is None
                    else float(str(row["confidence_score"]))
                ),
                ai_reasoning_summary=_text_or_none(row.get("ai_reasoning_summary")),
                return_guidance_text=_text_or_none(row.get("return_guidance_text")),
                parent_claim_id=None,  # 親は下記の 2 段目で埋める（行順に依存させない）
                resubmit_seq=int(row.get("resubmit_seq", 1)),
                version=int(row.get("version", 1)),
                period_key=jst_calendar_date(submitted).strftime("%Y-%m"),
                submitted_at=submitted,
                decided_at=_as_naive_utc(str(row["decided_at"])),
            )
            session.add(claim)
            await session.flush()
            claim_ids[claim_no] = int(claim.id)
            counts["claims"] += 1

        await _link_demo_parents(session, claim_rows, claim_ids)

        demo_ids = {claim_ids[str(row["claim_no"])] for row in claim_rows}
        counts["receipt_items"] = await _seed_demo_items(session, claim_rows, claim_ids, demo_ids)
        counts["pipeline_runs"], counts["llm_calls"] = await _seed_demo_runs(
            session, claim_rows, claim_ids, applicants
        )
    return counts


def _text_or_none(value: Any) -> str | None:
    """空でないときだけ str として読む（`None` は DB でも `None` のままで置く）。"""
    return None if value is None else str(value)


def _demo_items_total(items: list[dict[str, Any]]) -> int:
    """明細合計（§6.4 と同じ検算の式。`total_amount` は JSON に書かずここだけで数える）。"""
    return sum(int(item["amount_incl_tax"]) for item in items)


async def _link_demo_parents(
    session: AsyncSession, claim_rows: list[dict[str, Any]], claim_ids: dict[str, int]
) -> None:
    """再提出の連鎖（§4.2 の `parent_claim_id`）を結ぶ。§8.3 の「平均往復回数」の根拠そのもの。"""
    for row in claim_rows:
        parent_no = row.get("parent_claim_no")
        if parent_no is None:
            continue
        child_id = claim_ids.get(str(row["claim_no"]))
        parent_id = claim_ids.get(str(parent_no))
        if child_id is None or parent_id is None:
            raise ValueError(f"DEMO-30 の親伝票が見つかりません: {parent_no}")
        child = await session.get(ExpenseClaim, child_id)
        if child is None:  # pragma: no cover - 上の突合で存在は保証される
            raise ValueError(f"DEMO-30 の伝票が見つかりません: {row['claim_no']}")
        child.parent_claim_id = parent_id


async def _seed_demo_items(
    session: AsyncSession,
    claim_rows: list[dict[str, Any]],
    claim_ids: dict[str, int],
    demo_ids: set[int],
) -> int:
    """明細（§4.3）を伝票単位で冪投入れする。既存の明細がある伝票には足さない。"""
    if not demo_ids:
        return 0
    existing = set(
        (
            await session.scalars(
                select(ReceiptItem.claim_id).where(ReceiptItem.claim_id.in_(demo_ids))
            )
        ).all()
    )
    inserted = 0
    for row in claim_rows:
        claim_id = claim_ids.get(str(row["claim_no"]))
        if claim_id is None or int(claim_id) in existing:
            continue
        for item in row["receipt_items"]:
            prepared = _prepare_row(dict(item), date_keys=("receipt_date", "stay_start_date"))
            session.add(ReceiptItem(claim_id=int(claim_id), **prepared))
            inserted += 1
        existing.add(int(claim_id))
    return inserted


async def _seed_demo_runs(
    session: AsyncSession,
    claim_rows: list[dict[str, Any]],
    claim_ids: dict[str, int],
    applicants: dict[str, tuple[int, str]],
) -> tuple[int, int]:
    """`pipeline_runs` と `llm_calls`（§4.11 / §4.12）を結ぶ。Stage 3 到達の数はここが正。

    AI 差戻し（`stage3 = null`）は Stage 3 へ行かないので行を作らない（§8.3 の検算どおり）。
    実行台帳の数値は実測ではなく想定値（KPI はこれらの値を読まない）。
    """
    demo_ids = {
        claim_ids[str(row["claim_no"])]
        for row in claim_rows
        if str(row["claim_no"]) in claim_ids
    }
    existing: set[int] = set()
    if demo_ids:
        existing = set(
            (
                await session.scalars(
                    select(LlmCall.claim_id).where(LlmCall.claim_id.in_(demo_ids))
                )
            ).all()
        )
    runs = 0
    calls = 0
    for row in claim_rows:
        stage3 = row.get("stage3")
        claim_id = claim_ids.get(str(row["claim_no"]))
        if not isinstance(stage3, dict) or claim_id is None or int(claim_id) in existing:
            continue
        claim_no = str(row["claim_no"])
        trace_id = _demo_trace_id(claim_no)
        decided = _as_naive_utc(str(row["decided_at"]))
        run = PipelineRun(
            claim_id=int(claim_id),
            trace_id=trace_id,
            idempotency_key=f"demo30-run-{claim_no}",
            triggered_by=int(applicants[str(row["applicant_user_code"])][0]),
            kind=PipelineRunKind.DEMO_SEED.value,
            status=PipelineRunStatus.SUCCESS.value,
            stage_progress=_demo_stage_progress(),
            deterministic_latency_ms=DEMO_SEED_LATENCY_MS,
            llm_latency_ms=DEMO_SEED_LATENCY_MS,
            total_latency_ms=DEMO_SEED_LATENCY_MS * 2,
            started_at=_as_naive_utc(str(row["submitted_at"])),
            finished_at=decided,
        )
        session.add(run)
        await session.flush()
        session.add(
            LlmCall(
                trace_id=trace_id,
                claim_id=int(claim_id),
                pipeline_run_id=int(run.id),
                purpose=LlmCallPurpose.RAG_REASONING.value,
                provider=DEMO_SEED_PROVIDER,
                model=DEMO_SEED_MODEL,
                prompt_version=LLM_PROMPT_VERSION,
                schema_version=LLM_SCHEMA_VERSION,
                llm_mode=str(stage3.get("llm_mode", LlmMode.REAL.value)),
                attempt=1,
                max_attempts=1,
                status=str(stage3.get("llm_status", LlmCallStatus.SUCCESS.value)),
                request_masked={
                    "seed_dataset": DEMO_DATASET,
                    "purpose_masked_text": str(row["purpose_masked_text"]),
                },
                response_parsed={
                    "decision": str(stage3.get("decision", "UNKNOWN")),
                    "retrieval_count": int(stage3.get("retrieval_count", 0)),
                    "account_code": _text_or_none(row.get("recommended_account_code")),
                    "confidence": _text_or_none(row.get("confidence_score")),
                },
                input_tokens=None,
                output_tokens=None,
                cost_usd=None,
                latency_ms=DEMO_SEED_LATENCY_MS,
                created_at=decided,
            )
        )
        existing.add(int(claim_id))
        runs += 1
        calls += 1
    return runs, calls


async def run_demo30_seed() -> dict[str, int]:
    """参照マスト → DEMO-30 の順で投入する（`--seed-dataset demo30` の入口。設計書 §2.4）。

    参照マスタ（設定・勘定科目・上限・ユーザー・ナレッジ）の上に DEMO-30 を載せるので、
    コマンド 1 回で「デモできる DB」が揃う。戻り値は DEMO-30 のテーブル別件数。
    """
    await run_reference_seed()
    try:
        return await seed_kpi_demo30()
    finally:
        await dispose_engine()


async def run_reference_seed() -> tuple[int, int, int, int, int, int, int, int]:
    """参照シードを順序どおり実行する（件数は呼び出し順のタプルで返す）。

    `seed_access_users` はファイル不在なら 0 件の no-op（local 開発では無変化。
    `ACCESS_USERS_FILE` を置いたときだけ件数が伸びる）。
    """
    await run_startup_migrations()
    try:
        configs = await seed_system_configs()
        accounts = await seed_account_codes()
        limits = await seed_role_limits()
        users = await seed_users()
        access_users = await seed_access_users()
        documents, journals, chunks = await seed_knowledge()
        return configs, users, access_users, accounts, limits, documents, journals, chunks
    finally:
        await dispose_engine()


async def run_seed() -> int:
    """スキーマを head に揃えてから参照マスタを投入する（冪等）。戻り値は新規挿入の合計。"""
    counts = await run_reference_seed()
    return sum(counts)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
               prog="python -m app.db.seed",
        description="参照マスタ・設定の冪等シード（設計書 §4.18 / §8.3）",
    )
    parser.add_argument(
        "--seed-dataset",
        choices=[REFERENCE_DATASET, DEMO_DATASET],
        default=REFERENCE_DATASET,
        help="reference: 設定・参照マスタのみ / demo30: 参照マスタ + KPI 検証用の 30 件（§8.3）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.seed_dataset == DEMO_DATASET:
        try:
            counts = asyncio.run(run_demo30_seed())
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
        print(
            json.dumps(
                {
                    "dataset": DEMO_DATASET,
                    **{f"inserted_{key}": int(value) for key, value in counts.items()},
                },
                ensure_ascii=False,
            )
        )
        return 0
    (
        inserted_configs,
        inserted_users,
        inserted_access_users,
        inserted_accounts,
        inserted_limits,
        inserted_documents,
        inserted_journals,
        inserted_chunks,
    ) = asyncio.run(run_reference_seed())
    print(
        json.dumps(
            {
                "dataset": REFERENCE_DATASET,
                "inserted_system_configs": inserted_configs,
                "inserted_users": inserted_users,
                "inserted_access_users": inserted_access_users,
                "inserted_account_codes": inserted_accounts,
                "inserted_role_limits": inserted_limits,
                "inserted_policy_documents": inserted_documents,
                "inserted_past_journals": inserted_journals,
                "inserted_knowledge_chunks": inserted_chunks,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
