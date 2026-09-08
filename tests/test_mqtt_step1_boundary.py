from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_step1_only_exposes_loopback_and_uses_verified_offline_amd64_image():
    config = (ROOT / "deploy/mqtt/compose.step1.yaml").read_text()
    assert "127.0.0.1:18883:8883" in config
    assert "172.17.228.115:8883" not in config
    assert "0.0.0.0:" not in config
    assert "93a0bdfcbd9b7a86b36127cb81f54e1afd2019f12f39033458df405a027c03e3" in config
    assert "pull_policy: never" in config and "platform: linux/amd64" in config
    assert 'user: "1883:1883"' in config


def test_step1_does_not_use_real_website_certificate_or_allow_anonymous():
    config = (ROOT / "deploy/mqtt/mosquitto-step1.conf").read_text()
    assert "allow_anonymous false" in config
    assert "certfile /mosquitto/certs/local/server.crt" in config
    assert "/current/" not in config and "/letsencrypt/" not in config
    assert "retain_available false" in config
    assert "plugin /usr/lib/mosquitto_dynamic_security.so" in config
