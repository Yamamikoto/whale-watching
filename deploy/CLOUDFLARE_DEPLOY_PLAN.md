# 経費精算AIエージェント Cloudflare デプロイ計画書

| 項目 | 内容 |
| :--- | :--- |
| 版数 | **v1.1**（v1.0→v1.1: §14 の Q1〜Q10 回答と W4 承認（2026-12-07）の反映。変更内容は §14.2 と §18 C1 行を参照） |
| 作成日 | 2026-12-07 |
| ステータス | **実行（C0・C1・C2・C3・C4 完了）**。C2/C3 の受入充足は §9 C2・C3 と work_log 2026-12-08〜09、C4 の受入充足と GLM レビュー受領・判断記録は §9 C4 と work_log 2026-12-10 を参照（残 findings は work_log の受領記録が正）。次は C5 だが、着手前に利用者の指示を待つ |
| 対象 | `backend/`（FastAPI）・`frontend/`（Next.js 14）・`data/`（開発 SQLite） |
| 設計の正（SSoT） | `implementation_plan.md`（v2.2。実装時に v2.3 へ更新予定） |
| 実行主体 | 別タスク画面の AI エージェント / 人間 |
| このファイルの位置づけ | **実行契約**。会話履歴を参照しなくても、このファイルだけで実行できるように書く |

> **重要**
> - このファイルには**秘密値（パスワード・API キー・接続文字列・セッション鍵・実メールアドレス）を書かない**。値は `backend/.env`、Worker Secret、Git 管理外ファイルに置く。
> - 業務ロジック（Stage 1〜4、ルール 6 群、スコアリング、監査ハッシュ連鎖）は変更しない。変更が必要なら別計画とし、利用者の承認を得る。
> - 実装開始前に **§14 の質問**を利用者へ確認する。回答が揃うまで C2 以降を開始しない。
> - 作業は `.agents/skills/work-procedure/SKILL.md` の W1〜W10 に従い、**W4（方針提示・承認待ち）で停止**する。
> - 各作業の完了時に `work_log.md` へ追記する（作業日・対象ファイル・実行コマンドと結果・未実施・人間の確認点）。

---

## 0. このファイルの使い方（別タスク画面向け）

1. 本書と `implementation_plan.md` の該当章、`.agents/README.md` を読む。
2. **§14 の質問**を `ask_user_question`（`options` は配列）で確認し、回答を §14.2 に追記する。秘密値はチャットに貼らせず、置き場所だけ確認する。
3. W3 で実装方針を提示し、**W4 で承認を待つ**。承認前にファイルを変更しない。
4. 承認後、**C1 → C2 → … → C12 の順**に実行する。各 C の受入条件を満たすまで次へ進まない。
5. 変更したファイル・実行したコマンド・結果・未実施を `work_log.md` に追記する。
6. 仕様変更は `implementation_plan.md` の §2.3（ADR）と §12 に記録する。無断で設計書を書き換えない。
7. 計画外の変更（業務ロジック、UI の全面改修、無関係なリファクタ）をしない。

**C0（今回のタスクで完了）**: 本書の作成のみ。コード変更・依存追加・Docker build・デプロイ・テスト実行・他ドキュメント更新は行っていない。

---

## 1. 目的・成功条件・スコープ

### 1.1 目的

現行アプリ（FastAPI + Next.js）を **Cloudflare Containers** 上で稼働させ、利用者は **Cloudflare Access のメール + ワンタイム PIN** で認証する（Access アプリ/グローバルセッションは 1 週間＝ PIN 再入力は 1 週間に 1 回まで）。**アプリセッションは 30 分無操作（スライド）/ 12 時間絶対**（§14.2 Q7 改訂・案 A。従来の「7 日間維持」は Access 層で実現する読み替え）。DB は **Neon PostgreSQL**、原本は **Cloudflare R2**、LLM は**公開 OpenAI 互換 API** を使う。

### 1.2 成功条件

1. Access の OTP でログインでき、パスワード入力なしで `/auth/me` が返る。
2. Access アプリ/グローバルセッションは 1 週間を維持。**アプリセッションは 30 分無操作（スライド）/ 12 時間絶対**（§14.2 Q7 改訂・案 A、詳細は §8.3）。Cookie 属性と CSRF 期限はテストで検証する。
3. 伝票作成 → 原本アップロード → precheck → 提出 → 自動承認/要確認 → レビュー → 監査 KPI/改ざん検証が、Cloudflare 上で通しで動く。
4. コンテナ再起動・コールドスタート後も伝票・監査ログ・原本が保持される（Neon + R2）。
5. 既存テスト（SQLite）と新規 PostgreSQL テストが通り、`ruff` / `mypy` / `tsc` / `next build` が通る。
6. 直接オリジン（コンテナ）へ Access を迂回して到達できない。JWT 偽造・欠落・aud 不一致は 401、未登録メールは 403。

### 1.3 スコープ

| 区分 | 内容 |
| :--- | :--- |
| **in** | Access OTP 認証、アプリセッション方式（無操作 30 分 / 絶対 12 時間）、Cloudflare Containers、Neon PostgreSQL、R2 原本、Worker ルーティング、監査・KPI の維持、テスト、ドキュメント |
| **out** | Workers（Python）への全面移植、D1 採用、Hyperdrive 採用、Pages 採用、SQLite からの既存データ移行、マルチインスタンス/HA、ERP・全銀 FB・締め処理、業務ロジックの変更 |

---

## 2. 固定事項と前提

| 項目 | 固定値・前提 |
| :--- | :--- |
| コンピュート | Cloudflare Containers（1 インスタンス固定） |
| DB | **Neon PostgreSQL**（Tokyo 推奨） |
| 原本 | Cloudflare R2（非公開バケット） |
| 認証 | Cloudflare Access（One-time PIN）+ アプリセッション 30 分無操作（スライド）/ 12 時間絶対（§14.2 Q7 改訂。Access アプリ/グローバルは 1 週間） |
| LLM | 公開 OpenAI 互換 API（JSON Schema 対応）※モデルは §14.2 Q6 により `gemini-3.8-flash` |
| エッジ | Worker はルーティング/認証補助のみ。業務ロジックを置かない |
| 不採用 | Workers への全面移植、D1、Hyperdrive、Pages |
| 本番データ | demo30 を投入しない（ステージングのみ）。既存 SQLite データは移行しない |
| スケール | 1 インスタンス・手動。HA/マルチリージョンは対象外 |

---

## 3. 現状アプリの制約（なぜこの構成か）

| 現行要素 | 実装 | Cloudflare での問題 |
| :--- | :--- | :--- |
| DB | SQLite ファイル + WAL + FTS5 + SQLite トリガ | Containers のディスクは**エフェメラル**。永続化には外部 DB が必要 |
| 原本 | `data/receipt_originals/` のローカルファイル | 再起動で消える。R2 へ外出しが必要 |
| バックグラウンド | `asyncio.create_task`（プロセス内） | コンテナ停止で実行が消える。単一インスタンス固定 + 孤児回収が必要 |
| 認証 | 自前セッション + Argon2id + CSRF | Access と併用するため JWT 検証とユーザー対応付けを追加 |
| 依存 | `argon2-cffi` / `pillow` / `aiosqlite`（C 拡張・FS 前提） | Workers の Pyodide では非現実的。Containers ならそのまま動く |

---

## 4. Containers / Workers / Pages の比較とベストプラクティス

### 4.1 比較表

| 観点 | **Cloudflare Containers** | **Cloudflare Workers** | **Cloudflare Pages** |
| :--- | :--- | :--- | :--- |
| 実体 | Docker コンテナ（フル Linux） | V8 アイソレート（JS/TS。Python は Pyodide） | 静的アセット + Pages Functions（Workers ランタイム） |
| 実行モデル | 常駐プロセス。TCP・長時間処理・DB 接続可 | リクエスト単位。CPU 10ms（Free）/ 30 秒（Paid 既定、最大 5 分） | 静的配信 + Functions（Workers と同じ CPU/リクエスト枠） |
| メモリ | 256 MiB〜12 GiB（instance type） | 128 MB / isolate | 静的は無制限、Functions は Workers 準拠 |
| ディスク | 2〜20 GB。**エフェメラル**（再起動で初期化） | 永続ディスクなし | なし |
| 永続化 | 外部 DB / R2 が必須 | D1 / KV / R2 / Durable Objects | Functions から同じ bindings |
| スケール | 名前付き DO インスタンス。**自動スケールなし** | グローバル自動。リクエスト上限なし（Paid） | 静的は CDN。Functions は Workers 準拠 |
| コールドスタート | 1〜3 秒（イメージ・起動処理次第） | 非常に速い | 静的は即時、Functions は Workers 準拠 |
| デプロイ | Docker イメージ + `wrangler`/`cf` | `wrangler deploy` | Git 連携 or Direct Upload |
| 料金 | Workers Paid $5/月 + vCPU/メモリ/ディスク/egress | Free 100k req/日、Paid $5/月〜 | 静的リクエスト無料。Functions は Workers 枠 |
| 本アプリの適性 | **高（バックエンド本体）** | **中（エッジのルーティング/認証補助）** | **低（静的フロントのみ。今回は不採用）** |

