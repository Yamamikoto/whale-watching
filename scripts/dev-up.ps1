# 設計書 §2.4: backend の開発起動（uvicorn --reload / port 8000）。
# frontend（npm run dev / port 3000）は M5 で追加する。
#
# -NoReload: uvicorn の自動再読込を使わない（サンドボックス等、マルチプロセスの名前付きパイプが
# 使えない環境での起動確認・E2E 用。既定は設計書 §2.4 どおり --reload 有効）。
param(
    [switch]$NoReload
)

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
    if ($LASTEXITCODE -ne 0) { throw "alembic upgrade head が失敗しました（アプリを起動しません）。" }
    if ($NoReload) {
        & $python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
    }
    else {
        & $python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
    }
}
finally {
    Pop-Location
}
