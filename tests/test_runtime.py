from __future__ import annotations

from pathlib import Path

import pytest

from huahai_iot.runtime import postgres_connection_factory, read_secret_file


def test_secret_file_is_required_and_not_returned_in_errors(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="not configured"):
        read_secret_file(None, label="database")

    short = tmp_path / "short.secret"
    short.write_text("too-short", encoding="utf-8")
    short.chmod(0o600)
    with pytest.raises(RuntimeError, match="invalid value"):
        read_secret_file(str(short), label="database")


def test_connection_factory_rejects_password_inside_dsn(tmp_path: Path) -> None:
    secret = tmp_path / "postgres.secret"
    secret.write_text("x" * 40, encoding="utf-8")
    secret.chmod(0o600)

    with pytest.raises(RuntimeError, match="must come from"):
        postgres_connection_factory(
            "host=127.0.0.1 dbname=huahai_iot user=runtime password=leaked",
            str(secret),
        )


def test_secret_reader_returns_protected_value_without_logging(tmp_path: Path) -> None:
    secret = tmp_path / "tdengine.secret"
    value = "Aa1!" + "0123456789abcdef" * 2
    secret.write_text(value, encoding="utf-8")
    secret.chmod(0o600)
    assert read_secret_file(str(secret), label="TDengine") == value


def test_secret_reader_rejects_group_readable_file(tmp_path: Path) -> None:
    secret = tmp_path / "insecure.secret"
    secret.write_text("x" * 40, encoding="utf-8")
    secret.chmod(0o640)
    with pytest.raises(RuntimeError, match="group/world"):
        read_secret_file(str(secret), label="database")