**参照**
- [Containers の料金](https://developers.cloudflare.com/containers/platform/pricing/)
- [Containers FAQ（ディスクはエフェメラル）](https://developers.cloudflare.com/containers/faq/)
- [Workers の制限](https://developers.cloudflare.com/workers/platform/limits/)
- [Pages の制限](https://developers.cloudflare.com/pages/platform/limits/)
- [Pages から Workers への移行（2026 年は Workers 推奨）](https://developers.cloudflare.com/workers/static-assets/migration-guides/migrate-from-pages/)
- [OpenNext（Next.js を Workers で動かす）](https://opennext.js.org/cloudflare)

### 4.2 判定

- **アプリ本体（FastAPI + SQLAlchemy + argon2 + Pillow + プロセス内タスク）は Containers 以外で動かない。** Workers はメモリ 128 MB・永続ディスクなし・C 拡張/Pyodide 制約・SQLAlchemy/aiosqlite 非対応。Pages は Python を実行できない。
- **Workers は「アプリの代替」ではなく、エッジのルーティング層として使う。** Access JWT の転送、`/api/*` → 8000 / それ以外 → 3000 の振り分け、レート制限、セキュリティヘッダ、起動待ちを担当する。業務ロジックは置かない。
- **Pages は使わない。** 理由: (1) Python バックエンドを動かせない、(2) フロントだけ Pages に出すと別ホストになり Cookie/CORS/CSRF の同一オリジン前提が崩れる、(3) 本アプリの Next.js は動的ルートと rewrite を使うため静的 export がそのままでは成立しない、(4) 2026 年の Cloudflare は新規プロジェクトに **Workers + Static Assets / OpenNext** を推奨しており、Pages は既存サイト向けの維持的位置づけ。
- **将来フロントを分離する場合**は Pages ではなく **Workers + OpenNext**（同一ホスト名で `/api/*` を Container へ転送）を選ぶ。今回の構成では同一コンテナに同居させ、同一オリジンを保つ。

### 4.3 各製品のベストプラクティス

**Containers**
- 状態は必ず外部化する（DB は PostgreSQL、原本は R2）。ローカルディスクを正にしない。
- 単一インスタンス固定（`max_instances: 1`）。プロセス内タスクを持つ間は自動スケールさせない。
- ヘルスチェック（`/api/v1/health`）と起動待ち（最大 120 秒）。`setInactivityTimeout` を明示。
- イメージはピン留め（digest）し、ロールバック用に前バージョンを保持。`tini` でシグナルを正しく扱う。
- 秘密は Worker Secret から `container.start({ env })` で渡す。イメージに `.env` を焼かない。
- `enableInternet: true` が必要（PostgreSQL の TCP 5432）。TLS と最小権限で守る。HTTP/HTTPS は intercept で許可先を絞れるが、TCP は絞れないことを理解する。
- 静的アセットの配信に Containers を使わない（Worker/エッジに任せる）。
- コールドスタートを監視し、デモ前はウォームアップする。

**Workers**
- CPU とメモリを意識する（128 MB、Paid でも既定 30 秒）。重い処理・大きなバッファを持たない。ストリームを使う。
- ルーティング・認証ヘッダ転送・レート制限・キャッシュ・セキュリティヘッダに限定する。
- `compatibility_date` を固定し、`workers_dev: false`、カスタムドメインのみ。`observability` を有効化。
- 秘密は `wrangler secret`。`vars` に秘密を置かない。
- 状態は Durable Objects / KV / D1 / R2 に置き、アイソレートのグローバル変数に依存しない。
- バックグラウンドは `waitUntil`（最大 30 秒）か Queues。長時間処理は Container に渡す。
- 静的アセットは Workers Static Assets を使い、`_headers` / `_redirects` を活用する。

**Pages**
- 静的サイト・JAMstack・フロントのみに使う。Functions は Workers と同じ制約（CPU/メモリ/サイズ）。
- `_headers`（100 ルール、1 行 2,000 文字）と `_redirects`（2,100 件）を活用。25 MiB 超は R2。
- Git 連携・プレビュー・ロールバックを使う。Functions のバンドルサイズと CPU を監視する。
- Python・常駐プロセス・TCP・長時間処理には使わない。新規のフルスタックは Workers を第一候補にする。

---

## 5. Hyperdrive の検討結果（不採用）

### 5.1 Hyperdrive の概要

- 既存の **PostgreSQL / MySQL**（Neon、Supabase、AWS、GCP 等）を Workers から高速に扱うサービス。
- 仕組み: (1) Worker の近くで接続確立、(2) オリジン DB の近くで接続プール、(3) 読み取りクエリの結果キャッシュ。
- 使い方: Worker の binding `HYPERDRIVE` を作り、`env.HYPERDRIVE.connectionString` を `pg` / `postgres.js` / ORM に渡す。
- 制限: クエリ最大 60 秒、キャッシュ応答 50 MB など。

参照: [Hyperdrive 概要](https://developers.cloudflare.com/hyperdrive/) / [仕組み](https://developers.cloudflare.com/hyperdrive/concepts/how-hyperdrive-works/) / [クエリキャッシュ](https://developers.cloudflare.com/hyperdrive/concepts/query-caching/) / [制限](https://developers.cloudflare.com/hyperdrive/platform/limits/)

### 5.2 Containers での利用可否

- 公式ドキュメントは **Cloudflare Workers からの利用**を前提とし、Hyperdrive は **Worker バインディング**として提供される。
- **Cloudflare Containers からは利用できない**（Cloudflare Containers の issue #97「Hyperdrive doesn't work inside Cloudflare Containers」で、接続文字列を env で渡しても動かないことが報告されている）。接続文字列は Workers ランタイム内でのみ有効なエンドポイントであり、コンテナの TCP 接続先にはならない。
- したがって、本構成（FastAPI は Container、DB は Neon）では **Hyperdrive を直接使えない**。

参照: [Cloudflare Containers issue #97](https://github.com/cloudflare/containers/issues/97) / [Hyperdrive Python Workers（参考）](https://developers.cloudflare.com/hyperdrive/examples/python-workers/)

### 5.3 メリット評価

- **接続確立の短縮**: Hyperdrive は Worker の近くで接続を確立する。本アプリは Container 内で **asyncpg の永続プール**を保持するため、リクエストごとの接続確立コストはすでに小さい。
- **接続プール**: Container のプールで足りる。Neon の pooler（PgBouncer）を使う場合は `statement_cache_size=0` で対応。Hyperdrive のプールを重ねる必要はない。
- **クエリキャッシュ**: 読み取りの多い画面には理論上有効だが、本アプリは **提出直後の読み戻し（read-after-write）** が多く、Hyperdrive のキャッシュは書き込みで無効化されない。鮮度要件と衝突する。
- **アーキテクチャ整合**: Hyperdrive を使うには DB アクセスを Worker に移す必要がある。FastAPI のビジネスロジック（SQLAlchemy の単一トランザクション、監査連鎖、`RETURNING`）を Worker に移すのは全面移植であり、本計画の範囲外。

### 5.4 決定

- **Hyperdrive は採用しない。** Container 内の `asyncpg` プール + Neon（必要なら pooler）で運用する。
- 将来、バックエンドを **Python Workers + Hyperdrive** に移す場合に再検討する（ただし argon2-cffi / Pillow / SQLAlchemy の制約を解消できることが前提）。
- Worker に DB クエリを代理させる構成（Worker → Hyperdrive → Neon）は、データアクセスの分散と整合性の観点で**採用しない**。

---

## 6. 目標アーキテクチャ（Neon 固定）

```text
Browser
  │ HTTPS  https://expense.example.com
  ▼
Cloudflare Edge
  ├─ Access: メール + ワンタイム PIN、セッション 1 週間
  └─ Worker（カスタムドメインのみ / workers.dev 無効）
        ├─ /api/v1/*  → Container :8000（FastAPI）
        │                  ├─ Neon PostgreSQL（TLS, asyncpg pool）
        │                  ├─ R2（原本 Put/Get/Delete）
        │                  └─ 公開 LLM API（マスク済みのみ）
        └─ それ以外    → Container :3000（Next.js standalone）
```

| コンポーネント | 設定 |
| :--- | :--- |
| Container | 1 インスタンス、`standard-1`（0.5 vCPU / 4 GiB / 8 GB）、`enableInternet: true`、inactivity 30 分 |
| Worker | パス振り分け、起動待ち、Access JWT 転送、セキュリティヘッダ、レート制限 |
| Neon | Tokyo（`ap-northeast-1`）推奨、TLS、PITR、`app_rw` / `app_migrator` / `readonly` |
| R2 | 非公開バケット、`receipt_originals/<sha2>/<sha>.<ext>`、バージョニング |
| Access | OTP、アプリ/グローバル 1 週間、メール許可（ドメイン Allow + 明示リストの特例。§14.2 Q5）、`AUD` |
| LLM | 公開 OpenAI 互換 API、`LLM_MODE=real`、JSON Schema 対応 |

---

## 7. DB 設計（Neon PostgreSQL / D1 の扱い）

### 7.1 決定: Neon PostgreSQL

- Containers から直接 TCP 接続でき、SQLAlchemy/AsyncSession と単一トランザクション要件（設計書 §6.0(d)）をそのまま活かせる。
- Alembic・CHECK・部分一意インデックス・`UPDATE … RETURNING`・plpgsql トリガを再現できる。
- `pg_trgm`（GIN）で FTS5 の日本語 trigram 検索を置換できる。
- Neon の PITR・ブランチ・ロール分離を使える。

### 7.2 D1 を採用しない理由

1. Python コンテナから D1 バインディングを使えず、REST API 経由になる。SQLAlchemy の接続プール/トランザクションが成立しない。
2. 設計書 §6.0(d) の単一トランザクション（伝票・監査・LLM 呼出）を D1 の `batch()` で再現するには全書き込み経路の再設計が必要。
3. Alembic の DDL・CHECK・トリガ・部分インデックスを D1 用に別系統で維持することになり、二重管理になる。
4. 監査連鎖の `UPDATE audit_chain_state … RETURNING` と追記専用トリガの再現が難しい。
5. **D1 と PostgreSQL の二重持ちはしない**（監査と業務データの同一トランザクション性が壊れる）。

**D1 を使う場合のベストプラクティス（記録）**: Workers バインディング、`batch()`、対話型 Tx なし、`wrangler d1 migrations`、FTS5 は小文字 `fts5`、Time Travel/export、サイズ・書き込み・クエリ時間の上限確認。本アプリを D1 に移す場合は全面移植になる。

### 7.3 Neon のベストプラクティス

- **接続**: まず Neon の**直接エンドポイント** + `asyncpg` プール 5〜10。接続数が問題になる場合のみ pooler（PgBouncer transaction mode）を使い、`statement_cache_size=0`、`pool_pre_ping=True`、`pool_recycle=300`。
- **TLS**: `sslmode=verify-full`（Neon CA を同梱）。接続文字列は Secret。
- **ロール**: `app_rw`（DML）、`app_migrator`（DDL）、`readonly`（監査エクスポート）。`audit_logs` は `app_rw` から `UPDATE/DELETE` を剥奪（トリガと二重防御）。
- **タイムアウト**: `statement_timeout=10s`、`idle_in_transaction_session_timeout=30s`、`lock_timeout=5s`。
- **マイグレーション**: Alembic を正とし、PG では `pg_advisory_lock` で多重実行を防止。デプロイ前に一度だけ実行し、起動時は冪等確認。追加のみ。
- **検索**: `CREATE EXTENSION pg_trgm`、`chunk_text` に GIN（`gin_trgm_ops`）、`similarity()` でランク。FTS5 と同等の検索結果をテストで固定。
- **型**: JSON は JSONB（`JSON().with_variant(JSONB, "postgresql")`）。日時は現行の naive UTC を維持（`TIMESTAMPTZ` 化は監査ハッシュに影響するため別計画）。
- **制約**: CHECK・FK・部分一意。`pipeline_runs` のアクティブ実行一意に `postgresql_where` を追加。
- **監査**: 追記専用トリガ（plpgsql）+ 権限剥奪。7 年保存。件数増加時は月次パーティション + R2 アーカイブを追加計画。
- **バックアップ**: Neon PITR（有料プランの履歴）+ 日次 `pg_dump` → R2。四半期にリストア訓練。
- **監視**: `pg_stat_statements`、接続数、レイテンシ、ディスク、スロークエリ。5xx・接続枯渇・ディスク逼迫をアラート。
- **リージョン**: Neon は Tokyo。Cloudflare のコンテナ配置はリクエストに応じて選ばれるため、DB 往復のレイテンシを実測し、必要なら placement やインスタンス位置を調整する。

### 7.4 スキーマ変更（Alembic）

- `0010_cloudflare_deploy.py`（down_revision=`0009`）
  - `users.email`（`String(254)`、NULL 可、非 NULL に一意インデックス、lowercase）
  - `rag_retrievals.backend` の CHECK に `POSTGRES_TRGM` を追加（PG は DROP/ADD、SQLite は `batch_alter_table(recreate="always")`）
  - `sessions.expires_at`、`rag_retrievals(claim_id, pipeline_run_id)`、`audit_logs(claim_id, chain_seq)` のインデックス
- `0001`〜`0009` の両方言化
  - `0003_rag.py`: SQLite は FTS5 + 同期トリガ、PG は `CREATE EXTENSION pg_trgm` + GIN（`gin_trgm_ops`）
  - `0005_audit_chain.py`: SQLite トリガ、PG は plpgsql 関数 + `BEFORE UPDATE OR DELETE` トリガ
  - `0009_db_deep_defense.py`: 部分一意に `postgresql_where` を追加
  - `alembic/env.py`: dialect 分岐、SQLite `render_as_batch`、PG `compare_type=True`
- `alembic upgrade head` を空の SQLite / PG の両方で実行し、`alembic check` が差分 0 であることをテストで固定する。
- **既存 SQLite データの PG 移行は行わない**。本番は空の Neon に参照シード + アクセスユーザーを投入する。

---

## 8. 認証・セッション設計（Access OTP + アプリセッション方式）

### 8.1 Access 側

| 項目 | 値 |
| :--- | :--- |
| ログイン方法 | Zero Trust → Settings → Authentication → **One-time PIN を有効化** |
| アプリ | Self-hosted、`expense.example.com`、**Session Duration = 1 week** |
| ポリシー | Allow、対象メール（ドメイン or 明示リスト）、One-time PIN |
| グローバルセッション | **1 week** |
| セッション順序 | アプリトークン → ポリシー → グローバル。すべて 1 週間に揃える |
| JWT | `Cf-Access-Jwt-Assertion`。`aud` / `iss` / `exp` / `nbf` / `type=app` / `email` を検証 |
| JWKS | `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`（1 時間キャッシュ、未知 `kid` で再取得） |
| ログアウト | `https://<app-domain>/cdn-cgi/access/logout?returnTo=...` |
| AJAX | `X-Requested-With: XMLHttpRequest` で期限切れ時 401 を得る |

> **注意**: 168 時間の OTP セッションでログインが完了しない事例がコミュニティに報告されている（因果は未確定）。**ステージングで実測**し、再現したら Access ログを採取して利用者へ報告する。勝手に 24h へ落とさない。

### 8.2 アプリ側

1. ブラウザが Access を通過（OTP）。Access が `Cf-Access-Jwt-Assertion` を付与。
2. フロントは `GET /api/v1/auth/config` で `auth_mode=access` を知る。
3. セッションが無ければ `POST /api/v1/auth/access`。JWT を検証し、`users.email` でユーザーを引き、**§8.3 の方式（30 分無操作スライド / 12 時間絶対）のセッション**と CSRF を発行して Cookie を設定。
4. 以降はセッション Cookie + CSRF。`get_current_user` は access モードで**毎リクエスト JWT も検証**し、JWT の email とセッションユーザーの一致を確認。
5. `POST /auth/login` は access モードで 403 `AUTH_MODE_ACCESS`。ローカル開発は `AUTH_MODE=local`。

**API 変更**

| API | 変更 |
| :--- | :--- |
| `GET /api/v1/auth/config` | 新規。`auth_mode` / `session_ttl_hours` / `access_logout_url`（`no-store`） |
| `POST /api/v1/auth/access` | 新規。JWT → セッション + CSRF。`no-store`、レート制限 |
| `POST /api/v1/auth/login` | access モードでは 403 |
| `POST /api/v1/auth/logout` | アプリセッション失効。フロントは続けて Access logout へ |
| `GET /auth/me` / `csrf-token` | 不変 |

**ユーザー対応付け**
- `users.email`（`String(254)`、lowercase、NULL 可、非 NULL 一意）。
- 未登録・無効は **403 `ACCESS_USER_NOT_PROVISIONED`**（自動プロビジョニングしない。fail-closed）。
- 監査には `user_code` のみ。email はログ・監査・リポジトリに出さない。

### 8.3 アプリセッション方式（§14.2 Q7 改訂・案 A）

- セッション方式を設定値化：`SESSION_INACTIVITY_MINUTES`（30）/ `SESSION_ABSOLUTE_HOURS`（12）。いずれも `AUTH_MODE=access` のときのみ有効で、prod / ステージングの vars にのみ入れる。**dev / test の既定は現状（8 時間固定・スライドなし）のまま不変**とし、回帰（既存テスト）に干渉させない。
- **30 分の無操作はスライド**（アクティブなリクエストで期限を延ばす）が、**12 時間の絶対上限は超えて伸びない**。Cookie の `Max-Age` は動的（無操作時間ぶん。活動ごとに再設定）。属性は §8.5 のまま（`Secure` / `HttpOnly` / `SameSite=Strict`）。CSRF もアプリセッションの絶対時間に揃える。
- アプリセッションの切れでは**ユーザー操作は不要**：フロントが `Cf-Access-Jwt-Assertion` で自動 bootstrap（1 回のみ・C4）。PIN の再入力は Access アプリ/グローバル（1 週間）が切れるときだけ。
- 期限切れセッションの掃除を bootstrap 時に実行し、`expires_at` にインデックス。
- 片方だけ切れる不整合を作らない（Access は 1 週間固定、アプリ側は 30 分 / 12 時間）。設計書 §5.8（8 時間固定）との差分は C12 の v2.3 / ADR-19 で書き戻す。

### 8.4 ログアウト・失効

- アプリログアウトは CSRF 付き `/auth/logout` → `sessions.revoked_at`。**現在の `AppShell.logout` は CSRF ヘッダ未付与のため、`getCsrfToken()` を使って修正する。**
- 続けて Access logout URL へ遷移。`returnTo=/login`。
- 管理者のアプリセッション一括失効（`revoke_user_sessions`）と Access の per-user revoke を Runbook に記載。

### 8.5 セキュリティ要件

- JWT 署名（RS256）、`aud`、`iss`、`exp`、`nbf`、`type=app`、`email` 必須。クロックスキュー 60 秒。
- JWKS 取得失敗時はキャッシュ鍵で継続（最大 24 時間）。鍵なしは 503 `ACCESS_UNAVAILABLE`（fail-closed）。
- `workers_dev: false`、カスタムドメイン + Access のみ。コンテナは Worker バインディング経由のみ。
- `APP_ENV=prod` で `SESSION_SECRET_KEY` 必須。Cookie は `Secure` / `HttpOnly` / `SameSite=Strict`。
- CSP は Next.js の nonce 方式（`frontend/src/middleware.ts`）。`script-src 'self' 'nonce-…' 'strict-dynamic'`、`style-src 'self' 'unsafe-inline'`、`img-src 'self' data: blob:`、`connect-src 'self'`、`frame-ancestors 'none'`。nonce 不可時のみ `'unsafe-inline'` にフォールバックし理由を記録。
- Worker で HSTS、`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`。
- 本番は `/docs` / `/openapi.json` を無効化。`CORS_ORIGINS` は空。
- WAF: `POST /auth/access` 10/min/IP、`precheck` 30/min、`claims` 20/min。アプリ側の制限も維持。

---

## 9. 変更一覧（作業 ID）

### C0. この計画書の作成（今回のタスクで完了）

- `deploy/CLOUDFLARE_DEPLOY_PLAN.md` を作成する。
- コード変更・依存追加・デプロイ・テスト・他ドキュメント更新は行わない。

### C1. 実装準備とドキュメント骨子（✅ 完了 2026-12-07）

- **§14 の質問**を利用者へ確認し、回答を §14.2 に記録する。**→ 実施済（回答 §14.2 記録・W4 承認 2026-12-07）**
- W3 で実装方針を提示し、W4 の承認を得る。**→ 実施済（C2〜C4 方針は §14.3 と §9 のとおり。設計書のセッション記述は Q7 改訂に合わせ C12 で更新する）**
- `implementation_plan.md` の v2.3 章立て（§2.1 / §2.3 ADR-19 / §2.4 / §4.18 / §5.8 / §6.0 / §7.9 / §8 / §12）をメモする。**→ §14.3 に記録済（設計書本文は C12 まで変更しない）**
- `README.md` のデプロイ節の骨子、`work_log.md` の追記枠を作る（実装は C12）。**→ 実施済（README デプロイ節を追加、work_log 追記）**
- **受入**: 回答が揃い、W4 の承認が記録されている。コード変更がない。→ **充足（2026-12-07。コード・設定・業務ロジック・設計書は無変更）**

### C2. 認証基盤（Access JWT / email / bootstrap）（✅ 完了 2026-12-08）

| ファイル | 変更 |
| :--- | :--- |
| `backend/app/config.py` | `AUTH_MODE`、`SESSION_INACTIVITY_MINUTES` / `SESSION_ABSOLUTE_HOURS`（§14.2 Q7 改訂。dev/test の既定は現状 8h のまま）、`ACCESS_TEAM_DOMAIN` / `ACCESS_AUD` / `ACCESS_APP_ORIGIN`、prod 検証 |
| `backend/app/constants.py` | JWT ヘッダ名、JWKS パス、Access エラーコード、`RagBackend.POSTGRES_TRGM` |
| `backend/app/security/access_jwt.py`（新規） | JWKS 取得/キャッシュ、RS256 検証、`AccessIdentity`、エラー型 |
| `backend/app/security/deps.py` | access モードで JWT を毎回検証し、セッション email と照合 |
| `backend/app/api/v1/auth.py` | `/auth/config`、`/auth/access` 追加。`/auth/login` を access モードで 403 |
| `backend/app/schemas/auth.py` | `AuthConfigResponse` 追加（既存応答は不変） |
| `backend/app/db/models.py` | `User.email`、`pipeline_runs` の `postgresql_where`（trigram index は §7.4 の C5 側。ここには作らない） |
| `backend/app/db/seed.py` | email/role の投入（`ACCESS_USERS_FILE`、Git 管理外）。access モードでは未使用ハッシュで作成 |

- **受入**: JWT 単体テスト（正常/期限切れ/aud・iss 不一致/type 不一致/email 欠落/未知 kid）と API テスト（bootstrap 200/401/403）が通る。未登録 email は 403、local モードは従来どおり。 → **充足（2026-12-08：単体 19 + API 11 + 全 830 パース。alembic 0010 適用・check 差分ゼロ含む。work_log「t22-c2-続行」参照）**
- **依存**: C1。

### C3. アプリセッション方式（30 分 / 12 時間）/ CSRF / ログアウト

- `session_store.py` / `csrf.py` / `auth.py` の TTL を設定値化（§8.3 改訂どおり、無操作 30 分スライド / 絶対 12 時間。access モードのみ。dev/test の既定は現状 8h のまま）。
- Cookie `Max-Age` は動的（無操作時間ぶん・活動ごとにリセット）、`expires_at` インデックス、期限切れ掃除。
- `AppShell.logout` に CSRF を付与し、Access logout へ遷移。
- **受入**: セッション方式の設定テスト（スライドする／絶対上限 12h を超えない／Cookie 属性）、CSRF、logout、`/auth/config` のテストが通る。
  - 追加契約（2026-12-09 受領。C3 範囲）: `/auth/config` に `session_ttl_hours` / `access_logout_url` を追記（F3。既存キー `auth_mode` / `access_team_domain` は不変）、`SESSION_*` の上書きは access モードのときだけ有効（§8.3 原文どおり=F7）。
- → **充足（2026-12-09：セッション方式の設定テスト unit 10 + API 5、CSRF・logout・`/auth/config` 含む全スイート 851 パス（既存 836 + 新規 15・回帰なし）。ruff は既存 E501 6 件のみ（新規 0・報告のみ方針）、mypy Success、frontend は typecheck/lint とも exit 0。Alembic は新リビジョン不作成のため該当なし。E2E・両モードログイン実受入・`npm run build` は C4/C10 として未実施）。GLM 外部レビュー（読み取り専用・`preview/GLM-5.3-Flash`）は verdict=pass（受入をコードとテストの両面で充足）。findings medium 1・low 4 を全件クロスチェックして work_log 2026-12-09「GLM レビュー受領記録」に記録（C3-F1=logout の 403 再試行欠落は**利用者判断「C4 へ織り込む」を 2026-12-09 に受領し、下記 C4 の AppShell 行へ吸収**。F2〜F5 は low・非ブロッキングとして記録のみ）**
- **依存**: C2。

### C4. フロントエンド

| ファイル | 変更 |
| :--- | :--- |
| `frontend/src/lib/api.ts` | `X-Requested-With`、401 時の bootstrap 1 回再試行、403 の `/forbidden` 誘導 |
| `frontend/src/components/LoginForm.tsx` | `auth_mode` 分岐。access は OTP 済み前提の続行画面 |
| `frontend/src/components/AppShell.tsx` | 401 時の bootstrap、CSRF 付き logout、Access logout（受領済み C3-F1 を内包: 403 `CSRF_TOKEN_INVALID` 時のトークン再取得→1 回再試行を logout にも実装。`/audit` ページの CSRF 直接取得を api.ts 共通経路へ寄せる） |
| `frontend/src/app/forbidden/page.tsx` | 未登録メールの文言 |
| `frontend/src/middleware.ts`（新規） | nonce CSP |
| `frontend/next.config.mjs` | `output: "standalone"`。開発 rewrite は維持 |
| `frontend/src/lib/types.ts` | `AuthConfig` 型 |

- **受入**: `lint` / `tsc --noEmit` / `build` が通り、access/local の両モードでログイン導線が破綻しない。CSP のコンソール違反 0。
- **依存**: C2、C3。
- → **充足（2026-12-10: lint exit 0 / tsc --noEmit exit 0 / build 成功。実機プローブ（prod ビルドでの使い捨て spec・C10 には数えない）は local 3 件（CSP ヘッダ＋コンソール違反 0、ログイン→ダッシュボード→ログアウト→再ログイン、`X-Requested-With` 実測、`/forbidden` 文言）と access 続行画面 1 件がすべて pass。backend は無変更と判断（契約は C2/C3 で充足、`/auth/config`・`/auth/access`・logout の require_csrf・CSRF 定数を実測確認）。types.ts の `AuthConfig` は先行コミット `f3dd66b`（C3）で充足済みのため差外。実 Cloudflare Access（OTP・JWT）付きの受入は C9/C10。**申し送り 2 点**: ①standalone サーバーのプロキシ先（rewrite 先）はビルド時焼き込みでランタイム env を参照しない（実測ログあり。本番は Worker が `/api/v1` を直送する設計のため Next 側 rewrite は使わない。C8 対応）。②`next start` は `output: "standalone"` と併用時に警告（ページ配信自体は動作）。GLM 外部レビュー（読み取り専用・`preview/GLM-5.3-Flash`）は verdict=pass（再試行境界・CSP 完全一致・Edge 互換・CSRF 同時実行の整合など 8 観点を実コード＋行番号で判定）。findings medium 1・low 6 を全件クロスチェックして work_log 2026-12-10「GLM レビュー受領記録」に記録し、**利用者の判断（2026-12-10 W4 ゲート）により C4-F1（medium・オープンリダイレクト）は 1 行修正して本コミットへ同梱、C4-F4/F5（コメント不整合）は訂正同梱、F2/F3/F6/F7 は記録のみ。判断後の再検証（lint/tsc/build・プローブ 4 件）も再実行してすべて pass**。

### C5. PostgreSQL 対応

- `db/session.py`: SQLite/PG 分岐。PG は `asyncpg` プール、`statement_cache_size=0`（pooler 時）、PRAGMA なし。
- `db/migrate.py`: `+asyncpg` → `+psycopg` の同期 URL、PG の advisory lock、FTS スキップは SQLite のみ。
- `db/fts.py`: SQLite FTS5 / PG `pg_trgm` のディスパッチ。スコアは「大きいほど良い」に正規化。
- `services/stage3_rag.py`: スコア意味変更、`POSTGRES_TRGM`。
- Alembic `0001`〜`0009` の両方言化（§7.4）。
- `requirements.txt`: `asyncpg`、`psycopg[binary]`、`boto3`、`PyJWT[crypto]`、`email-validator`。
- **受入**: SQLite 全テスト + `pytest -m postgres` + `alembic check` 差分 0。
- **依存**: C2。

### C6. R2 原本ストレージ

- `services/storage.py`（新規）: `LocalReceiptStorage` / `R2ReceiptStorage`（boto3 + `asyncio.to_thread`）。
- `api/v1/receipts.py`: 保存/取得/削除を storage 経由へ。`/content` は R2 ストリーム + Range（206）。
- キー `receipt_originals/<sha2>/<sha>.<ext>`、`storage_path` の互換解決、6 MB 上限、MIME 検証。
- バケットは非公開、バージョニング、バケット限定 API トークン。
- **受入**: fake S3 / ステージング R2 で upload/get/Range/delete/404 が通る。
- **依存**: C5（DB の `storage_path` と整合）。

### C7. パイプライン孤児回収

- `services/pipeline.py`: 起動時に `QUEUED` / `RUNNING` を `FAILED`、伝票を `NEEDS_REVIEW_RED`、監査イベントを記録。
- `main.py`: SQLite 能力確認は SQLite のみ。起動時マイグレーション → 孤児回収。prod で docs 無効。
- **受入**: 実行中再起動を模したテストで、孤児 run が `FAILED`、伝票が `NEEDS_REVIEW_RED` になる。
- **依存**: C5。

### C8. コンテナ / Worker

- `Dockerfile`（multi-stage、Node 20 → Python 3.11 slim、`tini`、非 root、`EXPOSE 3000 8000`）。
- `deploy/start.sh`: uvicorn 8000 + Next 3000。どちらか終了でコンテナ終了。
- `deploy/worker.ts`: 単一 Container DO、`getByName("app")`、起動待ち（最大 120 秒）、`/api/*` → 8000 / 他 → 3000、ヘッダ転送、503 + `Retry-After`。
- `wrangler.jsonc`: `containers`（`max_instances: 1`、`standard-1`）、`durable_objects`、`exports`、`routes`（custom domain）、`workers_dev: false`、`observability`。
- 秘密は Worker Secret → `container.start({ env })`。`SESSION_SECRET_KEY`、`DATABASE_URL`、`OPENAI_API_KEY`、R2 キー、Access 設定。
- `scripts/migrate-pg.ps1` / `scripts/smoke.ps1`、`docker-compose.dev.yml`、`deploy/README.md`。
- **受入**: `docker build` 成功、コンテナ起動、`/api/v1/health` 200、`wrangler dev` で画面/API が通る。
- **依存**: C4、C5、C6、C7。

### C9. Cloudflare 設定

1. ドメインを Cloudflare に追加、TLS 1.2+、Always Use HTTPS、HSTS。
2. Zero Trust で One-time PIN を有効化。
3. Access アプリ `expense.example.com`、Session Duration **1 week**、Allow ポリシー、`AUD` 取得。
4. Global session **1 week**。
5. Worker をカスタムドメインにデプロイ（`workers_dev: false`）。
6. R2 バケット + バケット限定トークン。
7. Neon（Tokyo）+ `pg_trgm` + ロール。
8. Worker Secrets 登録（値は記録しない）。
9. WAF レート制限、Bot Fight、Managed Rules、Access ログ確認。
10. 監視用 Access サービスドメイン（`/api/v1/health`）。
11. ステージング（別 Access/Neon ブランチ/R2）を用意。
- **受入**: ステージングで OTP ログイン、Access アプリ/グローバル 1 週間 + アプリセッション 30 分 / 12 時間（§8.3）、`/auth/me`、主要操作が通る。
- **依存**: C8。

### C10. テスト / ステージング

- Unit: `test_access_jwt.py`、`test_session_ttl.py`、`test_storage.py`。
- API: `test_auth_access_api.py`、`test_receipts_r2_api.py`、`test_orphan_reconciliation.py`、既存 788 件の回帰。
- PG: `pytest -m postgres`（`upgrade head`、`alembic check`、監査トリガ、部分一意、trigram、`RETURNING`、JSONB、シード冪等）。
- Container: `docker build`、起動、health、再起動後のデータ保持。
- E2E: ローカルは `AUTH_MODE=local` で既存 5 本。Access はステージングの手動チェックリスト（OTP → 1 週間 Cookie + アプリ 30 分 / 12 時間 → bootstrap → 主要操作 → logout）。
- セキュリティ: 偽造/欠落 JWT 401、aud 不一致 401、未登録 403、CSRF 403、Cookie 属性、HSTS/CSP、`workers_dev` 404、直接オリジン不可。
- 性能: precheck p95 < 300ms、submit 受付 < 200ms、一覧 < 800ms（Cloudflare 経由で実測。不足ならインデックス追加）。
- **受入**: §12 の DoD を満たす。
- **依存**: C9。

### C11. 本番カットオーバー / 運用

- デプロイ前に `pg_dump`、R2 バージョニング確認。
- マイグレーション → 参照シード + アクセスユーザー（本番は demo30 なし）。
- Worker/Container デプロイ、スモーク、Access OTP、1 週間 Cookie + アプリ 30 分 / 12 時間、主要操作。
- 監視（Workers/Container/Access/Neon/R2/LLM）、アラート、バックアップ、リストア訓練。
- ロールバック: 前バージョンの Worker/Container を再デプロイ。DB は forward-only。
- **受入**: 本番で DoD を満たし、バックアップ/リストア手順が文書化されている。
- **依存**: C10。

### C12. ドキュメント

- `implementation_plan.md` **v2.3**: §2.1（スタック）、§2.3 **ADR-19**（Containers + Neon + R2 + Access、Workers はルーティング、Pages 不採用、D1 不採用、Hyperdrive 不採用、セッション方式は Q7 案 A）、§2.4 運用、§4.18 両方言、§5.8 Access + アプリセッション方式（30 分 / 12 時間）、§6.0 新 API、§7.9 ログイン、§8 テスト、§12 U-10。
- `README.md` デプロイ節、`work_log.md` 追記、`.agents/06-tech-stack.md` / `AGENTS.md` のスタック記述を同期。
- 本書の進捗チェックリストを更新。
- **受入**: 設計書・README・work_log が実装と一致し、秘密値が含まれない。
- **依存**: C11。

---

## 10. Cloudflare 設定手順（詳細）

> **C9 前提チェック（着手前に利用者確認が必要）**: ① Workers Paid / Zero Trust の準備状況（§14.2 Q2「不明」）。② ~~`sabanomisoniteishoku.f5.si` の Cloudflare 追加可否・サブドメインの可用性~~ は**2026-12-07 の DNS 実測と利用者確認で完了**（NS が Cloudflare に委任済み＝ゾーン追加済・プロキシ稼働、`expense` / `expense-staging` はレコードなし＝利用可能、**ゾーンは利用者本人の Cloudflare アカウントにあることを利用者が確認**）。サブドメインの追加自体は Cloudflare の DNS レコード追加で行える（f5.si 側の追加手続きは不要）。使えない場合の切り替え手順: 別ホスト名への変更は設定値のみでコード変更なし。

1. **ゾーン**: 対象ドメイン（§14.2 Q1 参照）を Cloudflare に追加。TLS 1.2+、Always Use HTTPS、HSTS。
2. **Zero Trust**: チームドメインを確認。Authentication → Login methods → **One-time PIN** を有効化。
3. **Access アプリ**: Self-hosted、`expense.example.com`。Session Duration = **1 week**。Allow ポリシー（メールドメイン or 明示リスト）。`AUD` タグを控える。
4. **Global session**: **1 week**。
5. **Worker**: カスタムドメインにデプロイ。`workers_dev: false`。Access は同じホスト名を保護。
6. **R2**: バケット `expense-receipts`（非公開、バージョニング）。バケット限定の Object Read & Write トークン。
7. **Neon**: プロジェクト（Tokyo）、DB、`app_rw` / `app_migrator` / `readonly`、`pg_trgm`。TLS 接続文字列。
8. **Secrets**: `SESSION_SECRET_KEY`、`DATABASE_URL`、`OPENAI_API_KEY`、`R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY`、`ACCESS_AUD`、`ACCESS_TEAM_DOMAIN`。
9. **WAF**: `POST /auth/access` 10/min/IP、`precheck` 30/min、`claims` 20/min。Bot Fight、Managed Rules。
10. **監視**: `/api/v1/health` を Access サービスドメインで監視。Workers/Container/Access のログ。
11. **ステージング**: 別ホスト名・別 Access アプリ・別 Neon ブランチ・別 R2 バケット。

---

## 11. データ移行（SQLite → Neon）

1. Neon プロジェクト、DB/ロール、`pg_trgm`、TLS 接続文字列。
2. `DATABASE_URL=postgresql+asyncpg://...` で `alembic upgrade head`。
3. `alembic check` 差分 0、`pg_trgm` / GIN / トリガ / 部分一意を確認。
4. 参照シード → ユーザー（email）→ knowledge の順で投入。
5. `pytest -m postgres` でトリガ・部分一意・trigram・`RETURNING`・JSONB を検証。
6. ステージングで DEMO-30 を投入し KPI 一致を確認（本番は demo30 なし）。
7. 本番前に `pg_dump`、リストア手順を確認。

**既存 SQLite データの移行は行わない**（本番は空の Neon にシード）。ロールバックは前バージョンのコンテナ/Worker + Neon のブランチ/スナップショット。

---

## 12. テスト計画と DoD

### 12.1 実行コマンド（例）

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -q tests\unit tests\api
.\.venv\Scripts\python.exe -m pytest -q -m postgres
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m mypy app
cd ..\frontend
npm.cmd run lint
npx.cmd tsc --noEmit
npm.cmd run build
cd ..
npx wrangler deploy --dry-run
```

### 12.2 DoD

- [ ] Access OTP でログインでき、パスワード入力なしで `/auth/me` が返る。
- [ ] Access アプリ/グローバルセッションは 1 週間維持。**アプリセッションは 30 分無操作（スライド）/ 12 時間絶対**の設定テストが通る。PIN 再入力は 1 週間に 1 回まで。
- [ ] 未登録メール 403、JWT 欠落/偽造 401、CSRF なし書き込み 403。
- [ ] 伝票作成→原本→precheck→提出→自動承認/要確認→レビュー→監査 KPI/verify が通る。
- [ ] 再起動後も伝票・監査ログ・原本が残り、監査 verify が valid。
- [ ] 実行中再起動で孤児 run が `FAILED` + 伝票 `NEEDS_REVIEW_RED`。
- [ ] SQLite 全テスト + PG テスト + lint/型/build が通る。
- [ ] CSP 違反がブラウザコンソールに出ない。HSTS が付く。
- [ ] バックアップ（Neon PITR + 日次ダンプ）とリストア手順が文書化されている。

---

## 13. 運用・コスト・リスク

### 13.1 運用

- バックアップ: Neon PITR、日次 `pg_dump` → R2、四半期リストア訓練。R2 バージョニング。
- 監視: Workers Logs / Container Logs / Access ログ、5xx、Neon 接続数・レイテンシ、R2 エラー、LLM 失敗率。
- 秘密ローテーション: `SESSION_SECRET_KEY` は全セッション失効を伴うため計画的に。DB/R2/LLM キーは Worker Secret 更新 + コンテナ再起動。
- 監査保存: 7 年。件数増加時は月次パーティション + R2 アーカイブを追加計画。
- インシデント: Access 障害時は fail-closed（503）。Neon 障害時は 503。R2 障害時はアップロード停止・判定継続。
- セッション失効: アプリの `revoke_user_sessions` と Access の per-user revoke を Runbook に記載。

### 13.2 概算コスト（月額・従量）

| 項目 | 目安 |
| :--- | :--- |
| Workers Paid | $5 |
| Containers `standard-1`（24/7、CPU 使用率次第） | 約 $10〜35 |
| Neon | 無料枠〜約 $19（PITR は有料プラン） |
| R2 | 保存量に応じて数ドル（10 GB 無料枠） |
| Access | 50 ユーザーまで無料枠 |
| LLM | 1 伝票あたり数円未満（モデル・トークン次第） |
| 合計 | **約 $20〜60/月 + LLM**（要実測） |

### 13.3 リスクと対策

| リスク | 対策 |
| :--- | :--- |
| Containers は beta | 単一インスタンスで小さく開始、ロールバック可能に。Tunnel 版を非常用に文書化 |
| ディスクがエフェメラル | DB は Neon、原本は R2。ローカル SQLite は開発専用 |
| コールドスタート | inactivity 30 分、起動待ち 120 秒、デモ前ウォームアップ |
| プロセス内タスク | 単一インスタンス + 孤児回収 + reprocess |
| PG 移行の複雑さ | 両方言テスト、FTS5/trigram の結果比較、KPI 再検証 |
| Hyperdrive 不採用の判断 | Containers 非対応（issue #97）。Neon の直接/pooler 接続で運用。将来 Workers 化時に再検討 |
| OTP 1 週間セッションの不具合報告 | ステージング実測、Access ログ採取、必要なら承認のうえ短縮（アプリ側 30 分/12 時間は独立して維持可） |
| 公開 LLM | マスキング済みのみ送信、JSON Schema 対応、タイムアウト/リトライ、費用上限 |
| 広い egress | TLS、最小権限 DB/R2 トークン、秘密の限定、監査 |
| CSP と hydration | nonce 実装、Playwright でコンソール違反 0。不可時は記録のうえ `'unsafe-inline'` |
| アプリセッション盗難 | 無操作 30 分スライドが盗難抑止。Access per-user revoke、アプリ失効、監査。追加の短期化は必要時のみ |
| `workers.dev` 残存 | `workers_dev: false`、デプロイ後 404 を確認 |
| Neon 接続枯渇 | プール 5〜10、pooler 時 `statement_cache_size=0`、`statement_timeout`、監視 |

---

## 14. 作業開始時の確認（必須）

### 14.1 ルール

- C2 以降を開始する前に、以下の質問を `ask_user_question` で確認する。`options` は**配列**で渡す（`.agents/skills/ask-user-question/SKILL.md`）。
- 1 回の呼び出しは 1〜4 問。回答が揃うまで実装しない。
- **秘密値（接続文字列・API キー・セッション鍵・実メール）はチャットに貼らせない。** 置き場所（`backend/.env`、Worker Secret、Git 管理外ファイル）だけ確認する。
- 回答は §14.2 に追記し、W4 の承認を得る。
- 回答がスキップされた場合は、既定値で進めず、再度確認するか停止する。

### 14.2 質問と回答欄

| # | 質問 | 選択肢の例 | 回答 |
| :--- | :--- | :--- | :--- |
| Q1 | 本番とステージングのホスト名は？ | 例 `expense.example.com` / `expense-staging.example.com`、自分で指定 | **実ドメイン使用**（利用者指定）: 本番 `expense.sabanomisoniteishoku.f5.si`（サブドメイン `expense` を暫定使用）。**ステージングは `expense-staging.sabanomisoniteishoku.f5.si` を提案（未確定・変更可）**。サブドメインの可用性と、`f5.si`（動的 DNS サービス）を Cloudflare に追加できるか（NS 委任 or CNAME 設定）は **C9 での確認事項**。ホスト名は設定値（wrangler `routes` / Access アプリ / `ACCESS_APP_ORIGIN`）にのみ焼き、コードに焼かないため後から変更可能。**（2026-12-07 追加実測: `Resolve-DnsName` による確認で、親ドメインの NS は `*.ns.cloudflare.com` に委任済み＝ Cloudflare ゾーンとして追加済み・A はプロキシ IP、`expense` / `expense-staging` は A/NS レコードなし＝使用されていない＝利用可能。残る確認は「そのゾーンが自分の Cloudflare アカウントにあること」＝ダッシュボードで確認。実測記録は work_log t21-c1 追記）** |
| Q2 | Cloudflare の準備状況は？ | Workers Paid と Zero Trust が準備済み / これから / 不明 | **不明**。→ C9 着手前にコンソールの準備状況を確認する（work_log に未確認事項として記録）。C2〜C8 のコード実装は Cloudflare コンソール不要で進められる |
| Q3 | Neon の接続方式は？ | 直接エンドポイント（推奨） / pooler / 自分で指定 | **直接エンドポイント + asyncpg プール 5〜10**（§7.3 のまま）。接続数が問題化してから pooler 検討（そのとき `statement_cache_size=0`） |
| Q4 | R2 バケット名とトークンの置き場所は？ | 例 `expense-receipts`、Worker Secret | **計画どおり**：バケット `expense-receipts`（非公開・バージョニング）/ `R2_ACCESS_KEY_ID`・`R2_SECRET_ACCESS_KEY` は Worker Secret（値は記録しない）。ステージング用に別名バケットを追加 |
| Q5 | Access の許可メールは？ | ドメイン一括 / 明示リスト / 両方 | **両方**（原則ドメイン許可の Allow ポリシー + 特例のみ明示リストを追加）。C9 で設定。アプリ側の未登録メール 403（fail-closed）は不変 |
| Q6 | LLM のモデルは？ | `gpt-4o-mini` 等（JSON Schema 対応） / 自分で指定 / 未定 | **指定**（`gemini-3.8-flash`）。OpenAI 互換エンドポイントを `LLM_BASE_URL`（Worker vars）に設定。JSON Schema（structured output）は同期呼び出しで対応確認済※。Batch API ではスキーマが無視される事例あり（本アプリは同期のみで影響なし）。C10 で実測検証 |
| Q7 | 7 日セッションの扱いは？ | 全員 7 日 / 申請者 7 日・経理/管理者 24h / 24h | **案 A（改訂）**: Access アプリ/グローバルセッションは 1 週間を維持 + **アプリセッションのみ 30 分無操作（スライド）/ 12 時間絶対**。§1.2 成功条件 2 の文言をこれに改訂する（C1）。設計書 §5.8（現状は 8h 固定・スライドなし）への反映は C12 の v2.3 で行う |
| Q8 | 概算コスト（$20〜60/月 + LLM）を承認するか？ | 承認 / 詳細が欲しい / 未承認 | **詳細が欲しい** → C1 最終報告（W3）に内訳の根拠を提示。承認可否は W4 ゲートで判断する |
| Q9 | demo30 の投入は？ | ステージングのみ（推奨） / 本番にも / 不要 | **ステージングのみ**（§11 のまま。本番 Neon は空 + 参照シード + アクセスユーザーのみ） |
| Q10 | 既存 SQLite データの移行は？ | しない（推奨） / する | **移行しない**（§11 のまま。既存 SQLite はローカル開発専用） |

> Q6 の注記（検証根拠）: Gemini 系の structured output は JSON Schema サブセットに対応（[公式ドキュメント](https://ai.google.dev/gemini-api/docs/generate-content/structured-output) / [OpenAI 互換層の利用状況](https://discuss.ai.google.dev/t/gemini-3-8-flash-ignores-responsejsonschema-in-batch-api-inline-requests-same-request-is-schema-valid-synchronously/201536)。同期リクエストではスキーマ準拠が確認できている）。出力は従来どおり Pydantic で再検証する（AGENTS.md ルール 7）。モデル側の都合で切り替える場合も `LLM_MODEL` 設定値の差し替えで対応できる。

**秘密値の置き場所（回答不要・確認のみ）**
- `DATABASE_URL`: `backend/.env`（ローカル） / Worker Secret（本番）
- `SESSION_SECRET_KEY`: Worker Secret（本番）
- `OPENAI_API_KEY`: Worker Secret
- `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY`: Worker Secret
- `ACCESS_AUD` / `ACCESS_TEAM_DOMAIN`: Worker `vars` または Secret
- 実メール: `backend/access_users.local.json`（Git 管理外）

### 14.3 確定記録と実装方針（C1・2026-12-07）

- §14.2 の回答は**利用者の承認（W4 承認・2026-12-07）をもって確定**。本書は v1.1 として §1.1 / §1.2 / §1.3 / §2 / §6 表 / §8.2 / §8.3 / §9（C2・C3）/ §10 前提 / §12.2 / §13.3 / §15 / 付録 A を回答どおりに改訂した。
- 上記の改訂は**実装方針の確定**を伴う（アプリセッション 30 分無操作スライド / 12 時間絶対、dev・test 既定は現状 8h のまま、C2〜C4 の実装は回答済み設定値に従う）。設計書 `implementation_plan.md` 本文は**C12 まで触らない**。

**`implementation_plan.md` v2.3 の章立てメモ（C12 で反映する対象）**:

| 対象章 | 反映内容 |
| :--- | :--- |
| §2.1 | デプロイ構成の行追加（Cloudflare Containers / Neon PostgreSQL / R2 / Access OTP。Worker はルーティングのみ。Pages・D1・Hyperdrive は不採用） |
| §2.3 | **ADR-19**（論点: Cloudflare デプロイ / 決定: Containers + Neon + R2 + Access + Worker ルーティングのみ、D1・Hyperdrive・Pages 不採用、セッション方式は Q7 案 A / 却下案と理由: 本書 §4・§5 に該当 / 影響章: 各章） |
| §2.4 | 本番運用の手順（Cloudflare 側。ローカル運用は不変と明記） |
| §4.18 | 両方言 Alembic（`0001`〜`0010`、`pg_trgm`、advisory lock、plpgsql トリガ） |
| §5.8 | 認証の拡張（Access JWT 検証・ユーザー対応付け）とアプリセッション方式（無操作 30 分スライド / 絶対 12 時間。**local モードのみ既定 8h 固定は不変**） |
| §6.0 | API 一覧へ `GET /auth/config`・`POST /auth/access`、エラーコード `AUTH_MODE_ACCESS` / `ACCESS_USER_NOT_PROVISIONED` / `ACCESS_UNAVAILABLE` を追記 |
| §7.9 | `/login` の access モード分岐（OTP 済み前提の続行画面）と `/forbidden` の誘導 |
| §8 | テストマトリクス追加（Access JWT / セッション方式 / `-m postgres` / R2）。既存 A 群は不変 |
| §12 | U-10 として起票 → 決定済み内容を本文へ書き戻し（本書 §14.2 の回答が正） |

---

## 15. 作業順序と見積り

| 順序 | 作業 ID | 内容 | 目安 |
| :--- | :--- | :--- | :--- |
| 0 | C0 | 本書の作成（完了） | 0.5 日 |
| 1 | C1 | §14 の質問・回答確定、W4 承認、ドキュメント骨子（**完了 2026-12-07**） | 0.5 日 |
| 2 | C2〜C4 | Access JWT / email / bootstrap / セッション方式（30 分 / 12 時間）/ フロント | 4〜5 日 |
| 3 | C5 | Neon PostgreSQL 両方言 | 5〜7 日 |
| 4 | C6 | R2 storage | 2〜3 日 |
| 5 | C7〜C8 | 孤児回収 + コンテナ/Worker | 4〜6 日 |
| 6 | C9〜C10 | Cloudflare 設定 + ステージング検証 | 3〜4 日 |
| 7 | C11〜C12 | 本番カットオーバー + ドキュメント | 2〜3 日 |
| — | — | **合計（1 名）** | **約 3〜4 週間**（バッファ含む） |

---

## 16. 実装時の注意（既存コードとの整合）

- `frontend/src/components/AppShell.tsx` のログアウトは CSRF ヘッダ未付与。`getCsrfToken()` を使う。
- `backend/app/services/llm_client.py` は `httpx.AsyncClient` の `trust_env` を明示し、コンテナ内のプロキシ環境変数で公開 LLM に到達できない事故を防ぐ。
- `backend/app/services/pipeline.py` の `_RUNNING_TASKS` はプロセス内保持。単一インスタンス固定を Worker 設定と Runbook に明記。
- `backend/app/api/v1/receipts.py` の `FileResponse` を R2 ストリームへ置換する際、`Range` と `Content-Length` を落とさない。
- `backend/app/db/models.py` の `PipelineRun` 部分一意は `sqlite_where` のみ。`postgresql_where` を追加。
- `backend/app/db/migrate.py` の `_sync_url` は `+aiosqlite` のみ。PG の `+asyncpg` → `+psycopg` を追加。
- `backend/tests/conftest.py` は SQLite 前提。`AUTH_MODE=local` を明示し、PG テストは別 conftest/マーカーで分離。
- `backend/tests/` と `e2e/` は Git 管理外。計画ファイルにはテストの存在と実行コマンドを書くが、秘密値は書かない。

---

## 17. 参照

- [Cloudflare Containers 概要](https://developers.cloudflare.com/containers/)
- [Containers の料金](https://developers.cloudflare.com/containers/platform/pricing/)
- [Containers FAQ（エフェメラルディスク）](https://developers.cloudflare.com/containers/faq/)
- [Workers の制限](https://developers.cloudflare.com/workers/platform/limits/)
- [Pages の制限](https://developers.cloudflare.com/pages/platform/limits/)
- [Pages から Workers への移行](https://developers.cloudflare.com/workers/static-assets/migration-guides/migrate-from-pages/)
- [OpenNext（Next.js on Workers）](https://opennext.js.org/cloudflare)
- [Hyperdrive 概要](https://developers.cloudflare.com/hyperdrive/)
- [Hyperdrive の仕組み](https://developers.cloudflare.com/hyperdrive/concepts/how-hyperdrive-works/)
- [Hyperdrive の制限](https://developers.cloudflare.com/hyperdrive/platform/limits/)
- [Cloudflare Containers issue #97（Hyperdrive は Containers で動かない）](https://github.com/cloudflare/containers/issues/97)
- [Access セッション管理](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/)
- [Access One-time PIN](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/)
- [Access アプリケーショントークン（JWT）](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/application-token/)
- [Neon ドキュメント](https://neon.tech/docs)
- [D1 SQL ステートメント（FTS5 対応）](https://developers.cloudflare.com/d1/sql-api/sql-statements/)

---

## 18. 進捗チェックリスト

- [x] **C0**: 本書 `deploy/CLOUDFLARE_DEPLOY_PLAN.md` を作成（2026-12-07）
- [x] **C1**: §14 の質問・回答確定、W4 承認、ドキュメント骨子（2026-12-07 実施。回答は §14.2、方針と v2.3 章立てメモは §14.3、README デプロイ節と work_log 追記済み）
- [x] **C2**: Access JWT / email / bootstrap（2026-12-08 実施。受入充足は §9 C2 の記録と work_log「t22-c2-続行」。C3 以降には未着手）
- [x] **C3**: アプリセッション方式（無操作 30 分 / 絶対 12 時間）/ CSRF / ログアウト（2026-12-09 実施。受入充足と GLM レビュー verdict=pass 受領は §9 C3 の記録と work_log 2026-12-09 参照。medium 指摘 C3-F1 は C4 への織り込みで判断確定。low 4 は記録のみ。C4 以降には未着手）
- [x] **C4**: フロントエンド（2026-12-10 実施。受入充足と GLM レビュー verdict=pass 受領・判断対応は §9 C4 の記録と work_log 2026-12-10 参照。medium 指摘 C4-F1 は 1 行修正済み。low は F4/F5 訂正・F2/F3/F6/F7 は記録のみ。C5 以降には未着手）
- [ ] **C5**: Neon PostgreSQL 両方言
- [ ] **C6**: R2 storage
- [ ] **C7**: 孤児回収
- [ ] **C8**: コンテナ / Worker
- [ ] **C9**: Cloudflare 設定
- [ ] **C10**: テスト / ステージング
- [ ] **C11**: 本番カットオーバー / 運用
- [ ] **C12**: ドキュメント（v2.3 / README / work_log）

---

## 付録 A. 環境変数（名前のみ・値は書かない）

| 変数 | 用途 | 置き場所 |
| :--- | :--- | :--- |
| `APP_ENV` | `prod` / `dev` / `test` | Worker `vars` |
| `DATABASE_URL` | Neon 接続文字列 | `backend/.env` / Worker Secret |
| `SESSION_SECRET_KEY` | セッション署名鍵（32 バイト以上） | Worker Secret |
| `AUTH_MODE` | `access` / `local` | Worker `vars` |
| `SESSION_INACTIVITY_MINUTES` | 無操作 30 分（`AUTH_MODE=access` のときのみ有効） | Worker `vars` |
| `SESSION_ABSOLUTE_HOURS` | 絶対 12 時間（同上。dev/test の既定は現状 8h のまま） | Worker `vars` |
| `ACCESS_TEAM_DOMAIN` | `<team>.cloudflareaccess.com` | Worker `vars` |
| `ACCESS_AUD` | Access アプリの AUD | Worker `vars` |
| `ACCESS_APP_ORIGIN` | `https://expense.example.com`（実ホスト名は §14.2 Q1。設定値のみ） | Worker `vars` |
| `STORAGE_BACKEND` | `r2` / `local` | Worker `vars` |
| `R2_ACCOUNT_ID` | R2 アカウント ID | Worker `vars` |
| `R2_BUCKET` | バケット名 | Worker `vars` |
| `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` | R2 API トークン | Worker Secret |
| `LLM_MODE` | `real` | Worker `vars` |
| `LLM_BASE_URL` / `LLM_MODEL` | 公開 OpenAI 互換 API | Worker `vars` |
| `OPENAI_API_KEY` | LLM API キー | Worker Secret |
| `LOG_LEVEL` | `INFO` 等 | Worker `vars` |
| `CORS_ORIGINS` | 空（同一オリジン） | Worker `vars` |
| `DEMO_USER_PASSWORD` | ローカル開発のみ | `backend/.env` |
| `ACCESS_USERS_FILE` | email/role のローカルファイル（Git 管理外） | `backend/.env` |

---

## 付録 B. 禁止事項

- 秘密値・実メールを本書・README・work_log・コミットに書かない。
- 業務ロジック（Stage 1〜4・ルール・スコア・監査連鎖）を変えない。
- `workers_dev` を有効にしない。Access を迂回する経路を作らない。
- D1 / Hyperdrive / Pages を無断で追加しない（再検討は別計画）。
- 本番に demo30 を入れない。既存 SQLite データを無断で移行しない。
- W4 の承認前に C2 以降を開始しない。
- 計画外のリファクタ・UI 改修をしない。
