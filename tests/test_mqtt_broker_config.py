from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_broker_is_tls_only_and_bounded():
    conf = (ROOT / "deploy/mqtt/mosquitto.conf").read_text()
    for required in (
        "allow_anonymous false",
        "listener 8883",
        "tls_version tlsv1.2",
        "message_size_limit 4096",
        "max_connections 32",
        "retain_available false",
        "plugin /usr/lib/mosquitto_dynamic_security.so",
    ):
        assert required in conf
    assert "listener 1883" not in conf


def test_local_compose_is_loopback_and_digest_pinned():
    compose = (ROOT / "deploy/mqtt/compose.yaml").read_text()
    assert '"127.0.0.1:18883:8883"' in compose
    assert "eclipse-mosquitto:2.0.22@sha256:212f89e1" in compose
    assert "latest" not in compose
