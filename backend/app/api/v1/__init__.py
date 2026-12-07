"""`/api/v1` のルータ束（設計書 §6.0(e)）。

M1 で auth（login / logout / me / csrf-token）、M2 で receipts と claims（precheck）、
M3 で claims の submit・pipeline-runs（ポーリング）・audit（verify）、M4 で claims の CRUD（§6.4〜
§6.7）・review（§6.6）・configs（§6.0(e / §6.10）・audit の検索・詳細・KPI
（§6.8 / §6.9）を追加した。

`/claims/precheck` と `/claims/{claim_id}/submit` を持つ claims ルータは、同じ `/claims` 接頭語を
持つ review ルータより**先に**登録する（静的な別経路なので衝突はしないが、読み順を固定して
OpenAPI の並びぶれを防ぐ。§8.2 G7-01 の検査はここを通る）。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.audit import router as audit_router
from app.api.v1.auth import router as auth_router
from app.api.v1.claims import router as claims_router
from app.api.v1.configs import router as configs_router
from app.api.v1.health import router as health_router
from app.api.v1.pipeline_runs import router as pipeline_runs_router
from app.api.v1.receipts import router as receipts_router
from app.api.v1.reviews import router as reviews_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
# M2: §6.2（原本の受付）と §6.3（事前検証）。precheck は動的パスより前に置く。
api_router.include_router(receipts_router)
api_router.include_router(claims_router)
# M4: §6.6（経理 HITL）。`/claims/{id}/review` は review 専用で、SoD は `deps.py` だけを見る。
api_router.include_router(reviews_router)
# M3: §6.0(f) ポーリングと §6.8 改ざん検証
api_router.include_router(pipeline_runs_router)
api_router.include_router(audit_router)
# M4: §6.0(e / §6.10（閾値・期限の設定。ADMIN のみ。変更は §4.14 の両方に残す）
api_router.include_router(configs_router)
