# 設計書 §2.4: バックアップ（WAL チェックポイント → data/app.db と data/receipt_originals/ の日付コピー）。
# 監査ログの 7 年保存（NFR-A1）はこのコピー運用で満たす。
$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$data = Join-Path $root "data"
$db = Join-Path $data "app.db"
if (-not (Test-Path $db)) {
    throw "data/app.db がありません。先に scripts/seed.ps1 を実行してください。"
}

$python = Join-Path $root "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "backend/.venv が見つかりません。設計書 §8.4 の手順で仮想環境を作成してください。"
}

# 生成物（*.pyc / __pycache__）を Dropbox 内へ書かない。venv は Dropbox 外（cache\venv-backend）のジャンクション先にある。
$env:PYTHONDONTWRITEBYTECODE = "1"

# WAL を本体へ畳んでからコピーする（コピー時点の内容を確定させる）
& $python -c "import sqlite3, sys; connection = sqlite3.connect(sys.argv[1]); connection.execute('PRAGMA wal_checkpoint(TRUNCATE)'); connection.close()" $db
if ($LASTEXITCODE -ne 0) { throw "WAL チェックポイントに失敗しました。" }

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$destination = Join-Path $data "backup\$stamp"
New-Item -ItemType Directory -Force -Path $destination | Out-Null
Copy-Item -Path $db -Destination (Join-Path $destination "app.db")

$originals = Join-Path $data "receipt_originals"
if (Test-Path $originals) {
    Copy-Item -Path $originals -Destination (Join-Path $destination "receipt_originals") -Recurse
}

Write-Output "backup: $destination"
