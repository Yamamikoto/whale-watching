"""閉じた列挙と定数の集約（設計書 §3.3 / §4.0 / §5.7 / §5.1〜§5.3、.agents/08 §2）。

ここに置くのは**閉じた列挙**と**接続・連鎖・境界値の定数**である。
金額上限・期限日数・スコア閾値といった業務値は `system_configs` / `role_limits` /
`account_codes` が正であり、本モジュールに数値を置かない（設計書 §4.14 / §4.19）。
ただし設計書本文が `constants.py` に置けと明示した値
（`IMAGE_MIN_DIMENSION` / `IMAGE_BLUR_MIN` / 摘要の最低長 / 税額計算の除数。§5.1〜§5.3）は
ここに集約する（D4-19 の「判定式は constants か設定値から」を満たすための配置）。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

# --- DB 接続（設計書 §4.0 PRAGMA） ---
DB_BUSY_TIMEOUT_MS: int = 5000
DB_JOURNAL_MODE: str = "wal"
# `tokenize='trigram'` は SQLite 3.39 以降（設計書 §4.15 / 未決事項 U-3 は決定済み）
SQLITE_TRIGRAM_MIN_VERSION: tuple[int, int, int] = (3, 39, 0)
FTS_TABLE_NAME: str = "knowledge_chunks_fts"
FTS_TOKENIZER: str = "trigram"

# --- 監査ハッシュ連鎖（設計書 §5.7: 先頭行の prev_hash は GENESIS_HASH 固定） ---
GENESIS_HASH: str = "0" * 64

# --- HTTP 共通（設計書 §6.0） ---
TRACE_ID_HEADER: str = "X-Trace-ID"
CACHE_CONTROL_NO_STORE: str = "no-store"

# --- セキュリティヘッダ（設計書 §5.8） ---
# 応答に必ず付ける。CSP は「自己由来のみ」（インラインスクリプト・外部 CDN を許可しない）。
SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "same-origin"),
    ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'self'"),
)

# --- パスワード（設計書 §5.8: Argon2id。`PasswordHasher` の値はここに集約する） ---
ARGON2_TIME_COST: int = 3
ARGON2_MEMORY_COST: int = 65536
ARGON2_PARALLELISM: int = 2
ARGON2_HASH_LEN: int = 32
ARGON2_SALT_LEN: int = 16

# --- セッション（設計書 §5.8 / §4.19） ---
SESSION_COOKIE_NAME: str = "session_id"
# ランダム 128bit 以上（§5.8）。32 バイト = 256bit を base64url で持つ
SESSION_TOKEN_BYTES: int = 32
# `Max-Age=8時間`（スライドなし）
SESSION_TTL_HOURS: int = 8
SESSION_COOKIE_PATH: str = "/"

# --- Cloudflare Access（デプロイ計画書 §8.3 / `AUTH_MODE=access` のときだけ効く） -----------
# local モード（dev・test）は上の 8 時間固定がそのまま正のまま、何もしない。
# access モードのアプリセッション既定はこの値を使う（`SESSION_INACTIVITY_MINUTES` /
# `SESSION_ABSOLUTE_HOURS` で上書き可。prod・ステージング変数で 30/12 を明示する）。
ACCESS_SESSION_INACTIVITY_MINUTES: int = 30
ACCESS_SESSION_ABSOLUTE_HOURS: int = 12
# Access が注入する JWT ヘッダと JWKS（§8.2。ヘッダ名・JWKS パスは Cloudflare の規約）
# JWKS パスは計画書 §8.1 / 公式「Validate JWTs」の `https://<team>…/cdn-cgi/access/certs` が正
# （当初値 `/.well-known/cf-access-jwks/v1` は公式・計画書のいずれにも実在未確認のため訂正）
CF_ACCESS_JWT_HEADER: str = "Cf-Access-Jwt-Assertion"
CF_ACCESS_JWKS_PATH: str = "/cdn-cgi/access/certs"
# §8.1 のログアウト（`<アプリOrigin>/cdn-cgi/access/logout?returnTo=/login` への全遷移）。
# `/auth/config` の `access_logout_url` 生成で使う（§8.4・C3）
CF_ACCESS_LOGOUT_PATH: str = "/cdn-cgi/access/logout"
CF_ACCESS_JWKS_CACHE_TTL_SECONDS: int = 3600
# exp/nbf の許容スキレ（時計ずれ対策。JWKS 署名検証は PyJWT の leeway に渡す）
CF_ACCESS_CLOCK_SKEW_SECONDS: int = 60
# JWKS 取得のタイムアウト（秒。超えたら取得失敗に寄せて fail-closed → 503。レビュー F10 で集約）
CF_ACCESS_JWKS_TIMEOUT_SECONDS: float = 10.0

# --- CSRF（設計書 §5.8: 二重送信。Cookie とヘッダの一致を検証） ---
CSRF_COOKIE_NAME: str = "csrf_token"
CSRF_HEADER_NAME: str = "X-CSRF-Token"
CSRF_TOKEN_BYTES: int = 32

# --- 試行制限（設計書 §5.8） ---
LOGIN_MAX_FAILED_ATTEMPTS: int = 5
LOGIN_LOCK_MINUTES: int = 15
RATE_LIMIT_WINDOW_SECONDS: int = 60
PRECHECK_RATE_LIMIT_PER_MINUTE: int = 30
LIST_RATE_LIMIT_PER_MINUTE: int = 240
# デプロイ計画書 §8.5: POST /auth/access は 10 回/分/IP。認証前のエンドポイントなので
# ログインユーザーではなくクライアント IP で数える（WAF 側の 10/min は C9。アプリ側も維持する）
AUTH_ACCESS_RATE_LIMIT_PER_MINUTE: int = 10


# ---------------------------------------------------------------------------
# M2: Stage 1 のアップロード・画質検証（設計書 §5.1 / §4.4 / §5.2 R-1）
# ---------------------------------------------------------------------------
# アップロード上限（§4.4「6MB 以下」。数値はここに集約する）
UPLOAD_MAX_BYTES: int = 6 * 1024 * 1024
# アップロード読み込みの 1 塊のサイズ（上限超過を検知してから本文を積まないための技術値）
UPLOAD_READ_CHUNK_BYTES: int = 64 * 1024
# 受け付ける形式（§5.1 入力。それ以外は読み取れないため 422 に寄せる）
ALLOWED_UPLOAD_MIME_TYPES: tuple[str, ...] = ("image/jpeg", "image/png", "application/pdf")
# 保存拡張子（`storage_path` の `<ext>` はここから決める）
ALLOWED_UPLOAD_EXTENSIONS: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".pdf")
JPEG_MIME_TYPES: tuple[str, ...] = ("image/jpeg", "image/jpg")
# 元画像のデコード安全上限（ピクセル数。Pillow の decompression bomb 判定用に明示する。
# 上限超過・デコード失敗は PASS にせず必ず BLOCK に倒す）
IMAGE_DECODE_MAX_PIXELS: int = 30_000_000
# 解像度の最低値（§5.1 の境界値。両辺に必要）
IMAGE_MIN_DIMENSION: int = 800
# ぼやけ指標（Laplacian 分散）の最低値（§5.1 の境界値）
IMAGE_BLUR_MIN: float = 60.0
# 端切れ検出のマージン幅（px）。この幅の境界帯に写り込みがあるかをみる
IMAGE_EDGE_MARGIN_PX: int = 8
# 境界帯の分散がこの値を超えると「写り込みが端に達している」とみる
IMAGE_EDGE_CONTENT_MIN_VARIANCE: float = 64.0
# Laplacian 畳み込みのオフセット（符号付き値を 8bit に載せるための固定値。判定には使わない）
IMAGE_LAPLASCIAN_OFFSET: int = 128
# ぼやけ・端切れの検査に使う評価コピーの最大一辺（§4.4 の原寸値ではなく、検査用の縮約。
# 大きい画像でも評価時間が一定になるようにするための値で、境界値そのものではない）
IMAGE_BLUR_PROBE_MAX_DIMENSION: int = 256
# PDF のテキスト層検知で展開してよい stream の上限バイト数（圧縮展開の暴走を防ぐ）
PDF_STREAM_PREVIEW_MAX_BYTES: int = 2 * 1024 * 1024
# モック OCR の信頼度は決定的に 1.0（§4.3。`llm_mode` とは無関係）
MOCK_OCR_CONFIDENCE: float = 1.0
# モック OCR 生成の版数（決定的であることの証跡。§5.1）
MOCK_OCR_VERSION: str = "v2"
# レールエンジンの版数（§6.3 の `rule_engine_version`）
RULE_ENGINE_VERSION: str = "v2"


# ---------------------------------------------------------------------------
# M2: Stage 2 の決定論パラメータ（設計書 §5.2 / §5.3）
# ---------------------------------------------------------------------------
# 数値の判定式はこの定数と `system_configs` / `role_limits` / `account_codes` だけで作る
#（§5.2「実装上の必須事項」・D4-19）。`app/services/rules/*.py` に数値リテラルを置かない
# ことは `tests/unit/test_stage2_rules_group4.py`（D4-19）の静的検査で固定する。
# 摘要・目的テキストの最低長（§5.2 R-2）
PURPOSE_MIN_LENGTH: int = 10
# 目的テキストの具体的な語（キーワード）照合語（§5.2 R-2 `ERR_PURPOSE_NO_SPECIFIC_TERM`）
#
# 【M6 調整（DEMO-30 実測）】`tests/unit/test_kpi_bucket_arithmetic.py` の
# 「DEMO-30 を実装済みのルール関数に流す」計測で、この一覧が旅費・会議費の語しか持たないため
# 実務で最も多い **消耗品・書籍・健康診断・協議** といった摘要が軒並み WARN
# （`ERR_PURPOSE_NO_SPECIFIC_TERM`）になり、§5.6 の 1 件キャップ（0.92）で自動承認率が
# 28.6% まで落ちた（§8.3 の目標 85% に対し）。`app/services/rules/group2_purpose.py` は
# 部分一致でしか見ないため、表記ゆれ（`打合せ`）と業務名詞の不足がそのまま誤検知になる。
# 追加するのは「何をした費用か が分かる名詞」だけに限る（動詞・一般名詞を足すと
# `日頃の付き合いを深めるための集まり` のような曖な摘要を緩めることになり、§5.2 の趣旨を壊す）。
PURPOSE_KEYWORDS: tuple[str, ...] = (
    "会議",
    "打ち合わせ",
    # 表記ゆれ（`打ち合わせ` を含まない 2 文字語として置く。`打合` までで両方を取る）
    "打合",
    "会合",
    "検討",
    "協議",
    "交渉",
    "懇親",
    "宿泊",
    "ホテル",
    "出張",
    "交通",
    "電車",
    "新幹線",
    "在来線",
    "路線バス",
    "タクシー",
    "航空券",
    "巡回",
    "移動",
    "食事",
    "飲食",
    "会食",
    "会費",
    "キックオフ",
    "視察",
    "式典",
    "セミナー",
    "研修",
    "採用",
    "資料",
    "納品",
    "検収",
    "消耗品",
    "事務用品",
    "書籍",
    "健康",
    "受診",
    "相談",
)
# 税額計算で使う百分率の除数（`floor(amount × rate / PERCENT_BASE)`。§5.3(2)）
PERCENT_BASE: int = 100
# 税額が期待値と 1 円でも差が出る場合の許容差（§5.3(2) の分離判定に使う）
TAX_FLOOR_TOLERANCE_YEN: int = 1
# 80%（2 割）経過措置の控除率（§5.3(4) `deductible = floor(tax × 0.8)`）
TRANSITIONAL_80_DEDUCT_RATIO: float = 0.8
# 課税仕入れのうち経理が単独で判定不能と扱う金額下限（§5.2 R-6 / §5.3(4)）
INVOICE_TAX_CREDIT_THRESHOLD_YEN: int = 1000
# 適格請求書番号の形式（`T` + 13 桁。§4.3 / §5.3 のモック仕様）
INVOICE_T_PREFIX: str = "T"
INVOICE_T_DIGITS: int = 13
# 「未登録」を表す決定的な固定値（v1 のモック仕様を維持。§5.3 の注記）
INVOICE_T_UNREGISTERED_DIGIT: str = "9"
INVOICE_T_UNREGISTERED_PLACEHOLDER: str = (
    INVOICE_T_PREFIX + INVOICE_T_UNREGISTERED_DIGIT * INVOICE_T_DIGITS
)
# PDF にテキストが検出できたかをみるキー（`quality_detail` の語。§5.1 / C3-07）
QUALITY_DETAIL_PDF_TEXT: str = "pdf_text_present"

# --- モック OCR が「生成する」領収書の値（§5.1 手順 3 の決定的な生成データ。判定値ではない） ---
# 生成結果を決定的にするための基準日（§8.3 のデモ期間に合わせる。実行日の時刻に依存しない）
MOCK_RECEIPT_ANCHOR_ISO_DATE: str = "2026-11-20"
# 基準日から最大でずらす日数（同じファイルなら同じ日付になるよう、決まる範囲だけ使う）
MOCK_RECEIPT_DATE_SPAN_DAYS: int = 5
# 税抜金額の基準値と、SHA-256 から決まる加算の範囲（円）
MOCK_RECEIPT_BASE_AMOUNT_YEN: int = 3000
MOCK_RECEIPT_AMOUNT_SPAN_YEN: int = 4000
# 100 単位に丸めるための刻み（円）
MOCK_RECEIPT_AMOUNT_UNIT_YEN: int = 100
# モック OCR が見る税率（§4.3 の CHECK と同じ 10。判定式ではなく生成データの値）
MOCK_RECEIPT_TAX_RATE: int = 10


# ---------------------------------------------------------------------------
# M3: Stage 3（RAG・LLM。設計書 §5.5 / §3.4 / §4.10 / §4.12）
# ---------------------------------------------------------------------------
#: FTS5 検索で候補として取る件数（§5.5.1 の第 1 段階「上位候補 20 件」）
RAG_CANDIDATE_LIMIT: int = 20
#: `rag_retrievals` に残す上位件数（§5.5.1 の「上位 3 件」＝G3 の根拠数）
RAG_TOP_K: int = 3
#: trigram トークナイザが索引する最小の文字数（3 文字未満の語は MATCH に使えない）
RAG_QUERY_TERM_MIN_LENGTH: int = 3
#: 検索クエリに使う語の上限（長い摘要でも MATCH 式を暴走させない）
RAG_QUERY_MAX_TERMS: int = 30
#: `rag_retrievals.snippet_masked` に残す断片の長さ（PII マスク済み本文のみ）
RAG_SNIPPET_MAX_CHARS: int = 200
#: 索引版数（`rag_retrievals.index_version` と `knowledge_chunks.meta_vector_version` の正）
RAG_INDEX_VERSION: str = "v2"
#: 参照ドキュメントをチャンクに割るときの 1 チャンクの最大文字数（§4.9 の再投入単位）
RAG_SEED_CHUNK_MAX_CHARS: int = 300

#: LLM のプロンプト版数・応答スキーマ版数（§4.12。監査と `llm_calls` に残す）
#: 2026-12-07: 出力 JSON を厳格化するプロンプトへ変更したため v3 に上げた（スキーマは v2 のまま）。
LLM_PROMPT_VERSION: str = "v3"
LLM_SCHEMA_VERSION: str = "v2"
#: OpenAI 互換プロバイダの識別子（§4.12 の `provider`）
LLM_PROVIDER: str = "openai_compatible"
#: 1 回の呼び出しのタイムアウト秒（§3.4 のタイムアウト検知）
#: ローカル LLM（qwen3.8）の RAG 推論が 30 秒を超える環境のため 120 秒へ延長した（2026-12-02）。
LLM_TIMEOUT_SECONDS: float = 120.0
#: リトライのバックオフ（§3.4「2 回（2s / 5s のバックオフ）」）
LLM_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (2.0, 5.0)
#: 試行回数の上限（初回 + リトライ 2 回）
LLM_MAX_ATTEMPTS: int = len(LLM_RETRY_BACKOFF_SECONDS) + 1
#: MOCK 経路の決定的な確信度（業務の閾値ではなく「デモ値」。§3.4 で自動承認しない）
MOCK_LLM_CONFIDENCE: float = 0.6
#: MOCK 経路のモデル名（秘密値ではない。UI・ログに出してよい識別子。§4.12）
MOCK_LLM_MODEL: str = "mock-deterministic"
#: LLM に渡す `highlight_points` の最大件数（§7.3 の「最大 3 件」）
LLM_MAX_HIGHLIGHT_POINTS: int = 3


# ---------------------------------------------------------------------------
# M3: Stage 4（スコア合成。設計書 §5.6 / §3.2 G1〜G8）
# ---------------------------------------------------------------------------
#: 科目不一致（G6）のスコア上限（§5.6「最高で YELLOW」）
SCORE_ACCOUNT_MISMATCH_CAP: float = 0.86
#: LLM 拒否権（G4）のスコア上限（§5.6）
SCORE_VETO_CAP: float = 0.9
#: WARN 1 件（G2）のスコア上限（§5.6）
SCORE_WARN_ONE_CAP: float = 0.92
#: スコアの下限・上限（clamp。§5.6）
SCORE_MIN: float = 0.0
SCORE_MAX: float = 1.0

#: 失敗理由（`expense_claims.status_detail` / `pipeline_runs.error_code`。§3.4）
STATUS_DETAIL_UNKNOWN_RAG: str = "UNKNOWN_RAG"
STATUS_DETAIL_MODEL_TIMEOUT: str = "MODEL_TIMEOUT"
STATUS_DETAIL_INVALID_SCHEMA: str = "INVALID_SCHEMA"
STATUS_DETAIL_UPSTREAM_ERROR: str = "UPSTREAM_ERROR"
STATUS_DETAIL_MOCK_LLM: str = "MOCK_LLM"
STATUS_DETAIL_WARN_OVER_LIMIT: str = "WARN_OVER_LIMIT"
STATUS_DETAIL_UNVERIFIED_PERSON_NAME: str = "UNVERIFIED_PERSON_NAME"
STATUS_DETAIL_SYSTEM_ERROR: str = "SYSTEM_ERROR"
STATUS_DETAIL_RULE_BLOCK: str = "RULE_BLOCK"


# ---------------------------------------------------------------------------
# M3: 非同期パイプライン（設計書 §3.1 / §4.11 / §6.0(f)）
# ---------------------------------------------------------------------------
#: `stage_progress` の段階と進捗（UI は 2 秒以内に追える。§6.0(f) / NFR-M1）
PIPELINE_STAGE_PERCENT: tuple[tuple[str, int], ...] = (
    ("STAGE0", 5),
    ("STAGE1", 20),
    ("STAGE2", 40),
    ("STAGE3", 70),
    ("STAGE4", 90),
    ("DONE", 100),
)
#: 冪等キーの保持時間（§6.0(a) の「10 分間保持」）
IDEMPOTENCY_TTL_MINUTES: int = 10
#: `poll_url` の前置き（§6.0(f) の応答例）
PIPELINE_POLL_URL_PREFIX: str = "/api/v1/pipeline-runs/"

#: 監査ログの `event_code`（§4.13 / §5.7。文字列の散在を防ぐため集約する）
AUDIT_EVENT_CLAIM_SUBMITTED: str = "CLAIM_SUBMITTED"
AUDIT_EVENT_STAGE1_OCR: str = "STAGE1_OCR_VERIFIED"
AUDIT_EVENT_RAG_RETRIEVED: str = "RAG_RETRIEVED"
AUDIT_EVENT_RAG_EMPTY: str = "RAG_NO_HIT"
AUDIT_EVENT_LLM_CALLED: str = "LLM_CALLED"
AUDIT_EVENT_LLM_FAILED: str = "LLM_FAILED"
AUDIT_EVENT_GATE_EVALUATED: str = "GATE_EVALUATED"
AUDIT_EVENT_PIPELINE_FAILED: str = "PIPELINE_FAILED"
AUDIT_EVENT_AUTH_LOGIN: str = "AUTH_LOGIN"
AUDIT_EVENT_AUTH_LOGIN_FAILED: str = "AUTH_LOGIN_FAILED"
AUDIT_EVENT_AUTH_LOCKED: str = "AUTH_LOCKED"
AUDIT_EVENT_AUTH_LOGOUT: str = "AUTH_LOGOUT"


class ClaimStatus(StrEnum):
    """伝票ステータス（設計書 §3.3 の 11 値。DB の CHECK 制約はこの列挙から生成する）。"""

    DRAFT = "DRAFT"
    PROCESSING = "PROCESSING"
    RETURNED_BY_AI = "RETURNED_BY_AI"
    RETURNED_BY_HUMAN = "RETURNED_BY_HUMAN"
    NEEDS_REVIEW_YELLOW = "NEEDS_REVIEW_YELLOW"
    NEEDS_REVIEW_RED = "NEEDS_REVIEW_RED"
    AUTO_APPROVED = "AUTO_APPROVED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    SUPERSEDED = "SUPERSEDED"


class TriageTier(StrEnum):
    """トリアージ 4 値（設計書 §1.5 / §3.3）。"""

    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"
    RETURNED = "RETURNED"


class RoleCode(StrEnum):
    """4 ロール（設計書 §6.10。部門長ロールは v2 に存在しない）。"""

    APPLICANT = "APPLICANT"
    ACCOUNTING = "ACCOUNTING"
    ADMIN = "ADMIN"
    AUDITOR = "AUDITOR"


class PipelineRunStatus(StrEnum):
    """`pipeline_runs.status`（設計書 §4.11）。"""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class PipelineRunKind(StrEnum):
    """`pipeline_runs.kind`（設計書 §4.11）。"""

    SUBMIT = "SUBMIT"
    REPROCESS = "REPROCESS"
    DEMO_SEED = "DEMO_SEED"


class LlmMode(StrEnum):
    """`llm_mode`（設計書 §3.2 G5 / §4.12）。MOCK・FALLBACK は自動承認しない。"""

    REAL = "REAL"
    MOCK = "MOCK"
    FALLBACK = "FALLBACK"


class LlmCallStatus(StrEnum):
    """`llm_calls.status`（設計書 §4.12）。

    `§3.4` には `FAILED_RETRY_EXCEEDED` の記載があるが §4.12 の列挙に無い。
    → 決定 (b) に従い、§4.12 の 5 値だけを正とする。M3-R1 で `llm_calls.status` には CHECK を
    付けた（追加リビジョン 0009）。再試行を超過したケースは TIMEOUT / UPSTREAM_ERROR として
    記録し、決定論のみで RED にした件は `status_detail`（MODEL_TIMEOUT 等）で区別する。
    ここに値を足すときは G5（自動承認しない条件）との対応を決めてからにする。
    """

    SUCCESS = "SUCCESS"
    TIMEOUT = "TIMEOUT"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    INVALID_SCHEMA = "INVALID_SCHEMA"
    SKIPPED = "SKIPPED"


class LlmCallPurpose(StrEnum):
    """`llm_calls.purpose`（設計書 §4.12）。"""

    RAG_REASONING = "RAG_REASONING"
    RETURN_TEXT = "RETURN_TEXT"
    EMBEDDING = "EMBEDDING"


class OcrSource(StrEnum):
    """原本の OCR 経路（設計書 §4.4。v2 で実際に使うのは MOCK のみ）。"""

    MOCK = "MOCK"
    MOCK_PLUS_MANUAL = "MOCK_PLUS_MANUAL"
    REAL = "REAL"


class ItemKind(StrEnum):
    """明細種別（設計書 §4.3。R-5 の上限判定キー）。"""

    TRANSPORT = "TRANSPORT"
    HOTEL = "HOTEL"
    MEAL = "MEAL"
    TAXI = "TAXI"
    OTHER = "OTHER"


class QualityStatus(StrEnum):
    """原本の画質判定（設計書 §4.4 / §5.1）。"""

    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"


class InvoiceStatusNote(StrEnum):
    """T 番号照合結果（設計書 §4.3 / §5.2 R-6）。"""

    VALID = "VALID"
    NOT_FOUND = "NOT_FOUND"
    EXPIRED = "EXPIRED"
    INVALID_FORMAT = "INVALID_FORMAT"
    MOCK = "MOCK"


class AccountCategory(StrEnum):
    """勘定科目カテゴリ（設計書 §4.6）。"""

    TRAVEL = "TRAVEL"
    MEAL_INTERNAL = "MEAL_INTERNAL"
    MEAL_EXTERNAL = "MEAL_EXTERNAL"
    WELLBEING = "WELLBEING"
    OTHER = "OTHER"


class KnowledgeSourceType(StrEnum):
    """RAG チャンクの由来（設計書 §4.9）。"""

    POLICY_DOC = "POLICY_DOC"
    PAST_JOURNAL = "PAST_JOURNAL"
    ACCOUNT_CODE_DOC = "ACCOUNT_CODE_DOC"


class PreApprovalKind(StrEnum):
    """事前申請の種別（設計書 §4.5）。"""

    TRIP = "TRIP"
    ENTERTAIN = "ENTERTAIN"
    EXPENSE_OVERRIDE = "EXPENSE_OVERRIDE"


class PreApprovalStatus(StrEnum):
    """事前申請の状態（設計書 §4.5）。"""

    APPROVED = "APPROVED"
    REVOKED = "REVOKED"


class LimitKind(StrEnum):
    """役職別上限の種別（設計書 §4.19）。"""

    HOTEL_PER_NIGHT = "HOTEL_PER_NIGHT"
    MEAL_EXTERNAL_PER_PERSON = "MEAL_EXTERNAL_PER_PERSON"
    MEAL_INTERNAL_PER_PERSON = "MEAL_INTERNAL_PER_PERSON"
    ENTERTAIN_PRE_APPROVAL = "ENTERTAIN_PRE_APPROVAL"


class DecisionLabel(StrEnum):
    """過去仕訳の人間判断（設計書 §4.8）。"""

    APPROVED = "APPROVED"
    RETURNED_WITH_COMMENT = "RETURNED_WITH_COMMENT"


class RagBackend(StrEnum):
    """検索バックエンド（設計書 §4.10 / §5.5.1）。"""

    SQLITE_FTS5 = "SQLITE_FTS5"
    SQLITE_JSON_VECTOR = "SQLITE_JSON_VECTOR"
    PGVECTOR = "PGVECTOR"
    #: PostgreSQL の `pg_trgm`（部分一致・類似度）。デプロイ計画書 §5.3（Neon では拡張が既定）
    POSTGRES_TRGM = "POSTGRES_TRGM"


class AuditStage(StrEnum):
    """監査ログの Stage（設計書 §4.13 / §5.7）。"""

    STAGE0_AUTH = "STAGE0_AUTH"
    STAGE1_OCR = "STAGE1_OCR"
    STAGE2_RULE = "STAGE2_RULE"
    STAGE2_FAIL = "STAGE2_FAIL"
    STAGE3_RAG = "STAGE3_RAG"
    STAGE4_DECISION = "STAGE4_DECISION"
    HUMAN_ACTION = "HUMAN_ACTION"
    CONFIG_CHANGE = "CONFIG_CHANGE"


class ActorType(StrEnum):
    """監査ログの行為者種別（設計書 §4.13）。"""

    SYSTEM_DETERMINISTIC = "SYSTEM_DETERMINISTIC"
    LLM_AGENT = "LLM_AGENT"
    HUMAN = "HUMAN"
    SYSTEM_MODEL_FALLBACK = "SYSTEM_MODEL_FALLBACK"


class ConfigValueType(StrEnum):
    """`system_configs.value_type`（設計書 §4.14。DB には小文字で保存する）。"""

    FLOAT = "float"
    INT = "int"
    BOOL = "bool"


class SettlementStatus(StrEnum):
    """拡張点 `settlement_periods.status`（設計書 §4.16）。"""

    OPEN = "OPEN"
    CLOSE_REQUESTED = "CLOSE_REQUESTED"


def enum_values(enum_cls: type[StrEnum]) -> list[str]:
    """列挙値を宣言順で返す（CHECK 制約の生成に使う。NFR-C1）。"""
    return [member.value for member in enum_cls]


# ---------------------------------------------------------------------------
# M4: 状態遷移辞書（設計書 §3.3 の 14 行をそのまま写したもの。表に無い遷移は 409）
# ---------------------------------------------------------------------------
#: §3.3 の各行を「現在 → 次の状態」で持たせる。終端（読み取り専用）は空集合で明示する。
#:   # 4  DRAFT → PROCESSING                # 5/6  PROCESSING → 判定結果
#:   # 7  DRAFT / RETURNED_* → CANCELLED    # 8  RETURNED_* → SUPERSEDED（親側）
#:   # 9〜11  NEEDS_* → APPROVED / RETURNED_BY_HUMAN / REJECTED
#:   # 12  AUTO_APPROVED → PROCESSING（reprocess）
#:   # 13  APPROVED / REJECTED / CANCELLED / SUPERSEDED は終端（編集 API 不可）
CLAIM_STATE_TRANSITIONS: Final[dict[ClaimStatus, frozenset[ClaimStatus]]] = {
    ClaimStatus.DRAFT: frozenset({ClaimStatus.PROCESSING, ClaimStatus.CANCELLED}),
    ClaimStatus.PROCESSING: frozenset(
        {
            ClaimStatus.RETURNED_BY_AI,
            ClaimStatus.NEEDS_REVIEW_YELLOW,
            ClaimStatus.NEEDS_REVIEW_RED,
            ClaimStatus.AUTO_APPROVED,
        }
    ),
    ClaimStatus.RETURNED_BY_AI: frozenset(
        {ClaimStatus.CANCELLED, ClaimStatus.SUPERSEDED}
    ),
    ClaimStatus.RETURNED_BY_HUMAN: frozenset(
        {ClaimStatus.CANCELLED, ClaimStatus.SUPERSEDED}
    ),
    ClaimStatus.NEEDS_REVIEW_YELLOW: frozenset(
        {ClaimStatus.APPROVED, ClaimStatus.RETURNED_BY_HUMAN, ClaimStatus.REJECTED}
    ),
    ClaimStatus.NEEDS_REVIEW_RED: frozenset(
        {ClaimStatus.APPROVED, ClaimStatus.RETURNED_BY_HUMAN, ClaimStatus.REJECTED}
    ),
    ClaimStatus.AUTO_APPROVED: frozenset({ClaimStatus.PROCESSING}),
    ClaimStatus.APPROVED: frozenset(),
    ClaimStatus.REJECTED: frozenset(),
    ClaimStatus.CANCELLED: frozenset(),
    ClaimStatus.SUPERSEDED: frozenset(),
}

#: §3.3 の# 9〜11（経理 HITL の action）が許す開始状態（review API の前置き）
REVIEW_ALLOWED_SOURCE_STATES: Final[tuple[ClaimStatus, ...]] = (
    ClaimStatus.NEEDS_REVIEW_YELLOW,
    ClaimStatus.NEEDS_REVIEW_RED,
)
#: §3.3 の# 7（申請者本人の取消）が許す状態
CANCEL_ALLOWED_SOURCE_STATES: Final[tuple[ClaimStatus, ...]] = (
    ClaimStatus.DRAFT,
    ClaimStatus.RETURNED_BY_AI,
    ClaimStatus.RETURNED_BY_HUMAN,
)
#: §3.3 の# 8（resubmit で新伝票を作る側の親）が許す状態
RESUBMIT_ALLOWED_SOURCE_STATES: Final[tuple[ClaimStatus, ...]] = (
    ClaimStatus.RETURNED_BY_AI,
    ClaimStatus.RETURNED_BY_HUMAN,
)
#: §3.3 の# 12（reprocess は自動承認済みだけ）
REPROCESS_ALLOWED_SOURCE_STATES: Final[tuple[ClaimStatus, ...]] = (ClaimStatus.AUTO_APPROVED,)


def allowed_target_statuses(current: ClaimStatus) -> frozenset[ClaimStatus]:
    """遷移表が許す次の状態集合を返す（未知の現在は空集合にせず落とす）。"""
    return CLAIM_STATE_TRANSITIONS.get(current, frozenset())


def assert_state_transition(current: ClaimStatus, target: ClaimStatus) -> None:
    """遷移表の二重チェック（§6.0(d)「楽観ロックと状態機械の二重チェック」）。

    表に無い遷移は 409 `INVALID_STATE_TRANSITION`（§3.3 の注記）。`app.errors` は本モジュールを
    import しているため、関数内でのみ遅延 import して循環を避ける（§08 §1）。
    """
    from app.errors import AppError

    if target not in allowed_target_statuses(current):
        raise AppError(
            "INVALID_STATE_TRANSITION",
            "その操作は現在の状態で実行できません。",
            status_code=409,
            retryable=True,
            details=[{"field": "status", "message": "遷移表に無い操作", "type": "transition"}],
        )


def assert_operation_source(
    current: ClaimStatus,
    allowed_sources: tuple[ClaimStatus, ...],
    *,
    operation: str,
) -> None:
    """操作（トリガー）単位の開始状態チェック（§3.3 の表の「もとの状態」列そのもの）。

    同じ遷移先でも別の操作（`submit` など）なら許されるため、`assert_state_transition` だけでは
    区別できない（§3.3 # 12 の reprocess が `DRAFT` を通してしまわないための検査）。
    §3.3 の表を引数で受け取るため、許容する状態は `_ALLOWED_SOURCE_STATES`（この辞書）だけに書く。
    """
    from app.errors import AppError

    if current in allowed_sources:
        return
    raise AppError(
        "INVALID_STATE_TRANSITION",
        f"{operation}は現在の状態で実行できません。",
        status_code=409,
        retryable=True,
        details=[{"field": "status", "message": "§3.3 の表に無い操作", "type": "transition"}],
    )


# ---------------------------------------------------------------------------
# M4: 一覧・監査検索のページパラメータ（設計書 §6.0(c) / §6.9）
# ---------------------------------------------------------------------------
#: `limit` の下限・上限・既定（10〜100 以外・範囲外は 400。§6.0(c））
LIST_LIMIT_MIN: int = 10
LIST_LIMIT_MAX: int = 100
CLAIMS_LIST_LIMIT_DEFAULT: int = 50
#: カーソルに埋める語（次の 1 行の並び順キー + 一意語。作業者が解釈を書き換えないための語）
CURSOR_ROW_KEY: str = "row"
CURSOR_NONCE_KEY: str = "nonce"
#: カーソルの有効期限（分。使い回しで前のページへ戻らないための時間制限。§8.2 G7-03）
CURSOR_TTL_MINUTES: int = 10
#: 未使用カーソル台帳の最大件数（これを超えた分は古い順に落とす。単一プロセス前提。§2.1）
CURSOR_REGISTRY_MAX_ENTRIES: int = 2048
#: ソート許可列（§6.0(c のホワイトリスト。列名 outside の `+`/`-` なし形を正とする）
CLAIM_SORT_FIELDS: tuple[str, ...] = (
    "created_at",
    "submitted_at",
    "total_amount",
    "confidence_score",
    "status",
)
CLAIM_SORT_DEFAULT: str = "created_at"
#: §6.9 の監査検索の並び順（既定は `sort=-created_at`＝新しい順。許可列は上の tuple のまま）
AUDIT_SORT_FIELDS: tuple[str, ...] = ("created_at", "chain_seq", "id")
AUDIT_SORT_DEFAULT: str = "-created_at"
#: 期間未指定時の既定窓（§6.9「未指定時は過去 31 日」）
AUDIT_DEFAULT_WINDOW_DAYS: int = 31
#: `GET /audit/export` の件数上限（§6.8「件数上限 10,000」）
AUDIT_EXPORT_MAX_ROWS: int = 10_000
#: 伝票詳細の監査タイムラインとして返す直前行件数（§7.5 の高密度ブロックを打ち切るための値）
CLAIM_TIMELINE_MAX_ROWS: int = 200

# ---------------------------------------------------------------------------
# M4: 伝票・レビューの監査 event（§4.13 の event_code を決める語）
# ---------------------------------------------------------------------------
AUDIT_EVENT_HUMAN_ACTION: str = "HUMAN_ACTION"
AUDIT_EVENT_CONFIG_CHANGED: str = "CONFIG_CHANGED"
AUDIT_EVENT_CLAIM_CREATED: str = "CLAIM_CREATED"
AUDIT_EVENT_CLAIM_UPDATED: str = "CLAIM_UPDATED"
AUDIT_EVENT_CLAIM_CANCELLED: str = "CLAIM_CANCELLED"
AUDIT_EVENT_CLAIM_RESUBMITTED: str = "CLAIM_RESUBMITTED"
AUDIT_EVENT_CLAIM_REPROCESS: str = "CLAIM_REPROCESS_REQUESTED"
#: 人間操作の diff を `output_snapshot` に載せる語（§6.6「判定差分」）
AUDIT_REVIEW_DIFF_KEY: str = "decision_diff"

# ---------------------------------------------------------------------------
# M4: 応答キャッシュ・拡張 API（設計書 §6.1 / §6.11）
# ---------------------------------------------------------------------------
#: 一覧応答のキャッシュ指定（個人情報・監査結果をキャッシュさせない。§6.1）
CACHE_CONTROL_PRIVATE_NO_STORE: str = "private, no-store"

# ---------------------------------------------------------------------------
# M4: 閾値チューニングで変更できる設定キー（設計書 §4.14 / §6.10 の ADMIN 限定）
# ---------------------------------------------------------------------------
#: bool を除く int / float の運用値だけを変更対象とする（§4.14 の value_type と対応させる）
TUNABLE_CONFIG_KEYS: Final[tuple[str, ...]] = (
    "green_threshold",
    "yellow_threshold",
    "allow_warn_count",
    "receipt_expiry_days",
)
#: `GET /configs/thresholds` の変更履歴として返す直近件数（§7.4 の時系列表示）
CONFIG_HISTORY_LIMIT: int = 50

# ---------------------------------------------------------------------------
# M4: KPI（設計書 §8.3。目標値と指標 code の対応。算術の正は services/kpi.py）
# ---------------------------------------------------------------------------
KPI_METRIC_AUTO_APPROVAL: str = "auto_approval_rate"
KPI_METRIC_HUMAN_REVIEW: str = "human_review_rate"
KPI_METRIC_ACCOUNT_MATCH: str = "account_match_rate"
KPI_METRIC_FIRST_PASS: str = "first_pass_rate"
KPI_METRIC_AVG_ROUNDS: str = "avg_resubmit_rounds"
#: §8.3 の目標（比較演算子つき）。`thresholds` として応答にも載せる。
KPI_TARGETS: Final[dict[str, tuple[str, float]]] = {
    KPI_METRIC_AUTO_APPROVAL: (">=", 0.85),
    KPI_METRIC_HUMAN_REVIEW: ("<=", 0.15),
    KPI_METRIC_ACCOUNT_MATCH: (">=", 0.95),
    KPI_METRIC_FIRST_PASS: (">=", 0.90),
    KPI_METRIC_AVG_ROUNDS: ("<=", 0.1),
}
#: KPI 応答の `dataset` 既定値（§6.8「`dataset`: DEMO-30」）
KPI_DEFAULT_DATASET: str = "DEMO-30"
