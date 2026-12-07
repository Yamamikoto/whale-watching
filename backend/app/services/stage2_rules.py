"""Stage 2 の評価コンテキスト作成と実行口（設計書 §5.2 / §5.3 / §6.3）。

- **このモジュールだけが DB を読む**。`app/services/rules/group*.py` は純粋関数のまま、ここで
  組み上げた dataclass を渡す（§5.2「`stage2_rules.py` が評価コンテキストを組み立てて渡す」）。
- LLM は呼ばない（§5.2・§6.3 の p95 < 300ms。`app.services.llm_client` は import しない）。
- 読み取り専用にする（書き込まない。`POST /claims/precheck` は誰の行も増やさない）。
- 判定に使う数値は `system_configs` / `role_limits` / `user_limits_override` / `account_codes`
  からのみ読む（D4-19。コード側に「既定値」を置かず、設定が無いときは明示的に失敗する）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.config import get_settings
from app.constants import (
    QUALITY_DETAIL_PDF_TEXT,
    AccountCategory,
    ClaimStatus,
    ConfigValueType,
    LimitKind,
)
from app.db.models import (
    AccountCode,
    ExpenseClaim,
    PreApproval,
    ReceiptFile,
    ReceiptItem,
    RoleLimit,
    SystemConfig,
    UserLimitOverride,
)
from app.schemas.precheck import PreCheckRequest
from app.services.rules import (
    ReceiptFileState,
    RuleAccount,
    RuleAttendees,
    RuleEvaluationInput,
    RuleItem,
    RuleLevel,
    RuleLimits,
    RulePreApproval,
    RuleResult,
    expected_tax_amount,
    group1_image,
    group2_purpose,
    group3_attendees,
    group4_numeric,
    group5_policy,
    group6_einvoice,
    per_person_amount_incl_tax,
)

#: Stage 2 が読む `system_configs` のキー（§4.14。値そのものはシードデータが正）
CONFIG_RECEIPT_EXPIRY_DAYS: str = "receipt_expiry_days"
CONFIG_BUDGET_QUOTA_AMOUNT: str = "budget_quota_monthly_yen"


class Stage2ConfigurationError(RuntimeError):
    """判定に必要な設定行が無い / 値が不正（既定値を作らないための明示的な失敗）。"""


class UnknownAccountCodeError(Stage2ConfigurationError):
    """要求された勘定科目が `account_codes` に無い（§4.6。入力由来なので 400 にする）。"""


@dataclass(frozen=True)
class DerivedValues:
    """§6.3 の `derived`（「何を計算して言われたか」を申請者へ返す計算過程）。"""

    expiry_days_left: int | None = None
    per_person_amount: int | None = None
    expected_tax_amount: int | None = None


@dataclass(frozen=True)
class Stage2Outcome:
    """Stage 2 の実行結果（ルール判定と派生値）。API へはここから §6.3 の JSON を作る。"""

    results: tuple[RuleResult, ...]
    derived: DerivedValues

    @property
    def blocking(self) -> tuple[RuleResult, ...]:
        return tuple(result for result in self.results if result.level is RuleLevel.BLOCK)

    @property
    def warnings(self) -> tuple[RuleResult, ...]:
        return tuple(
            result for result in self.results if result.level in (RuleLevel.WARN, RuleLevel.INFO)
        )

    @property
    def is_valid(self) -> bool:
        """BLOCK が 0 件のとき true（§6.3。precheck を 4xx にしないための判断もここで行う）。"""
        return not self.blocking


def jst_calendar_date(moment: datetime) -> date:
    """UTC 時刻を **JST のカレンダー日**へ直す（期限の境界。§5.3(3) / NFR-T1）。"""
    zone = ZoneInfo(get_settings().app_timezone)
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return aware.astimezone(zone).date()


def now_jst_calendar_date() -> date:
    """「今提出したと仮定した」基準日（§6.3。precheck の期限判定はここを起算点にする）。"""
    return jst_calendar_date(datetime.now(UTC))


async def _read_config_int(db: AsyncSession, key: str, *, required: bool) -> int | None:
    """`system_configs` から int を読む（§4.14 の型検査。壊れている値を黙って無方にしない）。"""
    row = await db.get(SystemConfig, key)
    if row is None:
        if required:
            raise Stage2ConfigurationError(f"system_configs に {key} が無い")
        return None
    if row.value_type != ConfigValueType.INT.value:
        raise Stage2ConfigurationError(f"system_configs {key} は int でなければならない")
    try:
        value = int(str(row.value))
    except ValueError as exc:
        raise Stage2ConfigurationError(f"system_configs {key} の値は int として読めない") from exc
    return value


async def _role_limit_value(
    db: AsyncSession, *, user_id: int, role_code: str, limit_kind: str
) -> int | None:
    """`role_limits` → 個人別の上書き（`user_limits_override`）の順で解決する（§4.19）。"""
    override = await db.get(UserLimitOverride, (user_id, limit_kind))
    if override is not None and _override_is_active(override):
        return int(override.limit_amount)
    row = await db.get(RoleLimit, (role_code, limit_kind))
    if row is None or row.limit_amount is None:
        return None
    return int(row.limit_amount)


def _override_is_active(override: UserLimitOverride) -> bool:
    """有効期間の範囲にある上書きだけを当てる（§4.19 の valid_from / valid_to）。"""
    today = now_jst_calendar_date()
    return override.valid_from <= today <= override.valid_to


async def resolve_limits(db: AsyncSession, *, user_id: int, role_code: str) -> RuleLimits:
    """`system_configs` + `role_limits` から解決済みの上限値を組み立てる（§5.2 の「設定値」）。"""
    expiry_days = await _read_config_int(db, CONFIG_RECEIPT_EXPIRY_DAYS, required=True)
    budget_quota = await _read_config_int(db, CONFIG_BUDGET_QUOTA_AMOUNT, required=False)
    hotel_per_night = await _role_limit_value(
        db, user_id=user_id, role_code=role_code, limit_kind=LimitKind.HOTEL_PER_NIGHT.value
    )
    return RuleLimits(
        receipt_expiry_days=0 if expiry_days is None else int(expiry_days),
        hotel_per_night_limit=hotel_per_night,
        per_person_limit=await _resolve_per_person_limit(
            db, user_id=user_id, role_code=role_code
        ),
        # 0 は「予算枠を設定しない（v2 のモックを無効にする）」という意味（§5.2 R-5）
        budget_quota_amount=(
            None if budget_quota is None or int(budget_quota) <= 0 else int(budget_quota)
        ),
    )


async def _resolve_per_person_limit(
    db: AsyncSession, *, user_id: int, role_code: str
) -> int | None:
    """接待（社外）と社内飲食の、その人向けの 1 人あたり上限（§4.19。未設定なら判定しない）。"""
    for limit_kind in (LimitKind.MEAL_EXTERNAL_PER_PERSON, LimitKind.MEAL_INTERNAL_PER_PERSON):
        value = await _role_limit_value(
            db, user_id=user_id, role_code=role_code, limit_kind=limit_kind.value
        )
        if value is not None:
            return value
    return None


async def load_account(db: AsyncSession, *, code: str, role_code: str) -> RuleAccount:
    """`account_codes` を読む（§4.6）。`role_limits` の「要事前申請」もここで合成する（R-5）。"""
    row = await db.get(AccountCode, code)
    if row is None:
        raise UnknownAccountCodeError(f"account_codes に {code} が無い")
    role_requirement = await db.get(
        RoleLimit, (role_code, LimitKind.ENTERTAIN_PRE_APPROVAL.value)
    )
    # 役職別の「要事前申請」は、接待（社外を交える食事）の科目にだけ効かせる（§5.2 R-5 の表は
    # 接待を対象にしている。社内飲食や旅費まで同じ語で括らない）。
    role_requires = bool(
        role_requirement is not None
        and role_requirement.requires_pre_approval
        and str(row.category) == AccountCategory.MEAL_EXTERNAL.value
    )
    requires_pre_approval = bool(row.requires_pre_approval) or role_requires
    return RuleAccount(
        code=str(row.code),
        category=str(row.category),
        requires_pre_approval=requires_pre_approval,
        default_tax_rate=None if row.default_tax_rate is None else int(row.default_tax_rate),
        person_limit_amount=(
            None if row.person_limit_amount is None else int(row.person_limit_amount)
        ),
    )


async def load_receipt_files(
    db: AsyncSession, *, owner_user_id: int, receipt_file_ids: list[int]
) -> dict[int, ReceiptFileState]:
    """参照された原本だけを property 化して読む（自分以外が所有する原本は見せない。§4.4）。"""
    if not receipt_file_ids:
        return {}
    rows = (
        await db.scalars(
            select(ReceiptFile).where(
                ReceiptFile.id.in_(receipt_file_ids),
                ReceiptFile.owner_user_id == owner_user_id,
            )
        )
    ).all()
    states: dict[int, ReceiptFileState] = {}
    for row in rows:
        detail = row.quality_detail if isinstance(row.quality_detail, dict) else {}
        pdf_text_present = detail.get(QUALITY_DETAIL_PDF_TEXT)
        states[int(row.id)] = ReceiptFileState(
            receipt_file_id=int(row.id),
            sha256=str(row.sha256),
            quality_status=str(row.quality_status),
            image_width=None if row.image_width is None else int(row.image_width),
            image_height=None if row.image_height is None else int(row.image_height),
            blur_score=None if row.blur_score is None else float(row.blur_score),
            crop_edge_flag=None if row.crop_edge_flag is None else bool(row.crop_edge_flag),
            mime_type=str(row.mime_type),
            pdf_text_present=None if pdf_text_present is None else bool(pdf_text_present),
        )
    return states


async def load_pre_approvals(
    db: AsyncSession, applicant_user_id: int
) -> tuple[RulePreApproval, ...]:
    """申請者本人の事前申請（§4.5 の 3 点突合に使う。§5.2 R-5 で DB を読むのはここだけ）。"""
    rows = (
        await db.scalars(
            select(PreApproval).where(PreApproval.applicant_id == applicant_user_id))
        ).all()
    return tuple(
        RulePreApproval(
            pre_approval_no=str(row.pre_approval_no),
            kind=str(row.kind),
            valid_from=row.valid_from,
            valid_to=row.valid_to,
            status=str(row.status),
            allowed_amount=None if row.allowed_amount is None else int(row.allowed_amount),
            expected_vendor=None if row.expected_vendor is None else str(row.expected_vendor),
        )
        for row in rows
    )


def _active_claims_of_applicant(
    applicant_user_id: int, *, exclude_claim_id: int | None = None
) -> Select[tuple[int]]:
    """取り下げ済みを除く自分の伝票だけを返す部分条件（§4.2 の CANCELLED を除く、§5.2 R-4）。

    `exclude_claim_id` は「いま提出している伝票自身」を重複判定から外すためのもの
    （submit / reprocess では伝票が既に存在するため、自分自身を「他の伝票」と数えない）。
    """
    statement = select(ExpenseClaim.id).where(
        ExpenseClaim.applicant_id == applicant_user_id,
        ExpenseClaim.status != ClaimStatus.CANCELLED.value,
    )
    if exclude_claim_id is not None:
        statement = statement.where(ExpenseClaim.id != exclude_claim_id)
    return statement


async def load_used_receipt_sha256s(
    db: AsyncSession,
    *,
    applicant_user_id: int,
    candidate_sha256s: set[str],
    exclude_claim_id: int | None = None,
) -> frozenset[str]:
    """自分の他の伝票で既に使われている SHA-256（§5.2 R-4 `ERR_DUPLICATE_RECEIPT`）。"""
    if not candidate_sha256s:
        return frozenset()
    rows = await db.scalars(
        select(ReceiptFile.sha256)
        .join(ReceiptItem, ReceiptItem.receipt_file_id == ReceiptFile.id)
        .where(
            ReceiptItem.claim_id.in_(
                _active_claims_of_applicant(applicant_user_id, exclude_claim_id=exclude_claim_id)
            ),
            ReceiptFile.sha256.in_(candidate_sha256s),
        )
    )
    return frozenset(str(value) for value in rows)


async def load_duplicate_suspect_keys(
    db: AsyncSession,
    *,
    applicant_user_id: int,
    request: PreCheckRequest,
    exclude_claim_id: int | None = None,
) -> frozenset[tuple[str, str, int]]:
    """他の伝票にある (支払先, 日付, 税込額)（§5.2 R-4 `ERR_DUPLICATE_SUSPECT` の候補キー）。"""
    wanted = {
        (str(payload.vendor_name), payload.receipt_date.isoformat(), int(payload.amount_incl_tax))
        for payload in request.receipt_items
        if payload.receipt_date is not None
    }
    if not wanted:
        return frozenset()
    rows = await db.execute(
        select(
            ReceiptItem.vendor_name,
            ReceiptItem.receipt_date,
            ReceiptItem.amount_incl_tax,
        ).where(
            ReceiptItem.claim_id.in_(
                _active_claims_of_applicant(applicant_user_id, exclude_claim_id=exclude_claim_id)
            )
        )
    )
    found = {
        (str(vendor), day.isoformat(), int(amount))
        for vendor, day, amount in rows
        if day is not None
    }
    return frozenset(key for key in wanted if key in found)


def build_evaluation_input(
    request: PreCheckRequest,
    *,
    applicant_user_id: int,
    applicant_role_code: str,
    account: RuleAccount,
    limits: RuleLimits,
    receipt_files: dict[int, ReceiptFileState],
    pre_approvals: tuple[RulePreApproval, ...],
    used_receipt_sha256s: frozenset[str],
    duplicate_suspect_keys: frozenset[tuple[str, str, int]],
    submitted_jst_date: date | None,
) -> RuleEvaluationInput:
    """バリデート済みの要求を、ルール関数用の値へ組み替える（§5.2 の「評価コンテキスト」）。"""
    items = tuple(
        RuleItem(
            index=index,
            item_kind=str(payload.item_kind),
            vendor_name=str(payload.vendor_name),
            amount_excl_tax=int(payload.amount_excl_tax),
            tax_amount=int(payload.tax_amount),
            amount_incl_tax=int(payload.amount_incl_tax),
            tax_rate=int(payload.tax_rate),
            receipt_date=payload.receipt_date,
            stay_start_date=payload.stay_start_date,
            nights=None if payload.nights is None else int(payload.nights),
            meal_breakfast_amount=(
                None
                if payload.meal_breakfast_amount is None
                else int(payload.meal_breakfast_amount)
            ),
            invoice_t_number=(
                None if payload.invoice_t_number is None else str(payload.invoice_t_number)
            ),
            is_invoice_valid=payload.is_invoice_valid,
            is_transitional_80=bool(payload.is_transitional_80),
            invoice_status_note=(
                None if payload.invoice_status_note is None else str(payload.invoice_status_note)
            ),
            receipt_file_id=payload.receipt_file_id,
        )
        for index, payload in enumerate(request.receipt_items)
    )
    attendees = RuleAttendees(
        internal=request.attendees.internal,
        external=request.attendees.external,
        external_companies=tuple(str(name) for name in request.attendees.external_companies),
    )
    return RuleEvaluationInput(
        applicant_user_id=applicant_user_id,
        applicant_role_code=applicant_role_code,
        selected_account_code=str(request.selected_account_code),
        purpose_text=str(request.purpose_text),
        attendees=attendees,
        items=items,
        account=account,
        limits=limits,
        claim_date=request.claim_date,
        claim_total_amount=None,
        pre_approval_no=request.pre_approval_no,
        pre_approvals=pre_approvals,
        receipt_files=receipt_files,
        used_receipt_sha256s=used_receipt_sha256s,
        duplicate_suspect_keys=duplicate_suspect_keys,
        submitted_jst_date=submitted_jst_date,
    )


def build_derived(inputs: RuleEvaluationInput) -> DerivedValues:
    """期限残日数・1 人あたり単価・期待税額（§6.3 の `derived` に載せる値の計算そのもの）。"""
    expiry_days = int(inputs.limits.receipt_expiry_days)
    expiry_days_left: int | None = None
    if inputs.submitted_jst_date is not None:
        remaining = [
            expiry_days - (inputs.submitted_jst_date - item.receipt_date).days
            for item in inputs.items
            if item.receipt_date is not None
        ]
        if remaining:
            expiry_days_left = min(remaining)
    expected_total = sum(
        expected_tax_amount(item.amount_excl_tax, item.tax_rate) for item in inputs.items
    )
    return DerivedValues(
        expiry_days_left=expiry_days_left,
        per_person_amount=per_person_amount_incl_tax(inputs.items, inputs.attendees),
        expected_tax_amount=expected_total if inputs.items else None,
    )


def run_stage2_rules(inputs: RuleEvaluationInput) -> Stage2Outcome:
    """ルール 6 群を R-1 → R-6 の順に評価する（§5.2 の評価順。R-1 で止まれば他を見ない）。

    §5.2 の先頭 note「群ごとの判定順序は R-1 → R-6（早期に遮れるものを先に置く）」と、
    §8.2 D4-18「R-1 で遮したら他は評価しない」を、ここで固定する。
    """
    results: list[RuleResult] = list(group1_image.evaluate(inputs))
    if any(result.level is RuleLevel.BLOCK for result in results):
        return Stage2Outcome(results=tuple(results), derived=build_derived(inputs))
    for evaluate_group in (
        group2_purpose.evaluate,
        group3_attendees.evaluate,
        group4_numeric.evaluate,
        group5_policy.evaluate,
        group6_einvoice.evaluate,
    ):
        results.extend(evaluate_group(inputs))
    return Stage2Outcome(results=tuple(results), derived=build_derived(inputs))


async def evaluate_precheck(
    db: AsyncSession,
    *,
    request: PreCheckRequest,
    applicant_user_id: int,
    applicant_role_code: str,
    submitted_at: datetime | None = None,
    exclude_claim_id: int | None = None,
) -> Stage2Outcome:
    """`POST /claims/precheck` の裏側（§6.3）。読み取り専用・LLM 不使用で Stage 2 を実行する。

    `exclude_claim_id` は submit / reprocess のように**伝票が既に存在する**経路で、
    自分自身を重複判定の対象から外すために渡す（precheck では None）。
    """
    limits = await resolve_limits(db, user_id=applicant_user_id, role_code=applicant_role_code)
    account = await load_account(
        db, code=str(request.selected_account_code), role_code=applicant_role_code
    )
    receipt_file_ids = [
        item.receipt_file_id
        for item in request.receipt_items
        if item.receipt_file_id is not None
    ]
    receipt_files = await load_receipt_files(
        db, owner_user_id=applicant_user_id, receipt_file_ids=receipt_file_ids
    )
    pre_approvals = await load_pre_approvals(db, applicant_user_id)
    used_sha256s = await load_used_receipt_sha256s(
        db,
        applicant_user_id=applicant_user_id,
        candidate_sha256s={state.sha256 for state in receipt_files.values()},
        exclude_claim_id=exclude_claim_id,
    )
    suspect_keys = await load_duplicate_suspect_keys(
        db,
        applicant_user_id=applicant_user_id,
        request=request,
        exclude_claim_id=exclude_claim_id,
    )
    inputs = build_evaluation_input(
        request,
        applicant_user_id=applicant_user_id,
        applicant_role_code=applicant_role_code,
        account=account,
        limits=limits,
        receipt_files=receipt_files,
        pre_approvals=pre_approvals,
        used_receipt_sha256s=used_sha256s,
        duplicate_suspect_keys=suspect_keys,
        submitted_jst_date=(
            jst_calendar_date(submitted_at)
            if submitted_at is not None
            else now_jst_calendar_date()
        ),
    )
    return run_stage2_rules(inputs)
