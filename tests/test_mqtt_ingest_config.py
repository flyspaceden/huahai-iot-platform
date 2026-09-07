import pytest

from huahai_iot import mqtt_ingest


def configure(monkeypatch):
    values = {
        "HUAI_STORAGE_BACKEND": "database",
        "HUAI_ENV": "test",
        "HUAI_ALLOW_TEST_SOURCE": "true",
        "HUAI_MQTT_ENABLED": "true",
        "HUAI_POSTGRES_DSN": "dbname=isolated",
        "HUAI_POSTGRES_PASSWORD_FILE": "/private/pg",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    for key in ("HUAI_TDENGINE_URL", "HUAI_TDENGINE_PASSWORD_FILE", "HUAI_TDENGINE_USERNAME"):
        monkeypatch.delenv(key, raising=False)


def test_subscriber_does_not_require_tdengine_credentials(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setattr(mqtt_ingest, "postgres_connection_factory", lambda dsn, secret: (dsn, secret))
    assert mqtt_ingest.ingest_connection_from_env() == ("dbname=isolated", "/private/pg")


@pytest.mark.parametrize(
    "key,value",
    [
        ("HUAI_ENV", "production"),
        ("HUAI_ENV", "invalid"),
        ("HUAI_MQTT_ENABLED", "false"),
        ("HUAI_ALLOW_TEST_SOURCE", "false"),
        ("HUAI_STORAGE_BACKEND", "memory"),
    ],
)
def test_subscriber_source_gates_stay_closed(monkeypatch, key, value):
    configure(monkeypatch)
    monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        mqtt_ingest, "postgres_connection_factory", lambda *_: pytest.fail("must not connect")
    )
    with pytest.raises(ValueError):
        mqtt_ingest.ingest_connection_from_env()
