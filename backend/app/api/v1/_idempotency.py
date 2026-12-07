"""`review` API の冪等再送サポート（設計書 §6.0(a)。内部専用の下請けモジュール）。

`expense_claims.idempotency_key` は伝票の作成・resubmit の冪約に使える列だが、レビューに対応する
列は §4.2 に無い（§4.18 は Alembic が正で、スキーマ変更は M4 のスコープ外）。§6.0(a の

> 同一キーで 2 回目のリクエストが来た場合、初回の本文を 200 で返し `Idempotency-Replayed: true`
> を付ける（初回は 201）

を満たすために、初回応答の本文をプロセス内に 10 分間保持する。§2.1 は外部キューを持たない
「単一プロセス前提」が正であり、§5.8 の試行制限も同じ形の内蔵台帳で実装済みである
（`security/ratelimit.py`）。DB に載せない判断なので、その旨は §12 へ記録する。
"""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from typing import Any, Final

from app.constants import IDEMPOTENCY_TTL_MINUTES

#: 応答を保持する時間（§6.0(a の「10 分間保持」。再送の判定はこの期間だけ行う）
_TTL_SECONDS: Final[int] = IDEMPOTENCY_TTL_MINUTES * 60
#: 台帳の最大件数（これを超えた分は古い順に落とす技術値。`security/ratelimit.py` と同じ型の防御）
_MAX_ENTRIES: Final[int] = 2048

#: API 種別・対象 ID・�約語を分ける区切り（キーの組み立て方を決める値）
_KEY_SEPARATOR: Final[str] = "|"

_responses: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()


def replay_key(scope: str, entity_id: int, idempotency_key: str) -> str:
    """再送判定のキーを作る（同じ API で同じ対象で同じキーなら 1 件目とみなす。§6.0(a）。

    �約語（UUID）をそのまま晒さず、ハッシュ digest で覚える（値をログ・メモリに残さないため）。
    """
    material = f"{scope}{_KEY_SEPARATOR}{entity_id}{_KEY_SEPARATOR}{idempotency_key}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def lookup(key: str) -> dict[str, Any] | None:
    """保持中の初回応答を返す（無い・期限切れは None）。"""
    _prune_expired()
    stored = _responses.get(key)
    if stored is None:
        return None
    expires_at, body = stored
    if expires_at <= time.time():
        _responses.pop(key, None)
        return None
    return dict(body)


def remember(key: str, body: dict[str, Any]) -> None:
    """初回応答の本文を覚える（§6.0(a の「初回の本文をそのまま返す」ための記憶）。"""
    _prune_expired()
    _responses[key] = (time.time() + _TTL_SECONDS, dict(body))
    while len(_responses) > _MAX_ENTRIES:
        _responses.popitem(last=False)


def reset_response_registry() -> None:
    """テスト用に記憶を落とす（テスト間の混線を避けるためだけの実行系ヘルパ）。"""
    _responses.clear()


def _prune_expired() -> None:
    """期限の過ぎた応答を落とす（載せ続けないための処理）。"""
    now_epoch = time.time()
    for key in [key for key, value in _responses.items() if value[0] <= now_epoch]:
        _responses.pop(key, None)
