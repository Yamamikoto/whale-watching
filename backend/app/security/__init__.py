"""認証・認可（設計書 §5.8 / §6.10、ADR-01）。

モジュール構成:

- `password.py`: Argon2id（パラメータは `app.constants`）
- `session_store.py`: サーバー側セッション（DB は `session_id` の SHA-256 のみ、
  Cookie は HMAC 署名）
- `csrf.py`: 二重送信トークン（Cookie と `X-CSRF-Token` の一致＋DB 照合）
- `ratelimit.py`: メモリ窓（precheck 30/分・一覧 240/分）
- `deps.py`: `get_current_user` / `require_role` / `require_csrf` / **職務分掌（SoD）**

SoD の判定は `deps.require_not_self_approve` の 1 箇所だけに置く（API ごとに実装しない）。
"""
