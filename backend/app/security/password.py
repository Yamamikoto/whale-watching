"""Argon2id によるパスワードハッシュ（設計書 §5.8、.agents/07-security.md §4）。

規律:
- パラメータ（`time_cost` / `memory_cost` / `parallelism` / 長さ）は `app.constants` に集約する。
  §5.8 の指定は `PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)`。ソルトは自動生成。
- **平文パスワード・ハッシュ値をログ・例外本文・応答に出さない**（本モジュールはログを出さない）。
- 検証失敗は例外を投げず `False` を返す（呼び出し側が 401 に丸める＝ユーザー列挙を防ぐ）。
"""

from __future__ import annotations

import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.constants import (
    ARGON2_HASH_LEN,
    ARGON2_MEMORY_COST,
    ARGON2_PARALLELISM,
    ARGON2_SALT_LEN,
    ARGON2_TIME_COST,
)

# モジュール内で 1 つだけ作る（`PasswordHasher` はスレッドセーフ。毎回作るとコストが無駄）
_HASHER: PasswordHasher = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_COST,
    parallelism=ARGON2_PARALLELISM,
    hash_len=ARGON2_HASH_LEN,
    salt_len=ARGON2_SALT_LEN,
)

# ユーザー不明時のタイミング差を潰すための捨てハッシュ（初回だけ生成し、値は保持しない）
_DUMMY_HASH: str | None = None


def hash_password(password: str) -> str:
    """平文パスワードを Argon2id ハッシュにする（戻り値は `$argon2id$...`）。"""
    if not password:
        raise ValueError("password must not be empty")
    return _HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """パスワードを検証する。不一致・不正なハッシュ形式は `False`（例外にしない）。"""
    if not password or not password_hash:
        return False
    try:
        return _HASHER.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """保存済みハッシュが現在のパラメータより弱い場合に True（将来のパラメータ更新用）。"""
    try:
        return _HASHER.check_needs_rehash(password_hash)
    except (VerificationError, InvalidHashError):
        return True


def dummy_verify(password: str) -> None:
    """存在しないユーザーでも 1 回ハッシュ検証を行う（応答時間からユーザー列挙されないように）。

    捨てハッシュはプロセス内で 1 回だけ生成する。結果は使わない。
    """
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = _HASHER.hash(secrets.token_urlsafe(32))
    verify_password(password, _DUMMY_HASH)
