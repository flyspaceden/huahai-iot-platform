import sys
from unittest.mock import Mock

from huahai_iot import mqtt_identity_expiry as cli


def test_expiry_cli_uses_separate_credentials_and_closes(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "expiry",
            "--host",
            "localhost",
            "--ca-file",
            "ca",
            "--username",
            "operator",
            "--client-id",
            "expiry",
            "--password-file",
            "secret",
        ],
    )
    monkeypatch.setenv("HUAI_MQTT_PROVISIONER_DSN", "dbname=test")
    monkeypatch.setenv("HUAI_MQTT_PROVISIONER_PASSWORD_FILE", "db-secret")
    connect = Mock(return_value=object())
    broker = Mock()
    lifecycle = Mock()
    lifecycle.renew.return_value = ([], [])
    lifecycle.expire.return_value = []
    lifecycle.enable_recovered.return_value = []
    monkeypatch.setattr(cli, "postgres_connection_factory", connect)
    monkeypatch.setattr(cli, "read_secret_file", lambda *a, **k: "private-value")
    monkeypatch.setattr(cli, "DynamicSecurityBroker", lambda *a, **k: broker)
    monkeypatch.setattr(cli, "MqttIdentityLifecycle", lambda *a, **k: lifecycle)
    assert cli.main() == 0
    connect.assert_called_once_with("dbname=test", "db-secret")
    broker.close.assert_called_once()
    assert "private-value" not in capsys.readouterr().out


def test_expiry_cli_sanitizes_connection_failure(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "expiry",
            "--host",
            "localhost",
            "--ca-file",
            "ca",
            "--username",
            "operator",
            "--client-id",
            "expiry",
            "--password-file",
            "secret",
        ],
    )

    def fail(*a, **k):
        raise RuntimeError("very-private-secret")

    monkeypatch.setattr(cli, "postgres_connection_factory", fail)
    assert cli.main() == 1
    assert "very-private-secret" not in capsys.readouterr().out
