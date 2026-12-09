# 経費精算 AI エージェント

領収書の読み取りから AI 判定・承認までを 1 画面で完結させる社内ツールです。
FastAPI（Python 3.11）+ Next.js 14（App Router）のモノレポ構成です。

- **設計・仕様の正**: `implementation_plan.md`（v2.1・**読み取り専用**）
- **実装ルール**: `AGENTS.md` / `.agents/`（索引は `.agents/README.md`）
- **作業履歴**: `work_log.md`
- **人間向けの進め方**: `HUMANS.md`

> **このリポジトリに含まれるのは、実行に必要なソースと README のみ**です。
> `.agents/`・`AGENTS.md`・`HUMANS.md`・`implementation_plan.md`・`work_log.md`・分析 HTML・`backend/tests/`・`e2e/`・`demo/`・開発専用設定は**ローカル専用（Git 管理外）**です。

## 構成

| パス | 内容 |
| :--- | :--- |
| `backend/` | FastAPI・SQLAlchemy（async）・Alembic・pytest |
| `frontend/` | Next.js 14・TypeScript・Tailwind CSS |
| `e2e/` | Playwright（ローカルのみ・Git 管理外） |
| `scripts/` | 起動・シード・バックアップ（PowerShell） |
| `data/` | SQLite（`app.db`）・原本画像（**Git 管理外**） |
| `demo/receipts/` | 手動デモ用の領収書画像（ローカルのみ・Git 管理外） |

## 前提

- Windows 10/11 + PowerShell
- **Python 3.11.9**
- **Node.js 18 以上** + npm
- REAL（実 LLM）で動かす場合のみ: OpenAI 互換サーバー（既定 `http://192.168.1.101:8080/v1`）が起動していること

## 初回セットアップ

### 1. backend の仮想環境と依存関係

```powershell
cd <repo>\backend
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
```

このホストでは pip が直接外へ出られない場合があります。その場合は WinINET のプロキシを明示します。

```powershell
$proxy = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings').ProxyServer
.\.venv\Scripts\python.exe -m pip install --no-cache-dir --proxy $proxy -r requirements.txt -r requirements-dev.txt
```

### 2. 環境変数（`.env`）

```powershell
cd <repo>\backend
Copy-Item .env.example .env
```

`.env` に設定する主な値（**値は Git にコミットしない**）:

| 変数 | 説明 |
| :--- | :--- |
| `APP_ENV` | `dev` / `prod` / `test` |
| `SESSION_SECRET_KEY` | セッション署名鍵（32 バイト以上のランダム値） |
| `DEMO_USER_PASSWORD` | デモユーザー（EMP-001〜006）の共通パスワード。未設定だと `seed` は users を投入しない |
| `LLM_MODE` | `real` / `mock` / `auto` |
| `LLM_BASE_URL` | OpenAI 互換 API の URL（例: `http://192.168.1.101:8080/v1`） |
| `LLM_MODEL` | モデル名（例: `qwen3.8-flash-next-unsloth-ud-iq4_xs-v31`） |
| `OPENAI_API_KEY` | ローカル LLM でもダミー値を設定（空だと REAL にならない場合がある） |
| `LOG_LEVEL` | `INFO` / `DEBUG` など |

### 3. DB の初期化

```powershell
cd <repo>\backend
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.db.seed --seed-dataset demo30
```

- `alembic upgrade head` で **0009** まで適用します。
- `--seed-dataset demo30` は KPI 検証用の 30 件を追加します（冪等）。参照マスタだけなら外してください。
- `scripts\seed.ps1` を使う場合:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\seed.ps1 --seed-dataset demo30
```

### 4. frontend の依存関係

```powershell
cd <repo>\frontend
npm.cmd ci
```

（`package-lock.json` を使わない場合は `npm.cmd install`）

## 起動

ターミナルを 2 つ使います。

### backend（:8000）

```powershell
cd <repo>\backend
$env:NO_PROXY = "192.168.1.101,127.0.0.1,localhost"
$env:no_proxy = "192.168.1.101,127.0.0.1,localhost"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

または:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev-up.ps1
```

### frontend（:3000）

```powershell
cd <repo>\frontend
npm.cmd run dev
```

### 確認 URL

| URL | 内容 |
| :--- | :--- |
| http://127.0.0.1:3000 | 画面 |
| http://127.0.0.1:8000/docs | API ドキュメント |
| http://127.0.0.1:8000/api/v1/health | ヘルス（`schema_revision` が `0009`） |

## ログイン（デモ）

| 社員番号 | ロール | 用途 |
| :--- | :--- | :--- |
| `EMP-001` | APPLICANT | 申請・提出 |
| `EMP-002` | APPLICANT | 別の申請者 |
| `EMP-003` | ACCOUNTING | 承認・差戻し |
| `EMP-004` | ADMIN | 設定・閾値 |
| `EMP-005` | AUDITOR | 監査ログ・KPI（読み取り専用） |
| `EMP-006` | ACCOUNTING | 別の承認者（職務分掌の確認用） |

パスワードは `backend/.env` の `DEMO_USER_PASSWORD` です（README には書きません）。

## REAL（実 LLM）と MOCK

- `LLM_MODE=real` は設定した `LLM_BASE_URL` に実際に推論します。
- `LLM_MODE=mock` は LLM を呼ばず、**自動承認しません**（G5。全件 YELLOW/REVIEW に送るのが正しい挙動）。
- **REAL で自動承認まで確認するには `NO_PROXY` が必須**です。Windows のシステムプロキシ（Squid）を経由すると 502 → `UPSTREAM_ERROR` になります。
- 到達確認:

```powershell
Test-NetConnection 192.168.1.101 -Port 8080 -InformationLevel Quiet
```

## テスト

テストは**ローカルのみ**（リポジトリには含めていません）。開発環境では次を実行できます。

```powershell
# backend（unit + API 結合）
cd <repo>\backend
.\.venv\Scripts\python.exe -m pytest -q tests\unit tests\api

# frontend
cd <repo>\frontend
npm.cmd run lint
npx.cmd tsc --noEmit
npm.cmd run build
```

E2E（任意・Playwright）:

```powershell
cd <repo>\e2e
$env:E2E_LLM_MODE = "real"
$env:E2E_BROWSER_CHANNEL = "chrome"   # または "msedge"
$env:NO_PROXY = "192.168.1.101,127.0.0.1,localhost"
npx.cmd playwright test
```

この環境では Playwright の teardown がタイムアウト表示になることがあります（機能自体は DB の伝票状態で確認できます）。ブラウザでの手動確認のほうが確実です。

## DB のリセット・バックアップ

### バックアップ

```powershell
cd <repo>
powershell -ExecutionPolicy Bypass -File scripts\backup.ps1
```

`data/backup/<timestamp>/` に `app.db` と `receipt_originals/` をコピーします。

### リセット（やり直し）

```powershell
cd <repo>
# 1) backend を停止してから
powershell -ExecutionPolicy Bypass -File scripts\backup.ps1

# 2) DB を削除（WAL/SHM も）
Remove-Item data\app.db, data\app.db-wal, data\app.db-shm -ErrorAction SilentlyContinue

