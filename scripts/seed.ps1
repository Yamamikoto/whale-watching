# 設計書 §2.4 / §4.18: DB 初期化（alembic upgrade head → python -m app.db.seed）。
# 既定は参照マスタのみ。KPI 検証用の 30 件（DEMO-30）を載せるときは次を足す（設計書 §8.3 / §8.4）。
#   powershell -File scripts/seed.ps1 --seed-dataset demo30
# demo30 は参照マスタ（設定・勘定科目・役職上限・ユーザー・ナレッジ）の上に 30 件を載せる。
# 冪投なので、2 回目は何も増えない（`claim_no` と `pre_approval_no` で突合している）。
# ※ このファイルは **UTF-8 BOM 付き** で保存する（既定のコードページが cp932 の環境では、
#    BOM がないと PowerShell 5.1 が日本語のコメント行を読めないことがあるため）。
$ErrorActionPreference = "Stop"

# 生成物（*.pyc / __pycache__）を Dropbox 内へ書かない。venv は Dropbox 外（cache\venv-backend）のジャンクション先にある。
$env:PYTHONDONTWRITEBYTECODE = "1"

$backend = Join-Path $PSScriptRoot "..\backend"
$python = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "backend/.venv が見つかりません。設計書 §8.4 の手順で仮想環境を作成してください。"
}

Push-Location $backend
try {
    & $python -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "alembic upgrade head が失敗しました。" }
    & $python -m app.db.seed @args
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
