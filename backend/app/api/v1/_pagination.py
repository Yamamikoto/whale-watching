"""一覧 API のページパラメータ解決（設計書 §6.0(c) / §6.9。内部専用の下請けモジュール）。

`claims` 一覧と `audit` 検索で共通に使う次を 1 箇所に寄せる:

1. `limit`（10〜100・既定値）と `sort` のホワイトリスト解決。範囲外・列外は 400 に寄せる
   （黙って clamp しない。§6.0(c「許可列はホワイトリストのみ」）。
2. **カーソルページネーション**（§6.0(c「offset 方式は使わない」）。`next_cursor` は署名付きの
   opaque な語で、次に読む行の座標と使い捨て nonce を载せる。
3. **JST 境界 → UTC 変換**（§6.9 / NFR-T1。期間未指定は「過去 31 日」。

カーソルの単回使用（§8.2 G7-03）は、使い終えた nonce を覚えてから 2 度目を読むことを断る
形で実装する。§2.1 は外部キューを持たない「単一プロセス前提」が正であり、ページ往復を
禁じる程度の状態は DB に置かない判断である（§12 記録扱い）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import OrderedDict
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo

from app.config import get_settings
from app.constants import (
    AUDIT_DEFAULT_WINDOW_DAYS,
    CURSOR_NONCE_KEY,
    CURSOR_REGISTRY_MAX_ENTRIES,
    CURSOR_ROW_KEY,
    CURSOR_TTL_MINUTES,
    LIST_LIMIT_MAX,
    LIST_LIMIT_MIN,
)
from app.errors import AppError

#: カーソルに载せる有効期限の語（応答・DB には出さない内部表現）
_CURSOR_EXP_KEY: Final[str] = "exp"
#: 署名と本文を分ける区切り
_CURSOR_SEPARATOR: Final[str] = "."
#: 使い終えた nonce を覚えておく時間（秒。元の有効期限を過ぎた語は通常の期限切れと同じ扱いになる）
_CONSUMED_TTL_SECONDS: Final[int] = (CURSOR_TTL_MINUTES * 60) + 60

#: 使い終えたカーソルの nonce 台帳（単一プロセス前提。§2.1 の外部キューを持たない構成）
_consumed_cursors: OrderedDict[str, float] = OrderedDict()

_ONE_DAY: Final[timedelta] = timedelta(days=1)


def _secret_key() -> bytes:
    """署名鍵はセッション署名鍵と同じものを使う（§5.8 の鍵を再利用する。値は出さない）。"""
    return (get_settings().session_secret_key or "unsigned").encode("utf-8")


def _b64_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _sign(body: str) -> str:
    return hmac.new(_secret_key(), body.encode("utf-8"), hashlib.sha256).hexdigest()


def _prune_consumed(now_epoch: float) -> None:
    """期限切れと上限超過の nonce を落とす（載せ続けないための技術値）。"""
    for nonce, _ in [item for item in _consumed_cursors.items() if item[1] <= now_epoch]:
        _consumed_cursors.pop(nonce, None)
    while len(_consumed_cursors) > CURSOR_REGISTRY_MAX_ENTRIES:
        _consumed_cursors.popitem(last=False)


def build_cursor(row_key: dict[str, str | None]) -> str:
    """次に読む行の座標から `next_cursor` を作る（§6.0(c）。値は文字列で渡す（数値も文字列に）。"""
    payload: dict[str, Any] = {
        CURSOR_ROW_KEY: {key: value for key, value in row_key.items()},
        CURSOR_NONCE_KEY: secrets.token_urlsafe(9),
        _CURSOR_EXP_KEY: int(time.time()) + CURSOR_TTL_MINUTES * 60,
    }
    body = _b64_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return f"{body}{_CURSOR_SEPARATOR}{_sign(body)}"


def consume_cursor(token: str) -> dict[str, str | None]:
    """カーソルを検証して **1 回だけ**使う（§8.2 G7-03 の「1 度しか使えない」の実装）。

    署名不正・期限切れ・使い済みはまとめて 400 に寄せる（UI は先頭から読み直す。
    詳細コード `CURSOR_INVALID` は §6.0(b) 表外の詳細コードである（M2 の `UNKNOWN_ACCOUNT_CODE`
    と同じ扱いで、§12 記録推奨）。
    """
    now_epoch = time.time()
    _prune_consumed(now_epoch)
    invalid = AppError(
        "CURSOR_INVALID",
        "ページ指定の語が不正か、使い切りました。一覧の先頭から読み直してください。",
        status_code=400,
        retryable=True,
        details=[{"field": "cursor", "message": "1 回だけ使える語です", "type": "cursor"}],
    )
    body, separator, signature = token.rpartition(_CURSOR_SEPARATOR)
    if not separator or not body:
        raise invalid
    if not hmac.compare_digest(_sign(body), signature):
        raise invalid
    try:
        payload: Any = json.loads(_b64_decode(body))
    except (ValueError, UnicodeDecodeError) as exc:
        raise invalid from exc
    if not isinstance(payload, dict):
        raise invalid
    expires_at = payload.get(_CURSOR_EXP_KEY)
    if not isinstance(expires_at, int) or expires_at < int(now_epoch):
        raise invalid
    row_key = payload.get(CURSOR_ROW_KEY)
    nonce = payload.get(CURSOR_NONCE_KEY)
    if not isinstance(row_key, dict) or not isinstance(nonce, str):
        raise invalid
    if nonce in _consumed_cursors:
        raise invalid
    _consumed_cursors[nonce] = now_epoch + _CONSUMED_TTL_SECONDS
    _prune_consumed(now_epoch)
    return {str(key): (None if value is None else str(value)) for key, value in row_key.items()}


def reset_cursor_registry() -> None:
    """テスト用に使い終えた nonce を落とす（テスト间の混線を避けるためだけの実行系ヘルパ）。"""
    _consumed_cursors.clear()


def resolve_limit(raw: int | None, default: int) -> int:
    """`limit` を 10〜100 で解決する（範囲外は 400。黙って丸めない。§6.0(c）。"""
    if raw is None:
        return default
    if raw < LIST_LIMIT_MIN or raw > LIST_LIMIT_MAX:
        raise AppError(
            "VALIDATION_ERROR",
            "件数は 10〜100 の範囲で指定してください。",
            status_code=400,
            details=[{"field": "limit", "message": "10〜100", "type": "range"}],
        )
    return raw


def resolve_sort(raw: str | None, allowed: tuple[str, ...], default: str) -> tuple[str, bool]:
    """`sort` をホワイトリストから解決する（返すのは `(列名, 降順か)`。§6.0(c の「許可列のみ」）。

    降順は `-` 接頭頭だけとする（`+` は受けない。§6.9 の `sort=-created_at` に合わせる）。
    """
    value = default if raw is None else raw
    descending = value.startswith("-")
    field_name = value[1:] if descending else value
    if field_name not in allowed:
        raise AppError(
            "VALIDATION_ERROR",
            "並び順に指定できない列です。",
            status_code=400,
            details=[
                {
                    "field": "sort",
                    "message": "許可する列は " + ", ".join(allowed) + " です",
                    "type": "whitelist",
                }
            ],
        )
    return field_name, descending


def _zone() -> ZoneInfo:
    return ZoneInfo(get_settings().app_timezone)


def _to_naive_utc(moment: datetime) -> datetime:
    """aware/naive を UTC に揃えてから、DB 保存形である naive（UTC 表現）へ直す（§4.0）。"""
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return aware.astimezone(UTC).replace(tzinfo=None)


def jst_midnight_utc(day: date) -> datetime:
    """JST の当日 00:00 を UTC の naive（DB 保存形）で返す（§6.9 の境界変換そのもの）。"""
    local = datetime.combine(day, datetime.min.time(), tzinfo=_zone())
    return _to_naive_utc(local)


def jst_range_to_utc_bounds(
    frm: date | None, to: date | None, *, now: datetime | None = None
) -> tuple[datetime, datetime]:
    """§6.9 の期間指定を **JST 境界で UTC に落として** `[開始, 終了)` で返す（NFR-T1）。

    - 開始未指定は「過去 31 日」の最初日の JST 00:00（§6.9 の既定）。
    - 終了未指定は「現在時」。指定した日はその日を含む形で終端を作る（当日Including）。
    - 開始が終了より後 / 現在より後 / 空の期間は 400 に寄せる。
    """
    zone = _zone()
    current = now if now is not None else datetime.now(UTC)
    current_utc = current if current.tzinfo is not None else current.replace(tzinfo=UTC)
    today_local = current_utc.astimezone(zone).date()
    if frm is not None and to is not None and frm > to:
        raise AppError(
            "VALIDATION_ERROR",
            "期間の開始を終了より後にすることはできません。",
            status_code=400,
            details=[{"field": "from", "message": "from が to より後です", "type": "range"}],
        )
    start_day = frm if frm is not None else today_local - timedelta(days=AUDIT_DEFAULT_WINDOW_DAYS)
    start = jst_midnight_utc(start_day)
    if to is None:
        end = _to_naive_utc(current_utc)
    else:
        end = _to_naive_utc(datetime.combine(to, datetime.min.time(), tzinfo=zone) + _ONE_DAY)
    if end <= start:
        raise AppError(
            "VALIDATION_ERROR",
            "指定された期間に該当するデータがありません。期間を確認してください。",
            status_code=400,
            details=[{"field": "from", "message": "空の期間です", "type": "range"}],
        )
    return start, end