# 3) 再作成
cd backend
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.db.seed --seed-dataset demo30
```

- 原本画像も消す場合は `data\receipt_originals\` を削除します（**アップロード済み原本が失われます**）。
- `demo30` を入れない場合は `--seed-dataset demo30` を外してください。

## デモの流れ（領収書）

`demo/receipts/` に手動デモ用の領収書があります。

| ファイル | 内容 | 金額 | 用途 |
| :--- | :--- | ---: | :--- |
| `01_shinkansen_21000.png` | 新幹線（JR東日本） | ¥21,000 | プリセット① |
| `02_hotel_11500.png` | ホテル（1泊・朝食込） | ¥11,500 | プリセット① |
| `03_taxi_3300.png` | タクシー（T 番号は意図的に不正） | ¥3,300 | プリセット② |
| `04_meal_16000.png` | 会食（宛名は取引先） | ¥16,000 | プリセット③ |

1. `EMP-001` でログイン
2. `/apply` でプリセット①を選択（件名: 東京出張（客先打合せ）／社内 1 名・社外 1 名・株式会社サンプル商事）
3. `01` と `02` をアップロード → **AI 事前チェック** → **提出**
4. 判定結果を確認（REAL＋NO_PROXY なら自動承認、MOCK なら要確認）
5. 左の **「自分の伝票」** で一覧 → 行クリックで詳細（タイムライン）

アップロードした原本は、**「原本を取り消す」** から削除できます（提出前・未使用のみ）。

## トラブルシューティング

| 症状 | 対処 |
| :--- | :--- |
| `スクリプトの実行が無効` | `powershell -ExecutionPolicy Bypass -File scripts\xxx.ps1`、またはスクリプト内のコマンドを直接実行 |
| スクリプトが構文エラーになる | **UTF-8 BOM 付き**で保存する（`seed.ps1`・`dev-up.ps1`・`backup.ps1` は対応済み） |
| `pip install` が失敗する | WinINET のプロキシを `--proxy` で指定 |
| ポート 3000 / 8000 が使用中 | 別ポートで起動（frontend は `npm.cmd run dev -- -p 3100`） |
| 403 / CSRF エラー | 画面を再読み込みしてログインし直す |
| REAL なのに RED / `UPSTREAM_ERROR` | `NO_PROXY` の設定、LLM サーバーの起動、`LLM_TIMEOUT_SECONDS` を確認 |
| 原本に「端が切れています」警告 | 画像の周囲に余白を取る（R-1 は縮小後の端 8px 帯を見る） |
| Playwright でブラウザが見つからない | `$env:E2E_BROWSER_CHANNEL = "chrome"` または `"msedge"` |
| `/claims` が 404 になる | 古いビルドの可能性。`npm.cmd run build` または dev サーバーを再起動 |
| `[DEP0060] util._extend` の警告 | Next.js 14 内蔵の `http-proxy`（`/api/v1` の rewrite）由来。**動作に影響なし**。消す場合は起動前に `$env:NODE_OPTIONS="--disable-warning=DEP0060"` |
| `Cross origin request detected` の警告 | `/_next/*` への開発リクエスト。`next.config.mjs` の `allowedDevOrigins: ["127.0.0.1"]` で解消済み。**LAN の IP で開く場合は、その IP を配列に追加**（未許可のオリジンは 403 になる） |

## デプロイ（Cloudflare）— 計画中

実行契約は `deploy/CLOUDFLARE_DEPLOY_PLAN.md`（v1.1・§14 の Q&A と W4 承認まで完了。進捗は同書 §18 のチェックリスト）。

- 構成（予定）: Cloudflare Containers（FastAPI + Next.js を 1 コンテナ）+ Neon PostgreSQL + R2（原本）+ Cloudflare Access（One-time PIN）+ Worker はルーティングのみ。**D1 / Hyperdrive / Pages は不採用**
- 認証（予定）: Access OTP（アプリ/グローバルセッション 1 週間）+ アプリセッション 30 分無操作スライド / 12 時間絶対
- ホスト名はデプロイ計画書 §14.2 Q1 の記録どおり（設定値のみに焼く。Cloudflare へのドメイン追加と可用性の確認は C9）
- 秘密値: ローカルは `backend/.env`、Cloudflare 側は Worker Secrets に置く（リポジトリに値を書かない）
- **現状のコードはこの計画の影響を一切受けていない**（C2 以降で実装予定。ローカルの起動・デモ手順は不変）
- ここに起動手順・運用を書くのは C12（実装完了時）。運用手順の正は `implementation_plan.md` §2.4 のまま

## 参照

- `implementation_plan.md` — 設計・機能仕様の正（**編集しない**）
- `deploy/CLOUDFLARE_DEPLOY_PLAN.md` — Cloudflare デプロイの実行契約（v1.1・C1 完了）
- `AGENTS.md` / `.agents/README.md` — 実装・レビュー・セキュリティのルール
- `work_log.md` — 作業履歴・検証結果
- `HUMANS.md` — 人間側の進め方・レビュー観点
