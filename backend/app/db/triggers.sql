-- 監査ログの追記専用強制（設計書 §4.13 / §5.7）
--
-- DDL の正は Alembic（`alembic/versions/0005_audit_chain.py`）。本ファイルは SQL 本文の
-- 単一ソースであり、`tests/unit/test_trigger_sql_drift.py` が 0005 の定義との一致を検査する。
-- 変更する場合は 0005 と同じ内容に更新すること（既に適用済みの DB には新しいリビジョンで追加する）。

CREATE TRIGGER IF NOT EXISTS audit_logs_no_update
BEFORE UPDATE ON audit_logs
BEGIN
  SELECT RAISE(ABORT, 'audit_logs is append-only (UPDATE not allowed)');
END;

CREATE TRIGGER IF NOT EXISTS audit_logs_no_delete
BEFORE DELETE ON audit_logs
BEGIN
  SELECT RAISE(ABORT, 'audit_logs is append-only (DELETE not allowed)');
END;
