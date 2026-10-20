from __future__ import annotations

import re
from pathlib import Path

import pytest

from huahai_iot_admin.security import validate_new_admin_password

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = (ROOT / "sql/postgresql/migrations/015_admin_password_change.sql").read_text(
    encoding="utf-8"
)
ROLLBACK = (
    ROOT / "sql/postgresql/migrations/015_admin_password_change_rollback.sql"
).read_text(encoding="utf-8")


def test_password_policy_accepts_six_characters_and_rejects_short_or_invisible_input() -> None:
    validate_new_admin_password("123456")
    validate_new_admin_password("Fresh-Admin-Password-2026!")
    for invalid in ("12345", "Has Space Password1!", "x" * 1025):
        with pytest.raises(ValueError):
            validate_new_admin_password(invalid)


def test_015_is_schema_preserving_atomic_least_privilege_and_has_safe_rollback() -> None:
    assert MIGRATION.rstrip().endswith("COMMIT;")
    assert "015_admin_password_change:v1:2026-09-03" in MIGRATION
    assert "ALTER TABLE iam.admin_users" not in MIGRATION
    assert "expected_password_hash" in MIGRATION
    assert "user_row.version<>session_row.user_version" in MIGRATION
    assert "PASSWORD_CHANGED" in MIGRATION
    assert "admin_rpc.record_security_event(event_value)" in MIGRATION
    assert "UPDATE iam.admin_sessions" in MIGRATION
    assert "UPDATE iam.admin_session_tokens" in MIGRATION
    assert "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA admin_rpc FROM PUBLIC" in MIGRATION
    assert "ALTER ROLE huahai_admin_login NOLOGIN" in ROLLBACK
    assert "ROLLED_BACK_PRESERVED" in ROLLBACK
    assert not re.search(r"\b(DROP\s+TABLE|DROP\s+SCHEMA|TRUNCATE|DELETE\s+FROM)\b", ROLLBACK, re.I)
